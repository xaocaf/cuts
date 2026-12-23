"""plan -> finished reel: steady, zoomed, graded black and white, no sound"""
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d

from lib.film import FPS, CutsError, Stopped, even, local, quiet, read_frames, track_all

T_W = 480         # stabilizer tracking width
OW, OH = 1080, 1920
AR = OW / OH

SETTINGS = {
    "size": "1080x1920", "crf": 26, "stab": "linear", "sigma": 24.0, "strength": 1.0, "crop_max": 0.20,
    "zoom_ease": "linear", "slowmo": "flow", "mix": "0.299,0.587,0.114", "levels": 0.5, "contrast": 1.15,
    "brightness": 0.0, "gamma": 1.0, "scurve": 0.25, "grain": 0.015, "vignette": 0.30, "fade": 0.6,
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


def windows(dw, dh, margin, focus, z):
    """the 9:16 framing is placed first (centre clamped inside the frame); stabilizer crop
    and zoom then shrink the window around that centre, so slack exists on every side"""
    bw, bh = base_crop(dw, dh)
    cx = float(np.clip(focus[0] * dw, bw / 2, dw - bw / 2))
    cy = float(np.clip(focus[1] * dh, bh / 2, dh - bh / 2))
    z = np.asarray(z, float)
    return cx + 0 * z, cy + 0 * z, bw / (1 + margin) / z, bh / (1 + margin) / z


def stab_mats(corr, dw, dh):
    """corr rows (dx, dy as fraction of width, rotation, log-scale) -> (n,3,3) about frame centre"""
    s = np.exp(corr[:, 3])
    c, sn = s * np.cos(corr[:, 2]), s * np.sin(corr[:, 2])
    cx, cy = dw / 2.0, dh / 2.0
    A = np.zeros((len(corr), 3, 3))
    A[:, 0, 0], A[:, 0, 1], A[:, 1, 0], A[:, 1, 1] = c, -sn, sn, c
    A[:, 0, 2] = corr[:, 0] * dw + cx - c * cx + sn * cy
    A[:, 1, 2] = corr[:, 1] * dw + cy - sn * cx - c * cy
    A[:, 2, 2] = 1
    return A


def fits(A, cx, cy, vw, vh, dw, dh):
    """is every output window covered by real (non-border) source pixels?"""
    pts = np.ones((len(A), 4, 3))
    for j, (sx, sy) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
        pts[:, j, 0] = cx + sx * vw / 2
        pts[:, j, 1] = cy + sy * vh / 2
    src = np.einsum("nij,nkj->nki", np.linalg.inv(A), pts)
    x, y = src[..., 0], src[..., 1]
    return bool((x >= -0.5).all() and (x <= dw + 0.5).all() and (y >= -0.5).all() and (y <= dh + 0.5).all())


def auto_margin(corr, dw, dh, focus, z, crop_max, strength):
    """smallest extra crop that hides the stabilizer borders; if crop_max is not enough,
    soften the correction instead"""
    ok = lambda m, k: fits(stab_mats(corr * k, dw, dh), *windows(dw, dh, m, focus, z), dw, dh)
    for m in np.linspace(0, crop_max, 41):
        if ok(m, strength):
            return float(m), strength
    lo, hi = 0.0, strength
    for _ in range(14):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ok(crop_max, mid) else (lo, mid)
    return float(crop_max), lo


def smooth_path(C, mode, sigma):
    n = len(C)
    t = np.arange(n)
    if mode == "tripod":
        return np.repeat(C.mean(0, keepdims=True), n, 0)
    if mode == "linear":
        return np.stack([np.polyval(np.polyfit(t, C[:, j], 1), t) for j in range(C.shape[1])], 1)
    pad = min(n - 1, int(3 * sigma))
    Cp = np.pad(C, ((pad, pad), (0, 0)), mode="reflect", reflect_type="odd")
    return gaussian_filter1d(Cp, sigma, axis=0)[pad:pad + n]


# ----------------------------------------------------------------------------- one shot
def prep(s, clip, st, n):
    """one decode at tracking size: camera path correction + auto-levels on the B&W mix"""
    info = clip.info
    th = even(info["h"] * T_W / info["w"])
    mix = mix_bgr(st["mix"])
    grays = [cv2.transform(f, mix) for f in read_frames(info["path"], s["start"], s["dur"] * s["speed"], T_W, th, FPS,
                                                        "bgr24", speed=s["speed"], slowmo=st["slowmo"],
                                                        src_fps=info["fps"])]
    if not grays:
        raise CutsError(f"can't read {clip.name}")
    p1, p99 = np.percentile(np.stack(grays[::3]), [1, 99]) / 255.0
    corr = np.zeros((len(grays), 4))
    if st["stab"] != "off" and len(grays) >= 3:
        C = np.cumsum(track_all(grays), axis=0)
        corr = smooth_path(C, st["stab"], st["sigma"]) - C
        corr[:, :2] /= T_W
        corr[:, 2:] = np.clip(corr[:, 2:], -0.1, 0.1)
    if len(corr) < n:
        corr = np.concatenate([corr, np.repeat(corr[-1:], n - len(corr), 0)])
    return corr[:n], (float(p1), float(max(p99, p1 + 0.2)))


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
    corr, levels = prep(s, clip, st, n)
    info = clip.info
    w, h = info["w"], info["h"]
    z = zoom_curve(n, s["zoom"], s["amt"])
    margin, strength = 0.0, 0.0
    if st["stab"] != "off":
        margin, strength = auto_margin(corr, w, h, s["focus"], z, float(st["crop_max"]), float(st["strength"]))
    # decode just big enough for the tightest window -> sharp, no aliasing, fast
    min_h = base_crop(w, h)[1] / ((1 + margin) * z.max())
    sc = min(1.0, 1.1 * OH / min_h)
    dw, dh = even(w * sc), even(h * sc)
    A = stab_mats(corr * strength, dw, dh)
    cx, cy, vw, vh = windows(dw, dh, margin, s["focus"], z)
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
            kk = OW / vw[k]
            S = np.array([[kk, 0, -kk * (cx[k] - vw[k] / 2)], [0, kk, -kk * (cy[k] - vh[k] / 2)], [0, 0, 1]])
            img = cv2.warpAffine(cv2.transform(last, mix), (S @ A[k])[:2], (OW, OH), flags=cv2.INTER_CUBIC,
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
