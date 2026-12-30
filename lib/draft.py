"""choosing the cuts, the same way auto_v2.py does: same seed, same picks"""
import json
import os
import random
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from lib.film import A_FPS, FPS

TARGET = "60-90"          # seconds, a random length in this range
MIN_DUR, MAX_DUR = 1.0, 3.0
SPLIT_AT = 9.0            # clips this long get two picks
MIN_SPEED = 0.5           # slowest slow motion
MAX_SPEED = 1.5           # fastest clip speed
STEADY = 0.8              # how much shake counts
ZOOM_SPEED = 0.04         # per second
REPEAT_P = 0.25           # chance of the same zoom twice in a row
PUSH_THR = 0.03           # camera's own push per second that counts


def zs(a):
    a = np.asarray(a, np.float64)
    return (a - a.mean()) / (a.std() + 1e-6)


def saliency(g):
    """spectral-residual saliency (Hou & Zhang) + edge energy, same size as g"""
    small = cv2.resize(g.astype(np.float32), (64, 64), interpolation=cv2.INTER_AREA)
    F = np.fft.fft2(small)
    la, ph = np.log(np.abs(F) + 1e-6), np.angle(F)
    res = la - cv2.blur(la, (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(res + 1j * ph))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), 2.5)
    sal = cv2.resize(sal, (g.shape[1], g.shape[0]), interpolation=cv2.INTER_LINEAR)
    gb = cv2.GaussianBlur(np.asarray(g), (0, 0), 3).astype(np.float32)
    mag = np.hypot(cv2.Sobel(gb, cv2.CV_32F, 1, 0), cv2.Sobel(gb, cv2.CV_32F, 0, 1))
    return sal / (sal.max() + 1e-6) + 0.5 * mag / (mag.max() + 1e-6)


def pick_window(m, lo, hi, dur, rng, look=True):
    """look=False leaves the focus point for later: it is the slow part and uses no chance"""
    a = int(lo * A_FPS)
    b = min(len(m["lap"]), int(hi * A_FPS))
    k = max(3, min(b - a, int(round(dur * A_FPS))))
    last = max(a, b - k)
    starts = np.arange(a, last + 1)
    fq = zs(np.log1p(m["lap"])) + 0.4 * zs(m["edge"]) - 2 * m["pen"]
    cs = lambda x: np.r_[0, np.cumsum(x)]
    cf, cj, cl, cp = cs(fq), cs(m["jerk"]), cs(np.log1p(m["lap"])), cs(m["pen"])
    N = len(m["lap"])
    mean = lambda c, s: (c[min(s + k, N)] - c[s]) / max(1, min(s + k, N) - s)
    mf = np.array([mean(cf, s) for s in starts])
    mj = np.array([mean(cj, s) for s in starts])
    ws = mf - STEADY * zs(mj) if len(starts) > 1 else mf
    chosen = []
    for i in np.argsort(-ws):
        if all(abs(starts[i] - starts[j]) >= k // 2 for j in chosen):
            chosen.append(i)
        if len(chosen) == 3:
            break
    ci = rng.choices(chosen, weights=[0.5, 0.3, 0.2][:len(chosen)])[0]   # a bit of "feel"
    s = int(starts[ci])
    e = min(s + k, N)
    # cross-clip score: steadiness + exposure, a little sharpness (low-texture sea/sky must not lose)
    q = 0.3 * mean(cl, s) - 0.05 * mean(cj, s) - 3 * mean(cp, s)
    mot = m["mot"][s + 1:e]
    span = max(1e-3, (e - s) / A_FPS)
    push = float(mot[:, 3].sum() / span) if len(mot) else 0.0            # log-scale per second
    pan = float(np.hypot(mot[:, 0].sum(), mot[:, 1].sum()) / m["aw"] / span) if len(mot) else 0.0
    return {"start": round(s / A_FPS, 3), "score": round(float(q), 3), "push": round(push, 4),
            "pan": round(pan, 4), "focus": focus(m["fr"][s:e]) if look else (s, e)}


def focus(win):
    sal = sum(saliency(win[j]) for j in np.linspace(0, len(win) - 1, 3).astype(int))
    hh, ww = sal.shape
    yy, xx = np.mgrid[0:hh, 0:ww]
    prior = np.exp(-(((xx / ww - 0.5) / 0.45) ** 2 + ((yy / hh - 0.5) / 0.45) ** 2))
    sal = sal * (0.5 + 0.5 * prior)
    mask = sal >= np.percentile(sal, 85)
    wt = sal[mask]
    cx = float((xx[mask] * wt).sum() / wt.sum() / ww)
    cy = float((yy[mask] * wt).sum() / wt.sum() / hh)
    return [round(0.5 + 0.7 * (cx - 0.5), 3), round(0.5 + 0.7 * (cy - 0.5), 3)]


def allocate(pieces, target):
    """every clip is used at least once; second halves of long clips go first when over
    budget; if even that is too long, all shots get shorter"""
    for p in pieces:
        p["on"] = True
    drop_order = sorted([p for p in pieces if not p["primary"]], key=lambda p: p["score"])
    while sum(p["floor"] for p in pieces if p["on"]) > target and drop_order:
        drop_order.pop(0)["on"] = False
    on = [p for p in pieces if p["on"]]
    floors = sum(p["floor"] for p in on)
    if floors > target:
        k = target / floors
        for p in on:
            p["floor"] = max(min(0.5, p["floor"]), p["floor"] * k)
            p["want"] = p["floor"]
        target = max(target, sum(p["floor"] for p in on))
    room = target - sum(p["floor"] for p in on)
    extra = sum(p["want"] - p["floor"] for p in on)
    f = 1.0 if extra <= room else max(0.0, room / extra)
    for p in on:
        p["d"] = p["floor"] + (p["want"] - p["floor"]) * f
    for p in pieces:
        if not p["on"]:
            p["d"] = p["want"]


def parse_target(text, rng):
    """'85' -> 85 ; '60-90' -> random length in that range (different each seed)"""
    parts = [float(v) for v in str(text).replace(" ", "").split("-") if v]
    if len(parts) == 1:
        return parts[0]
    return round(rng.uniform(min(parts), max(parts)), 1)


NOTHING = {"start": 0.0, "score": -5.0, "push": 0.0, "pan": 0.0, "focus": [0.5, 0.5]}


def draft(clips, seed, target=TARGET):
    rng = random.Random(seed)
    target = parse_target(target, random.Random(seed * 7919 + 1))
    pieces = []
    for ci, clip in enumerate(clips):
        L, m = clip.seconds, clip.m
        ranges = [(0, L / 2), (L / 2, L)] if L >= SPLIT_AT else [(0, L)]
        mine = []
        for part, (lo, hi) in enumerate(ranges):
            avail = hi - lo
            out_max = avail / MIN_SPEED              # longest it can play, fully slowed down
            want = min(rng.uniform(MIN_DUR, MAX_DUR), out_max)
            sc = (pick_window(m, lo, hi, min(want, avail), rng, False) if m else NOTHING)["score"]
            mine.append({"ci": ci, "part": part, "lo": lo, "hi": hi, "avail": avail, "want": want,
                         "floor": min(MIN_DUR, out_max), "score": sc, "primary": False})
        max(mine, key=lambda p: p["score"])["primary"] = True
        pieces += mine
    allocate(pieces, target)

    segs = []
    for p in pieces:
        clip = clips[p["ci"]]
        d, avail = p["d"], p["avail"]
        speed = 1.0
        if avail < d - 1e-3:
            # too short for its slot: slow it down by a random amount, then pick a random interval
            speed = rng.uniform(MIN_SPEED, min(1.0, avail / d))
        src_dur = min(avail, d * speed)
        r = dict(pick_window(clip.m, p["lo"], p["hi"], src_dur, rng, False) if clip.m else NOTHING)
        r["start"] = round(min(r["start"], max(0.0, p["hi"] - src_dur)), 3)
        r.update({"clip": p["ci"], "part": p["part"], "dur": round(d, 3), "speed": round(speed, 3), "keep": p["on"]})
        segs.append(r)

    look = lambda s: focus(clips[s["clip"]].m["fr"][slice(*s["focus"])]) if clips[s["clip"]].m else s["focus"]
    with ThreadPoolExecutor(min(4, os.cpu_count() or 2)) as pool:
        for s, f in zip(segs, pool.map(look, segs)):
            s["focus"] = f

    # zoom: same speed everywhere, mostly alternating, sometimes repeated
    prev = rng.choice(["in", "out"])
    first = True
    for s in segs:
        amt = ZOOM_SPEED * s["dur"] * rng.uniform(0.75, 1.25)
        if abs(s["push"]) >= PUSH_THR:
            s["zoom"], s["amt"] = ("in" if s["push"] > 0 else "out"), round(0.5 * amt, 3)
        else:
            if s["keep"] and not first:
                prev = prev if rng.random() < REPEAT_P else ("out" if prev == "in" else "in")
            s["zoom"], s["amt"] = prev, round(amt, 3)
        if s["keep"]:
            prev = s["zoom"]
            first = False
    return target, segs


def simple(clips):
    """cuts to start from while the clips are still being read: the middle of each one"""
    each = min(MAX_DUR, max(MIN_DUR, 75 / len(clips)))
    out = []
    for ci, clip in enumerate(clips):
        L = clip.seconds
        for part, (lo, hi) in enumerate([(0, L / 2), (L / 2, L)] if L >= SPLIT_AT else [(0, L)]):
            d = min(each, hi - lo)
            out.append({"clip": ci, "part": part, "start": (lo + hi - d) / 2, "dur": d, "keep": part == 0, "early": True,
                        "zoom": ("in", "out")[len(out) % 2], "amt": ZOOM_SPEED * d})
    return out


def another(clip, start, src_dur):
    """a different good moment of the same clip"""
    if not clip.m:                    # not read yet: anywhere else in it
        room = max(0.0, clip.seconds - src_dur)
        far = max((random.uniform(0, room) for _ in range(4)), key=lambda t: abs(t - start))
        return {"start": round(far, 3), "focus": [0.5, 0.5]}
    rng, best = random.Random(), None
    lap = len(clip.m["lap"]) / A_FPS
    for _ in range(12):
        r = pick_window(clip.m, 0, clip.seconds, min(src_dur, clip.seconds), rng)
        r["start"] = round(min(r["start"], max(0.0, clip.seconds - src_dur)), 3)
        if best is None or abs(r["start"] - start) > abs(best["start"] - start):
            best = r
        if abs(r["start"] - start) >= src_dur / 2:
            return r
    if abs(best["start"] - start) < 0.15:       # the good ones are all here: go to the far end
        room = max(0.0, min(lap, clip.seconds) - src_dur)
        best["start"] = round(room if start < room / 2 else 0.0, 3)
        a = int(best["start"] * A_FPS)
        best["focus"] = focus(clip.m["fr"][a:max(a + 1, a + int(src_dur * A_FPS))])
    return best


# ----------------------------------------------------------------------------- the plan file, readable by auto_v2.py
def write_plan(path, seed, target, settings, shots, clips):
    segs = []
    for i, s in enumerate(shots):
        c = clips[s["clip"]]
        segs.append({"id": i, "file": c.name, "keep": s["keep"], "start": s["start"], "dur": s["dur"],
                     "speed": s["speed"], "zoom": s["zoom"], "amt": s["amt"], "focus": s["focus"], "tight": 0.0,
                     "stab": True, "part": s["part"], "lock": s["lock"], "early": s["early"],
                     "clip": c.info["path"]})
    head = {"version": 2, "seed": seed, "target": target, "bpm": None, "settings": settings}
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("{\n" + "".join(f" {json.dumps(k)}: {json.dumps(v)},\n" for k, v in head.items()))
        fh.write(' "segments": [\n' + ",\n".join("  " + json.dumps(s) for s in segs) + "\n ]\n}\n")
    os.replace(tmp, path)


def read_plan(path, clips):
    """(seed, target, settings, shots), or None if it doesn't fit the clips in the folder"""
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
        index = {c.name: i for i, c in enumerate(clips)}
        segs = plan["segments"]
        if {s["file"] for s in segs} != set(index):
            return None
        shots = [clean(dict(s, clip=index[s["file"]]), clips) for s in segs]
        return int(plan["seed"]), float(plan["target"]), dict(plan["settings"]), shots
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def clean(s, clips):
    """a shot from outside, checked and kept inside its clip"""
    num = lambda v, lo, hi: min(hi, max(lo, _finite(v)))
    ci = s["clip"]
    if type(ci) is not int or not 0 <= ci < len(clips):
        raise ValueError("no such clip")
    L = clips[ci].seconds
    speed = num(s.get("speed", 1.0), 0.25, MAX_SPEED)
    dur = num(s["dur"], 1 / FPS, max(1 / FPS, L / speed))
    zoom = s.get("zoom", "none")
    fx, fy = s.get("focus") or (0.5, 0.5)
    return {"clip": ci, "part": int(num(s.get("part", 0), 0, 1)), "keep": bool(s.get("keep", True)),
            "lock": bool(s.get("lock", False)), "early": bool(s.get("early", False)), "start": round(num(s["start"], 0.0, max(0.0, L - dur * speed)), 3),
            "dur": round(dur, 4), "speed": round(speed, 3), "zoom": zoom if zoom in ("in", "out") else "none",
            "amt": round(num(s.get("amt", 0.0), 0.0, 1.0), 4), "focus": [round(num(fx, 0, 1), 3), round(num(fy, 0, 1), 3)]}


def _finite(v):
    v = float(v)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError("not a number")
    return v
