"""reading clips: probing, decoding, measuring, and the small copies the window plays"""
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d

FPS = 30          # output frame rate
A_FPS = 10        # analysis frame rate
A_W = 320         # analysis width
P_W, P_H = 324, 576     # preview size of the 9:16 crop
T_W_, T_H_ = 108, 192   # one thumbnail
EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm"}
CACHE_VERSION = 2
KEEP_FOLDERS = 4        # small copies of the last folders opened

cv2.setNumThreads(1)    # clips run side by side, one core each


class CutsError(Exception):
    pass


class Stopped(Exception):
    pass


def even(x):
    return max(2, int(round(x / 2.0)) * 2)


def need_ffmpeg():
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise CutsError("install ffmpeg first")


_readers = set()        # decoders at work, so a stop doesn't have to wait for them


def stop_readers():
    for p in list(_readers):
        p.kill()


def quiet():
    """no console windows on windows"""
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def local(path):
    """a file name can never be read as an option or a protocol"""
    return "file:" + os.path.abspath(path)


_chip = None
_chip_lock = threading.Lock()


def chip(path):
    """ffmpeg options to decode on the graphics chip: same pixels, a fraction of the work.
    tried once on a real clip, empty if it doesn't work here"""
    global _chip
    with _chip_lock:
        if _chip is None:
            _chip = []
            if os.path.exists("/dev/dri/renderD128") and not os.environ.get("CUTS_NO_CHIP"):
                args = ["-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128"]
                try:
                    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *args, "-i", local(path), "-map", "0:v:0",
                                        "-frames:v", "3", "-f", "null", "-"], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, timeout=20)
                    if r.returncode == 0 and not r.stderr.strip():
                        _chip = args
                except (OSError, subprocess.SubprocessError):
                    pass
    return _chip


def probe(path):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,duration,avg_frame_rate,r_frame_rate:stream_tags=rotate"
           ":stream_side_data=rotation:format=duration", "-of", "json", local(path)]
    j = json.loads(subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=60, **quiet()))
    s = j["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    rot = 0
    for sd in s.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if "rotate" in (s.get("tags") or {}):
        rot = int(s["tags"]["rotate"])
    if abs(rot) % 180 == 90:
        w, h = h, w
    dur = None
    for v in (s.get("duration"), j.get("format", {}).get("duration")):
        try:
            dur = float(v)
            break
        except (TypeError, ValueError):
            pass
    fps = 30.0
    for v in (s.get("avg_frame_rate"), s.get("r_frame_rate")):
        try:
            a, b = (float(x) for x in str(v).split("/"))
            if a > 0 and b > 0:
                fps = a / b
                break
        except (ValueError, ZeroDivisionError):
            pass
    return {"path": path, "w": w, "h": h, "dur": dur or 0.0, "fps": fps}


def read_frames(path, start, dur, w, h, fps, pix, scaler="area", speed=1.0, slowmo="flow", src_fps=30.0):
    """decode [start, start+dur) of the source, retimed to fps by speed"""
    ch = 1 if pix == "gray" else 3
    if speed < 0.999:
        vf = f"scale={w}:{h}:flags={scaler},setpts=(PTS-STARTPTS)/{speed:.5f}"
        if src_fps * speed >= fps - 1 or slowmo == "dup":     # e.g. 60 fps source: real frames exist
            vf += f",fps={fps}"
        elif slowmo == "blend":
            vf += f",framerate=fps={fps}"
        else:                                                  # motion-interpolated in-between frames
            # a couple of held tail frames let minterpolate finish a clip that ends here;
            # callers only read the requested length, so the tail never reaches the reel
            vf += f",tpad=stop_mode=clone:stop_duration={2.0 / fps:.6f}"
            vf += f",minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
        dur += 4.0 / max(src_fps, 1.0)       # interpolators end a few frames early; caller trims to length
    elif speed > 1.001:
        vf = f"setpts=(PTS-STARTPTS)/{speed:.5f},fps={fps},scale={w}:{h}:flags={scaler}"
    else:
        vf = f"fps={fps},scale={w}:{h}:flags={scaler}"
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.6f}", "-t", f"{dur:.6f}", "-i", local(path), "-an",
           "-vf", vf, "-f", "rawvideo", "-pix_fmt", pix, "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **quiet())
    _readers.add(p)
    n = w * h * ch
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n:
                break
            a = np.frombuffer(b, np.uint8)
            yield a.reshape(h, w) if ch == 1 else a.reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.kill()
        p.wait()
        _readers.discard(p)


# ----------------------------------------------------------------------------- motion
def track_step(prev, cur, c):
    """camera motion prev -> cur as (dx, dy, rotation, log-scale), or None"""
    p0 = cv2.goodFeaturesToTrack(prev, 300, 0.01, 10, blockSize=3)
    if p0 is None or len(p0) < 8:
        return None
    lk = dict(winSize=(21, 21), maxLevel=3)
    p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, cur, p0, None, **lk)
    if p1 is None:
        return None
    pb, st2, _ = cv2.calcOpticalFlowPyrLK(cur, prev, p1, None, **lk)
    fb = np.linalg.norm((p0 - pb).reshape(-1, 2), axis=1)      # forward-backward check
    ok = (st.ravel() == 1) & (st2.ravel() == 1) & (fb < 1.0)
    if ok.sum() < 8:
        return None
    M, _ = cv2.estimateAffinePartial2D(p0[ok] - c, p1[ok] - c, method=cv2.RANSAC,
                                       ransacReprojThreshold=1.5)
    if M is None:
        return None
    s = math.hypot(M[0, 0], M[1, 0])
    return (float(M[0, 2]), float(M[1, 2]), math.atan2(M[1, 0], M[0, 0]), math.log(max(s, 1e-3)))


def track_all(frames):
    """per-frame camera motion for a list of grey frames, shape (n, 4)"""
    h, w = frames[0].shape
    c = np.array([w / 2.0, h / 2.0], np.float32)
    mot = np.zeros((len(frames), 4))
    for i in range(1, len(frames)):
        st = track_step(frames[i - 1], frames[i], c)
        if st is None:      # flat / dark frame: fall back to translation only
            (dx, dy), _ = cv2.phaseCorrelate(frames[i - 1].astype(np.float32), frames[i].astype(np.float32))
            st = (dx, dy, 0.0, 0.0)
        mot[i] = st
    return mot


def measure(fr):
    """sharpness, detail, shake and exposure for every analysis frame"""
    mot = track_all(fr)
    mot[0] = mot[1]
    fr = np.stack(fr)
    lap = np.array([cv2.Laplacian(f, cv2.CV_32F).var() for f in fr])
    edge = np.array([(cv2.Canny(f, 80, 160) > 0).mean() for f in fr])
    bright = fr.mean((1, 2))
    trend = gaussian_filter1d(mot, 2.0, axis=0, mode="nearest")
    hf = mot - trend                      # shake = motion minus its slow trend
    jerk = (np.hypot(hf[:, 0], hf[:, 1]) + (np.abs(hf[:, 2]) + np.abs(hf[:, 3])) * A_W / 2) / A_W * 1000
    pen = np.clip((25 - bright) / 25, 0, None) + np.clip((bright - 230) / 25, 0, None)
    return {"lap": lap, "edge": edge, "jerk": jerk, "pen": pen, "mot": mot}


# ----------------------------------------------------------------------------- small copies
def cache_root():
    base = (os.environ.get("LOCALAPPDATA") if os.name == "nt" else
            os.path.expanduser("~/Library/Caches") if os.uname().sysname == "Darwin" else
            os.environ.get("XDG_CACHE_HOME")) or os.path.expanduser("~/.cache")
    return os.path.join(base, "cuts")


def folder_cache(directory):
    key = hashlib.sha256(os.path.realpath(directory).encode("utf-8", "surrogateescape")).hexdigest()[:20]
    path = os.path.join(cache_root(), key)
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.utime(path)
    return path


def prune(keep=KEEP_FOLDERS):
    root = cache_root()
    if not os.path.isdir(root):
        return
    dirs = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False) and len(e.name) == 20]
    for e in sorted(dirs, key=lambda e: e.stat().st_mtime, reverse=True)[keep:]:
        shutil.rmtree(e.path, ignore_errors=True)


def tidy(cache, clips):
    """small copies of clips that were changed or taken away"""
    keep = {os.path.basename(c.base) for c in clips}
    for e in os.scandir(cache):
        old = e.name.split(".")[0] not in keep or e.name.endswith((".part", ".tmp.npz"))
        if old and e.is_file(follow_symlinks=False):
            os.remove(e.path)


def preview_size(info):
    """the whole frame, scaled so its 9:16 crop is 324 x 576"""
    w, h = info["w"], info["h"]
    ch = h if w / h > 9 / 16 else w * 16 / 9
    return even(w * P_H / ch), even(h * P_H / ch)


class Clip:
    """one source file, its measurements and its small copy"""

    def __init__(self, path, base):
        self.path, self.base = path, base
        self.name = os.path.basename(path)
        self.ready, self.m = False, None

    def file(self, kind):
        return self.base + kind

    def load(self):
        z = np.load(self.file(".npz"))
        w, h, dur, fps = z["info"].tolist()
        self.info = {"path": self.path, "w": int(w), "h": int(h), "dur": dur, "fps": fps}
        self.sizes = z["sizes"]
        self.offsets = np.r_[0, np.cumsum(self.sizes)]
        self.hist = z["hist"]
        self.step = float(z["step"])
        if len(z["lap"]):
            m = {k: z[k] for k in ("lap", "edge", "jerk", "pen", "mot")}
            self.m = {**m, "fr": np.load(self.file(".npy"), mmap_mode="r"), "aw": A_W}
        self.ready = True
        return self

    def load_keys(self):
        z = np.load(self.file(".k.npz"))
        w, h, dur, fps = z["info"].tolist()
        self.info = {"path": self.path, "w": int(w), "h": int(h), "dur": dur, "fps": fps}
        self.keys = {"sizes": z["sizes"].tolist(), "times": z["times"].tolist()}
        self.levels = z["levels"].tolist()
        return self

    def describe(self):
        """what the window needs to know"""
        w, h = preview_size(self.info)
        d = {"ready": self.ready, "w": w, "h": h, "sec": self.seconds, "v": os.path.basename(self.base)}
        if self.ready:
            return {**d, "n": len(self.sizes), "step": self.step, "thumbs": -(-len(self.hist) // round(self.step * A_FPS))}
        return {**d, "v": d["v"] + "k", "n": max(1, round(self.info["dur"] * FPS)), "step": key_step(self.info["dur"]),
                "thumbs": key_thumbs(self.info["dur"]), "keys": self.keys, "levels": self.levels}

    @property
    def sprite(self):
        return self.file(".jpg" if self.ready else ".k.jpg")

    @property
    def seconds(self):
        L = self.info["dur"]
        if self.m:
            L = min(L, len(self.m["lap"]) / A_FPS)
        return L

    def frames(self, first, count):
        """count jpegs from the small copy, back to back"""
        a, b = self.offsets[first], self.offsets[min(first + count, len(self.sizes))]
        with open(self.file(".mjpg"), "rb") as fh:
            fh.seek(int(a))
            return fh.read(int(b - a))


def key_step(dur):
    return max(1.0, dur / 100)


def key_thumbs(dur):
    return max(1, math.ceil(dur / key_step(dur)))


def locate(path, cache):
    """the clip and where its copies live"""
    st = os.stat(path)
    key = f"{CACHE_VERSION}:{os.path.basename(path)}:{st.st_size}:{st.st_mtime_ns}"
    return Clip(path, os.path.join(cache, hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:24]))


def peek(path, cache):
    """enough to start editing, in a moment: only the frames that stand on their own (about one a second)"""
    clip = locate(path, cache)
    for kind, load in ((".npz", clip.load), (".k.npz", clip.load_keys)):
        if os.path.exists(clip.file(kind)):
            try:
                return load()
            except Exception:
                pass                  # damaged copy: make it again
    info = probe(path)
    if info["dur"] < 0.1:
        return None
    pw, ph = preview_size(info)
    r = subprocess.run(["ffmpeg", "-v", "info", "-nostdin", "-threads", "1", "-skip_frame", "nokey", "-i", local(path),
                        "-map", "0:v:0", "-vf", f"scale={pw}:{ph}:flags=area,format=yuvj420p,showinfo=checksum=0",
                        "-fps_mode", "passthrough", "-c:v", "mjpeg", "-q:v", "5", "-f", "mjpeg", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, **quiet())
    sizes = split_jpegs(r.stdout)
    times = [float(t) for t in re.findall(rb"pts_time:\s*(-?[\d.]+)", r.stderr)][:len(sizes)]
    if not sizes or len(times) != len(sizes):
        return None
    ends = np.cumsum(sizes)
    grays = [cv2.imdecode(np.frombuffer(r.stdout[e - n:e], np.uint8), cv2.IMREAD_GRAYSCALE) for n, e in zip(sizes, ends)]
    p1, p99 = np.percentile(np.stack([g[::4, ::4] for g in grays]), [1, 99]) / 255.0
    at = lambda t: grays[int(np.argmin(np.abs(np.array(times) - t)))]
    step = key_step(info["dur"])
    cv2.imwrite(clip.file(".k.jpg"), np.hstack([thumb(at((i + 0.5) * step)) for i in range(key_thumbs(info["dur"]))]),
                [cv2.IMWRITE_JPEG_QUALITY, 82])
    with open(clip.file(".k.mjpg"), "wb") as fh:
        fh.write(r.stdout)
    np.savez(clip.file(".k.tmp.npz"), sizes=sizes, times=times, levels=[p1, max(p99, p1 + 0.2)],
             info=[info["w"], info["h"], info["dur"], info["fps"]])
    os.replace(clip.file(".k.tmp.npz"), clip.file(".k.npz"))
    return clip.load_keys()


def prepare(path, cache, stop):
    """decode a clip once: the small copy and the measurements come out of the same pass"""
    clip = locate(path, cache)
    if os.path.exists(clip.file(".npz")):
        try:
            return clip.load()
        except Exception:
            pass                      # damaged copy: make it again
    info = clip.info = probe(path)
    if info["dur"] < 0.1:
        return None

    ah = even(info["h"] * A_W / info["w"])
    pw, ph = preview_size(info)
    span = ["-ss", "0", "-t", f"{info['dur'] + 0.1:.3f}"]
    tmp = clip.file(f".{os.getpid()}-{threading.get_ident()}.part")
    cmd = ["ffmpeg", "-y", "-v", "error", "-nostdin", *chip(path), *span, "-i", local(path),
           "-map", "0:v:0", "-vf", f"fps={A_FPS},scale={A_W}:{ah}:flags=area", "-f", "rawvideo", "-pix_fmt", "gray", "-",
           "-map", "0:v:0", "-vf", f"fps={FPS},scale={pw}:{ph}:flags=area,format=yuvj420p", "-c:v", "mjpeg",
           "-q:v", "5", "-f", "mjpeg", local(tmp)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **quiet())
    _readers.add(p)
    fr, n = [], A_W * ah
    try:
        while True:
            if stop.is_set():
                raise Stopped()
            b = p.stdout.read(n)
            if len(b) < n:
                break
            fr.append(np.frombuffer(b, np.uint8).reshape(ah, A_W))
        p.wait()
        if stop.is_set():
            raise Stopped()
        with open(tmp, "rb") as fh:
            sizes = split_jpegs(fh.read())
        if not sizes or not fr:
            return None
        m = measure(fr) if len(fr) >= 3 else None
        step = max(3, math.ceil(len(fr) / 100))
        cv2.imwrite(clip.file(".jpg"), np.hstack([thumb(f) for f in fr[::step]]), [cv2.IMWRITE_JPEG_QUALITY, 82])
        np.save(clip.file(".npy"), np.stack(fr))
        os.replace(tmp, clip.file(".mjpg"))
        hist = np.stack([np.bincount(f.ravel()[::4], minlength=256) for f in fr]).astype(np.uint16)
        np.savez(clip.file(".tmp.npz"), sizes=np.array(sizes, np.int64), hist=hist, step=step / A_FPS,
                 info=np.array([info["w"], info["h"], info["dur"], info["fps"]], np.float64),
                 **(m or {k: np.zeros(0) for k in ("lap", "edge", "jerk", "pen", "mot")}))
        os.replace(clip.file(".tmp.npz"), clip.file(".npz"))      # last, so a half-made copy is never used
        return clip.load()
    finally:
        p.stdout.close()
        p.kill()
        p.wait()
        _readers.discard(p)
        if os.path.exists(tmp):
            os.remove(tmp)


def split_jpegs(data):
    """sizes of the jpegs in an mjpeg stream"""
    starts, i = [], data.find(b"\xff\xd8\xff")
    while i >= 0:
        starts.append(i)
        i = data.find(b"\xff\xd8\xff", i + 3)
    return [b - a for a, b in zip(starts, starts[1:] + [len(data)])]


def thumb(f):
    h, w = f.shape
    cw, ch = (h * 9 / 16, h) if w / h > 9 / 16 else (w, w * 16 / 9)
    x, y = int((w - cw) / 2), int((h - ch) / 2)
    return cv2.resize(f[y:y + int(ch), x:x + int(cw)], (T_W_, T_H_), interpolation=cv2.INTER_AREA)


def list_clips(directory):
    return [os.path.join(directory, f) for f in sorted(os.listdir(directory))
            if os.path.splitext(f)[1].lower() in EXT and not f.startswith(".")
            and os.path.isfile(os.path.join(directory, f))]
