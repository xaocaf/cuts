"""plan -> finished reel: steady, zoomed, graded black and white, no sound"""
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import cv2
import numpy as np

from lib.film import FPS, CutsError, Stopped, even, local, quiet, read_frames
from stabilizer.stabilizer import StabilizerConfig, render_stabilized_frame, stabilize_frames

T_W = 480         # stabilizer tracking width
OW, OH = 1080, 1920
AR = OW / OH

SETTINGS = {
    "size": "1080x1920", "crf": 26, "stab": "linear", "sigma": 24.0, "strength": 1.0, "crop_max": 0.20,
    "readout": 0.0, "zoom_ease": "linear", "slowmo": "flow", "mix": "0.299,0.587,0.114", "levels": 0.5,
    "contrast": 1.15, "brightness": 0.0, "gamma": 1.0, "scurve": 0.25, "grain": 0.015, "vignette": 0.30,
    "fade": 0.6,
}


def mix_bgr(mix):
    m = np.array([[float(v) for v in str(mix).split(",")]], np.float64)
    return (m / m.sum())[:, ::-1].copy()       # given as r,g,b -> opencv wants b,g,r


def smoothstep(t):
    return t * t * (3 - 2 * t)


# ----------------------------------------------------------------------------- geometry
def base_crop(dw, dh):
    return (dh * AR, dh) if dw / dh > AR else (dw, dw / AR)


def zoom_curve(n, zoom, amt):
    t = np.arange(n) / max(1, n - 1)
    if zoom not in ("in", "out") or amt <= 0:
        return np.ones(n)
    return (1 + amt) ** (t if zoom == "in" else 1 - t)     # constant perceived speed


def stab_config(st):
    """old per-plan settings mapped onto the stabilizer's configuration"""
    return StabilizerConfig(
        tracking_width=T_W,
        max_crop=float(st.get("crop_max", 0.20)),
        strength=min(1.0, max(0.0, float(st.get("strength", 1.0)))),
        smoothing_seconds=max(1.0 / FPS, float(st.get("sigma", 24.0)) / FPS),
        readout=max(0.0, float(st.get("readout", 0.0))),
    )


# ----------------------------------------------------------------------------- one shot
def prep(s, clip, st, n):
    """one decode at tracking size: stabilizer result + auto-levels on the B&W mix"""
    info = clip.info
    th = even(info["h"] * T_W / info["w"])
    mix = mix_bgr(st["mix"])
    frames = read_frames(info["path"], s["start"], s["dur"] * s["speed"], T_W, th, FPS, "bgr24",
                         speed=s["speed"], slowmo=st["slowmo"], src_fps=info["fps"])
    try:
        grays = [cv2.transform(f, mix) for f in frames][:n]
    finally:
        frames.close()
    if not grays:
        raise CutsError(f"can't read {clip.name}")
    p1, p99 = np.percentile(np.stack(grays[::3]), [1, 99]) / 255.0
    res = None
    if st["stab"] != "off" and len(grays) >= 3:
        res = stabilize_frames(grays, FPS, AR, stab_config(st), tuple(s["focus"]))
    return res, (float(p1), float(max(p99, p1 + 0.2)))


def make_lut(st, levels):
    x = np.arange(256, dtype=np.float64) / 255.0
    lo, hi = levels
    x1 = np.clip((x - lo) / max(hi - lo, 1e-3), 0, 1)
    x = (1 - st["levels"]) * x + st["levels"] * x1
    y = np.clip((x - 0.5) * st["contrast"] + 0.5 + st["brightness"], 0, 1)
    y = y ** (1.0 / st["gamma"])
    y = (1 - st["scurve"]) * y + st["scurve"] * smoothstep(y)
    return (np.clip(y, 0, 1) * 255 + 0.5).astype(np.uint8)


def vignette(amount):
    yy, xx = np.mgrid[0:OH, 0:OW].astype(np.float32)
    r2 = ((xx - OW / 2) / (OW / 2)) ** 2 + ((yy - OH / 2) / (OH / 2)) ** 2
    return np.clip(1 - amount * r2 / 2.0, 0.3, 1).astype(np.float32)


def shot_frames(i, s, clip, st, n, vig, gain):
    """the n finished frames of one shot"""
    res, levels = prep(s, clip, st, n)
    info = clip.info
    w, h = info["w"], info["h"]
    z = zoom_curve(n, s["zoom"], s["amt"])
    crop = res.crop_factor if res is not None else 1.0
    # decode just big enough for the tightest window -> sharp, no aliasing, fast
    min_h = base_crop(w, h)[1] / (crop * z.max())
    sc = min(1.0, 1.1 * OH / min_h)
    dw, dh = even(w * sc), even(h * sc)
    if res is not None:
        d = res.diagnostics
        print(f"cuts: shot {i}: {d['frames']} frames, path {d['path']}, zoom {res.crop_factor:.2f}x, "
              f"{d['tracking_methods']}", file=sys.stderr)
        for warning in d["warnings"]:
            print(f"cuts: shot {i} warning: {warning}", file=sys.stderr)
    bw, bh = base_crop(dw, dh)
    fx = float(np.clip(s["focus"][0] * dw, bw / 2, dw - bw / 2))
    fy = float(np.clip(s["focus"][1] * dh, bh / 2, dh - bh / 2))
    lut, mix = make_lut(st, levels), mix_bgr(st["mix"])
    rng = np.random.default_rng((1, i))
    frames = read_frames(info["path"], s["start"], s["dur"] * s["speed"], dw, dh, FPS, "bgr24", "lanczos",
                         speed=s["speed"], slowmo=st["slowmo"], src_fps=info["fps"])
    try:
        last = None
        for k in range(n):
            fr = next(frames, None)
            last = fr if fr is not None else last
            if last is None:
                raise CutsError(f"can't read {clip.name}")
            gray = cv2.transform(last, mix)
            if res is not None:
                img = render_stabilized_frame(gray, min(k, len(res.matrices) - 1), res, (OW, OH),
                                              extra_zoom=float(z[k]))
            else:
                vw, vh = bw / z[k], bh / z[k]
                kk = OW / vw
                S = np.array([[kk, 0, -kk * (fx - vw / 2)], [0, kk, -kk * (fy - vh / 2)], [0, 0, 1]])
                img = cv2.warpAffine(gray, S[:2], (OW, OH), flags=cv2.INTER_CUBIC,
                                     borderMode=cv2.BORDER_REPLICATE)
            img = cv2.multiply(cv2.LUT(img, lut), vig, dtype=cv2.CV_32F)
            if st["grain"] > 0:
                nz = rng.standard_normal((OH // 2, OW // 2), dtype=np.float32)
                img = cv2.scaleAdd(cv2.resize(nz, (OW, OH), interpolation=cv2.INTER_LINEAR), st["grain"] * 255, img)
            g = gain(k)
            if g < 1:
                img *= g
            yield np.clip(img, 0, 255).astype(np.uint8)
    finally:
        frames.close()


# ----------------------------------------------------------------------------- the reel
CHIP = ["-vaapi_device", "/dev/dri/renderD128"]
CHIP_CODEC = ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-qp"]
CHIP_STEP = 4         # the chip needs qp = crf + 4 for the same quality


def chip_writes(crf):
    """can the graphics chip write the video here? tried on a few frames of the real size"""
    if not os.path.exists(CHIP[1]) or os.environ.get("CUTS_NO_CHIP"):
        return False
    try:
        return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *CHIP, "-f", "lavfi", "-i",
                               f"testsrc2=s={OW}x{OH}:r={FPS}", "-frames:v", "5", *CHIP_CODEC, str(crf + CHIP_STEP),
                               "-f", "null", "-"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def encode(images, out, st, threads, chip=False):
    """grey frames -> one h264 file, no sound"""
    crf = int(st["crf"])
    codec = ([*CHIP_CODEC, str(crf + CHIP_STEP)] if chip else
             ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-threads", str(threads), "-pix_fmt", "yuv420p"])
    cmd = ["ffmpeg", "-y", "-v", "error", *(CHIP if chip else []), "-f", "rawvideo", "-pix_fmt", "gray",
           "-s", f"{OW}x{OH}", "-r", str(FPS), "-i", "-", "-an", *codec, "-video_track_timescale", "15360", local(out)]
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, **quiet())
    try:
        for img in images:
            ff.stdin.write(img)
        ff.stdin.close()
        if ff.wait() != 0:
            raise OSError("ffmpeg failed")
    finally:
        images.close()
        if ff.poll() is None:
            ff.kill()
        ff.wait()


def render(shots, clips, st, out, stop, progress):
    """every shot is finished on its own, side by side, then they are joined without encoding
    again; nothing is left behind if it stops"""
    ns = [max(1, int(round(s["dur"] * FPS))) for s in shots]
    total, before = sum(ns), np.r_[0, np.cumsum(ns)]
    fade_n = int(st["fade"] * FPS)
    vig = vignette(st["vignette"])
    cores = max(1, min(4, os.cpu_count() or 2))
    dead, lock, done = threading.Event(), threading.Lock(), [0]
    chip = chip_writes(int(st["crf"]))         # one way for every shot, so they can be joined
    tmp = out + ".part"
    os.makedirs(tmp)

    def work(i):
        first = int(before[i])
        gain = lambda k: min(1.0, (first + k + 1) / fade_n, (total - first - k) / fade_n) if fade_n else 1.0

        def images():
            frames = shot_frames(i, shots[i], clips[shots[i]["clip"]], st, ns[i], vig, gain)
            try:
                for img in frames:
                    if stop.is_set() or dead.is_set():
                        raise Stopped()
                    yield img
                    with lock:
                        done[0] += 1
                        progress(i, done[0], total)
            finally:
                frames.close()

        if stop.is_set() or dead.is_set():
            raise Stopped()
        if sys.platform.startswith("linux"):        # the window and the rest of the computer go first
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        encode(images(), os.path.join(tmp, f"{i}.mp4"), st, 2, chip)

    try:
        # the slowed shots take longest, so they go first
        order = sorted(range(len(shots)), key=lambda i: (shots[i]["speed"] >= 0.999, i))
        with ThreadPoolExecutor(cores) as pool:
            jobs = [pool.submit(work, i) for i in order]
            try:
                for j in as_completed(jobs):
                    j.result()
            except BaseException:
                dead.set()
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        with open(os.path.join(tmp, "list.txt"), "w") as fh:
            fh.writelines(f"file {i}.mp4\n" for i in range(len(shots)))
        joined = os.path.join(tmp, "reel.mp4")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-f", "concat", "-i", "list.txt", "-c", "copy",
                        "-movflags", "+faststart", "reel.mp4"], cwd=tmp, check=True, stderr=subprocess.DEVNULL, **quiet())
        if stop.is_set():
            raise Stopped()
        os.replace(joined, out)
    except (CutsError, OSError, subprocess.SubprocessError) as e:
        if stop.is_set():
            raise Stopped() from None         # a decoder was cut short
        if isinstance(e, CutsError):
            raise
        raise CutsError("the reel could not be written, check the free space") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
