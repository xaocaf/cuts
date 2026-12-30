#!/usr/bin/env python3
"""CUTS Stabilizer V2: one-shot 2-D video stabilization.

Motion:  grid-balanced LK with background selection -> DIS flow -> ORB -> phase correlation -> coast
Path:    L1-optimal camera path with per-frame crop limits; a Gaussian path is used instead only
         when it fits the crop without being weakened AND measures clearly steadier
Extras:  one constant crop per shot, optional rolling-shutter correction

Module:  result = stabilize_frames(frames, fps=30, aspect_ratio=9/16)
         out = render_stabilized_frame(frames[i], i, result, (1080, 1920))
CLI:     python3 cuts_stabilizer.py shaky.mp4 out.mp4

Feed one continuous shot at a time. Needs numpy, scipy >= 1.9, opencv-python (CLI: ffmpeg).
"""
from __future__ import annotations

import argparse
import math
import subprocess
from dataclasses import asdict, dataclass
from typing import Optional, Sequence, Tuple

import cv2
import numpy as np
from scipy import sparse
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import linprog

GX, GY, PER_CELL = 6, 9, 10


@dataclass
class StabilizerConfig:
    tracking_width: int = 480          # thresholds below were set at this width
    max_crop: float = 0.20             # 0.20 = at most 1.2x zoom
    strength: float = 1.0
    orb_fallback: bool = True
    gaussian_candidate: bool = True
    smoothing_seconds: float = 0.75    # used by the Gaussian candidate only
    adaptive_strength: bool = False    # recovery mode: ease off where tracking is unreliable
    confidence_floor: float = 0.65
    readout: float = 0.0               # rolling-shutter readout / frame time; 0 = off


@dataclass
class StabilizationResult:
    matrices: np.ndarray               # (N,3,3), source -> stabilized, in source pixels
    crop_factor: float                 # constant zoom for the whole shot
    applied_strength: float
    confidence: np.ndarray
    method: Tuple[str, ...]
    aspect_ratio: float
    width: int
    height: int
    focus: Tuple[float, float]
    diagnostics: dict
    velocity: Optional[np.ndarray] = None   # (N,4) source px / rad, for rolling shutter
    readout: float = 0.0


# ------------------------------------------------------------------ motion


def _cells(p, w, h):
    return (np.clip(p[:, 0] * GX / w, 0, GX - 1).astype(int)
            + GX * np.clip(p[:, 1] * GY / h, 0, GY - 1).astype(int))


def _features(g):
    """corners spread over the whole frame, so one textured object cannot dominate"""
    p = cv2.goodFeaturesToTrack(g, 1500, 0.003, 7, blockSize=5)
    if p is None:
        return np.empty((0, 2), np.float32)
    p = p.reshape(-1, 2)
    cell, count, keep = _cells(p, g.shape[1], g.shape[0]), {}, []
    for i, c in enumerate(cell):          # already ordered by corner strength
        count[c] = count.get(c, 0) + 1
        if count[c] <= PER_CELL:
            keep.append(i)
    return p[keep]


def _lsq(p, q, wt):
    """weighted similarity q = [a -b; b a] p + t"""
    x, y = p[:, 0], p[:, 1]
    o, z = np.ones_like(x), np.zeros_like(x)
    J = np.r_[np.c_[o, z, x, -y], np.c_[z, o, y, x]]
    s = np.sqrt(np.r_[wt, wt])
    return np.linalg.lstsq(J * s[:, None], q.T.ravel() * s, rcond=None)[0]


def _residual(m, p, q):
    tx, ty, a, b = m
    return np.hypot(a * p[:, 0] - b * p[:, 1] + tx - q[:, 0], b * p[:, 0] + a * p[:, 1] + ty - q[:, 1])


def _background(p0, p1, w, h, pred):
    """pick the motion that best explains the BACKGROUND, not just the most points"""
    if len(p0) < 8:
        return None
    ctr = np.array([w / 2, h / 2], np.float32)
    a, b = p0 - ctr, p1 - ctr
    cell = _cells(p0, w, h)
    border = np.array([c % GX in (0, GX - 1) or c // GX in (0, GY - 1) for c in range(GX * GY)])
    cweight = np.where(border, 1.6, 1.0)
    cands, rest = [], np.arange(len(a))
    for _ in range(3):                    # up to three competing motions
        if len(rest) < 8:
            break
        M, inl = cv2.estimateAffinePartial2D(a[rest], b[rest], method=cv2.RANSAC, ransacReprojThreshold=1.5)
        if M is None:
            break
        cands.append(np.array([M[0, 2], M[1, 2], M[0, 0], M[1, 0]], float))
        rest = rest[inl.ravel() == 0]
    best, best_score = None, 0
    for m in cands:
        inl = _residual(m, a, b) < 2.0
        if inl.sum() < 8:
            continue
        score = cweight[np.unique(cell[inl])].sum()
        if pred is not None:              # weak temporal prior
            d = math.hypot(m[0] - pred[0], m[1] - pred[1])
            score *= 0.65 + 0.35 * math.exp(-(d / 12.0) ** 2)
        if score > best_score:
            best, best_score = m, score
    if best is None:
        return None
    for thr in (3.0, 2.0, 1.5, 1.2):      # Tukey refinement, every cell counts about equally
        r = _residual(best, a, b)
        inl = r < thr
        if inl.sum() < 8:
            break
        per_cell = np.bincount(cell[inl], minlength=GX * GY)
        wt = np.where(inl, (1 - np.minimum(r / thr, 1) ** 2) ** 2, 0) / np.sqrt(np.maximum(per_cell[cell], 1))
        best = _lsq(a, b, wt + 1e-9)
    inl = _residual(best, a, b) < 1.5
    conf = math.sqrt(inl.mean() * len(np.unique(cell[inl])) / (GX * GY))
    tx, ty, ca, sa = best
    return (np.array([tx, ty, math.atan2(sa, ca), math.log(max(math.hypot(ca, sa), 1e-3))]),
            float(np.clip(conf, 0, 1)))


def _rect(p, v, readout, w, h):
    """move rolling-shutter points to where a global shutter would have seen them"""
    q = p - (w / 2, h / 2)
    tau = readout * q[:, 1:] / h
    return (p - (v[:2] + v[2] * np.c_[-q[:, 1], q[:, 0]] + v[3] * q) * tau).astype(np.float32)


def _klt(prev, cur, pred, rs=None):
    p0 = _features(prev)
    if len(p0) < 8:
        return None
    h, w = prev.shape
    lk = dict(winSize=(21, 21), maxLevel=4)
    guess, flags = None, 0
    if pred is not None:
        guess, flags = (p0 + pred[:2].astype(np.float32)).copy(), cv2.OPTFLOW_USE_INITIAL_FLOW
    p1, s1, _ = cv2.calcOpticalFlowPyrLK(prev, cur, p0, guess, flags=flags, **lk)
    pb, s2, _ = cv2.calcOpticalFlowPyrLK(cur, prev, p1, None, **lk)
    ok = (s1.ravel() == 1) & (s2.ravel() == 1) & (np.linalg.norm(p0 - pb, axis=1) < 1.0)
    if ok.sum() < max(20, 0.15 * len(p0)):
        return None
    return _fit(p0[ok], p1[ok], w, h, pred, rs)


def _fit(a, b, w, h, pred, rs):
    if rs:
        a, b = _rect(a, rs[0], rs[2], w, h), _rect(b, rs[1], rs[2], w, h)
    return _background(a, b, w, h, pred)


def _dense(dis, prev, cur, pred, rs=None):
    f = dis.calc(prev, cur, None)
    b = dis.calc(cur, prev, None)
    h, w = prev.shape
    y, x = np.mgrid[8:h - 8:12, 8:w - 8:12]
    p0 = np.c_[x.ravel(), y.ravel()].astype(np.float32)
    p1 = p0 + f[y.ravel(), x.ravel()]
    xi = np.clip(p1[:, 0].round().astype(int), 0, w - 1)
    yi = np.clip(p1[:, 1].round().astype(int), 0, h - 1)
    ok = np.linalg.norm(p1 + b[yi, xi] - p0, axis=1) < 1.0
    if ok.sum() < 0.25 * len(p0):
        return None
    return _fit(p0[ok], p1[ok], w, h, pred, rs)


def _orb(prev, cur, rs=None):
    """wide-baseline matching for jumps too large for optical flow; no temporal prior on purpose"""
    orb = cv2.ORB_create(nfeatures=1000, edgeThreshold=15, fastThreshold=7)
    k1, d1 = orb.detectAndCompute(prev, None)
    k2, d2 = orb.detectAndCompute(cur, None)
    if d1 is None or d2 is None:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d1, d2, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.76 * p[1].distance]
    if len(good) < 20:
        return None
    a = np.float32([k1[m.queryIdx].pt for m in good])
    b = np.float32([k2[m.trainIdx].pt for m in good])
    h, w = prev.shape
    r = _fit(a, b, w, h, None, rs)
    return r if r and r[1] >= 0.2 else None


def estimate_motion(grays, readout=0.0, orb_fallback=True, _vel=None):
    """returns motion (n,4) [dx, dy, rot, logscale] about the centre, confidence (n,), method names"""
    n = len(grays)
    h, w = grays[0].shape
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    mot, conf, methods, pred = np.zeros((n, 4)), np.ones(n), ["anchor"] * n, None
    for i in range(1, n):
        a, b = grays[i - 1], grays[i]
        rs = (_vel[i - 1], _vel[i], readout) if _vel is not None else None
        name, r = "lk", _klt(a, b, pred, rs)
        if r is None:
            name, r = "dense", _dense(dis, a, b, pred, rs)
        if r is None and orb_fallback:
            name, r = "orb", _orb(a, b, rs)
        if r is None:
            (dx, dy), resp = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32), win)
            if resp > 0.15 and math.hypot(dx, dy) < 0.2 * w:
                name, r = "phase", (np.array([dx, dy, 0.0, 0.0]), 0.55 * min(resp, 1.0))
            else:                                  # nothing trustworthy: coast and fade out
                name, r = "coast", (pred * 0.8 if pred is not None else np.zeros(4), 0.0)
        mot[i], conf[i] = r
        methods[i], pred = name, mot[i].copy()
    if n > 1:
        conf[0] = conf[1]
    if readout and _vel is None and n > 2:         # second pass with rows re-timed
        return estimate_motion(grays, readout, orb_fallback, rs_velocity(mot))
    return mot, conf, methods


# ------------------------------------------------------------------ camera path


def _diff(n, order):
    D = sparse.identity(n, format="csr")
    for k in range(order):
        m = n - k
        D = sparse.diags([-1, 1], [0, 1], shape=(m - 1, m), format="csr", dtype=float) @ D
    return D


def _output_velocity(mot, R):
    """frame-to-frame motion seen in the OUTPUT, as K @ U + k0 (first order, translation-invariant).
    U[t] = (dx, dy, rot*R, logscale*R) is the correction applied to frame t."""
    n = len(mot)
    mx, my, th, ls = mot[1:].T
    c, sn = np.exp(ls) * np.cos(th), np.exp(ls) * np.sin(th)
    t, o = np.arange(n - 1), np.ones(n - 1)
    cur, prv = 4 * (t + 1), 4 * t
    ent = [(0, cur, o), (0, prv, -c), (0, prv + 1, sn), (0, cur + 2, -my / R), (0, cur + 3, mx / R),
           (1, cur + 1, o), (1, prv, -sn), (1, prv + 1, -c), (1, cur + 2, mx / R), (1, cur + 3, my / R),
           (2, cur + 2, o), (2, prv + 2, -o), (3, cur + 3, o), (3, prv + 3, -o)]
    K = sparse.csr_matrix((np.concatenate([v for _, _, v in ent]),
                           (np.concatenate([4 * t + r for r, _, _ in ent]), np.concatenate([col for _, col, _ in ent]))),
                          shape=(4 * (n - 1), 4 * n))
    return K, (mot[1:] * [1, 1, R, R]).ravel()


def _lp_block(mot, qx, qy, W, H, pad, R):
    """L1 optimal camera path. Borders are HARD constraints on every frame's four window corners.
    U = 0 is always feasible, so this cannot fail on violent footage."""
    n = len(mot)
    if n < 2:
        return np.zeros((n, 4))
    K, k0 = _output_velocity(mot, R)
    I4 = sparse.identity(4, format="csr")
    terms = []                                           # (weight, matrix, offset): |matrix @ U + offset|
    for wt, order in ((10.0, 0), (1.0, 1), (100.0, 2)):  # still, constant speed, constant acceleration
        if n - 1 > order:
            D = sparse.kron(_diff(n - 1, order), I4, format="csr")
            terms.append((wt, D @ K, D @ k0))
    terms.append((0.02, sparse.identity(4 * n, format="csr"), np.zeros(4 * n)))   # stay near the original
    N, E = 4 * n, sum(len(off) for _, _, off in terms)
    cost = np.r_[np.zeros(N), np.concatenate([np.full(len(off), wt) for wt, _, off in terms])]
    rows, rhs, start = [], [], 0
    for wt, M, off in terms:
        m = len(off)
        sel = sparse.hstack([sparse.csr_matrix((m, start)), sparse.identity(m), sparse.csr_matrix((m, E - start - m))])
        rows += [sparse.hstack([M, -sel]), sparse.hstack([-M, -sel])]
        rhs += [-off, off]
        start += m
    zE = sparse.csr_matrix((n, E))
    for j in range(4):
        x, y = qx[:, j], qy[:, j]
        for coef, q, lim in (((-1, 0, y / R, -x / R), x, W / 2 - pad[:, 0]),
                             ((0, -1, -x / R, -y / R), y, H / 2 - pad[:, 1])):
            data = np.stack([np.broadcast_to(v, (n,)) for v in coef], 1).ravel()
            G = sparse.csr_matrix((data, (np.repeat(np.arange(n), 4), np.arange(N))), shape=(n, N))
            rows += [sparse.hstack([G, zE]), sparse.hstack([-G, zE])]
            rhs += [np.maximum(lim - q, 0), np.maximum(lim + q, 0)]
    # corrections may not add up to a net zoom: otherwise the solver buys room with hidden crop
    zoom = sparse.csr_matrix((np.ones(n), (np.zeros(n), np.arange(3, N, 4))), shape=(1, N + E))
    lim = np.tile([0.5 * W, 0.5 * H, 0.15 * R, 0.12 * R], n)
    bounds = np.c_[np.r_[-lim, np.zeros(E)], np.r_[lim, np.full(E, np.inf)]]
    res = linprog(cost, A_ub=sparse.vstack(rows, format="csc"), b_ub=np.concatenate(rhs),
                  A_eq=zoom, b_eq=[0], bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError("path solver failed: " + res.message)
    return res.x[:N].reshape(n, 4) / [1, 1, R, R]


def _lp(mot, qx, qy, W, H, pad, R, block=150, lap=50):
    """long clips: solve overlapping blocks and cross-fade. The border constraints are linear,
    so a blend of two in-bounds corrections is also in bounds."""
    n = len(mot)
    if n <= block + lap:
        return _lp_block(mot, qx, qy, W, H, pad, R)
    out, total = np.zeros((n, 4)), np.zeros((n, 1))
    for a in range(0, n - lap, block - lap):
        b = min(a + block, n)
        ramp = np.clip((np.arange(b - a) + 1) / lap, 0, 1)
        wt = np.ones(b - a)
        if a:
            wt *= ramp ** 2 * (3 - 2 * ramp)
        if b < n:
            r = ramp[::-1]
            wt *= r ** 2 * (3 - 2 * r)
        wt = wt[:, None] + 1e-6
        out[a:b] += wt * _lp_block(mot[a:b], qx[a:b], qy[a:b], W, H, pad[a:b], R)
        total[a:b] += wt
    return out / total


def rs_velocity(mot):
    nxt = np.r_[mot[1:], mot[-1:]]
    prv = np.r_[mot[1:2], mot[1:]]
    return (nxt + prv) / 2


def _corners(cx, cy, vw, vh, W, H):
    sx, sy = np.array([-1, 1, 1, -1]), np.array([-1, -1, 1, 1])
    return (cx - W / 2)[:, None] + sx * vw[:, None] / 2, (cy - H / 2)[:, None] + sy * vh[:, None] / 2


def overshoot(u, qx, qy, W, H, pad):
    """exact (not linearised) distance in px by which each frame leaves the source"""
    s = np.exp(u[:, 3])[:, None]
    c, sn = np.cos(u[:, 2])[:, None], np.sin(u[:, 2])[:, None]
    x, y = qx - u[:, 0:1], qy - u[:, 1:2]
    px, py = (c * x + sn * y) / s, (-sn * x + c * y) / s
    return np.c_[(np.abs(px) - (W / 2 - pad[:, :1])).max(1), (np.abs(py) - (H / 2 - pad[:, 1:])).max(1)]


def solve_path(mot, W, H, window, crop_max=0.20, readout=0.0):
    """window(margin) -> (cx, cy, vw, vh) arrays in tracking pixels.
    Returns (correction (n,4) in px/rad/log, margin). One constant crop per shot."""
    n = len(mot)
    R = 0.35 * math.hypot(W, H)
    v = rs_velocity(mot) if n > 1 else mot
    pad0 = np.c_[np.abs(v[:, 0]) + np.abs(v[:, 2]) * H / 2,
                 np.abs(v[:, 1]) + np.abs(v[:, 2]) * W / 2] * readout / 2

    def solve(m):
        qx, qy = _corners(*window(m), W, H)
        pad = pad0 + 0.3
        for _ in range(4):                # tighten where the linearisation was optimistic
            u = _lp(mot, qx, qy, W, H, pad, R)
            over = overshoot(u, qx, qy, W, H, pad0)
            if over.max() <= 0.05:
                break
            pad = pad + np.maximum(over, 0) * 1.3
        bad = overshoot(u, qx, qy, W, H, pad0).max(1) > 0.5
        u[bad] *= 0.9
        jit = 0.0
        if n > 2:
            K, k0 = _output_velocity(mot, R)
            vel = (K @ (u * [1, 1, R, R]).ravel() + k0).reshape(-1, 4)
            jit = math.sqrt((np.diff(vel, axis=0) ** 2).mean())
        return u, jit * (1 + m)           # zooming in magnifies what is left

    margins = [m for m in (0.04, 0.08, 0.12, 0.16) if m < crop_max - 1e-9] + [crop_max]
    u_max, j_max = solve(margins[-1])
    for m in margins[:-1]:                # smallest crop that is nearly as smooth
        u, j = solve(m)
        if j <= 1.10 * j_max + 0.01:
            return u, m
    return u_max, margins[-1]


def _mat(p, W, H):
    """(dx, dy, rot, logscale) about the frame centre -> 3x3"""
    s = math.exp(p[3])
    c, sn = s * math.cos(p[2]), s * math.sin(p[2])
    return np.array([[c, -sn, p[0] + W / 2 - c * W / 2 + sn * H / 2],
                     [sn, c, p[1] + H / 2 - sn * W / 2 - c * H / 2], [0, 0, 1.0]])


def _centre_params(M, W, H):
    centre = np.array([W / 2, H / 2, 1.0])
    d = (M @ centre - centre)[:2]
    return np.array([d[0], d[1], math.atan2(M[1, 0], M[0, 0]), math.log(math.hypot(M[0, 0], M[1, 0]))])


def _jitter(mot, u, W, H):
    """remaining shake, composing the transforms exactly (no small-angle shortcut)"""
    if len(mot) < 3:
        return 0.0
    B = [_mat(p, W, H) for p in u]
    vel = np.array([_centre_params(B[i] @ _mat(mot[i], W, H) @ np.linalg.inv(B[i - 1]), W, H)
                    for i in range(1, len(mot))])
    R = 0.35 * math.hypot(W, H)
    return float(np.sqrt((np.diff(vel * [1, 1, R, R], axis=0) ** 2).mean()))


def _gaussian_path(mot, W, H, window, crop_max, sigma):
    """full-strength Gaussian smoothing of the composed camera pose.
    Returns (u, margin), or None if it cannot fit the crop budget without being weakened."""
    pose = [np.eye(3)]
    for p in mot[1:]:
        pose.append(_mat(p, W, H) @ pose[-1])
    P = np.array([_centre_params(M, W, H) for M in pose])
    P[:, 2] = np.unwrap(P[:, 2])
    Q = gaussian_filter1d(P, sigma, axis=0, mode="reflect", truncate=3.5)
    u = np.array([_centre_params(_mat(q, W, H) @ np.linalg.inv(M), W, H) for q, M in zip(Q, pose)])
    zoom = math.exp(float(u[:, 3].mean()))         # zoom hidden in the path counts as crop
    zero = np.zeros((len(u), 2))
    for m in np.linspace(0, crop_max, 11):
        if (1 + m) * max(zoom, 1.0) > 1 + crop_max + 1e-6:
            break
        qx, qy = _corners(*window(m), W, H)
        if overshoot(u, qx, qy, W, H, zero).max() <= 0.5:
            return u, float(m)
    return None


# ------------------------------------------------------------------ interface


def _to_gray_u8(frame):
    a = np.asarray(frame)
    if a.ndim == 3 and a.shape[2] >= 3:
        a = cv2.cvtColor(a[..., :3], cv2.COLOR_BGR2GRAY)
    elif a.ndim == 3 and a.shape[2] == 1:
        a = a[..., 0]
    if a.ndim != 2:
        raise ValueError("each frame must be grayscale, BGR or BGRA")
    if a.dtype != np.uint8:
        a = np.nan_to_num(a, nan=0.0, posinf=255.0, neginf=0.0)
        if np.issubdtype(a.dtype, np.floating) and a.max(initial=0) <= 1.0:
            a = a * 255.0
        a = np.clip(a, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(a)


def _base_crop(width, height, aspect_ratio):
    if not math.isfinite(aspect_ratio) or aspect_ratio <= 0:
        raise ValueError("aspect_ratio must be positive and finite")
    if width / height > aspect_ratio:
        return height * aspect_ratio, float(height)
    return float(width), width / aspect_ratio


def _view(width, height, ar, focus, zoom):
    bw, bh = _base_crop(width, height, ar)
    cx = float(np.clip(focus[0] * width, bw / 2, width - bw / 2))
    cy = float(np.clip(focus[1] * height, bh / 2, height - bh / 2))
    return cx, cy, bw / zoom, bh / zoom


def scale_correction_matrices(matrices, source_size, target_size):
    """rescale correction matrices between two (width, height) sizes of the same shot"""
    sx, sy = target_size[0] / source_size[0], target_size[1] / source_size[1]
    D = np.diag([sx, sy, 1.0])
    return D @ np.asarray(matrices, np.float64) @ np.linalg.inv(D)


def stabilize_frames(frames: Sequence[np.ndarray], fps: float = 30.0, aspect_ratio: Optional[float] = None,
                     config: Optional[StabilizerConfig] = None,
                     focus: Tuple[float, float] = (0.5, 0.5)) -> StabilizationResult:
    """stabilize one continuous shot; frames are grayscale or BGR, all the same size"""
    cfg = config or StabilizerConfig()
    if len(frames) == 0:
        raise ValueError("frames cannot be empty")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("fps must be positive and finite")
    if not 0 <= cfg.strength <= 1 or cfg.max_crop < 0 or cfg.tracking_width < 96 or cfg.readout < 0:
        raise ValueError("invalid configuration")
    grays = [_to_gray_u8(f) for f in frames]
    height, width = grays[0].shape
    if any(g.shape != (height, width) for g in grays):
        raise ValueError("all frames must have identical dimensions")
    ar = float(aspect_ratio or width / height)
    _base_crop(width, height, ar)
    if len(focus) != 2 or not np.isfinite(focus).all():
        raise ValueError("focus must be a finite (x, y) pair")
    focus = tuple(float(v) for v in np.clip(focus, 0, 1))

    tw = min(width, int(cfg.tracking_width))
    th = max(2, int(round(height * tw / width)))
    if min(tw, th) < 64:
        raise ValueError("frames are too small to track")
    if (tw, th) != (width, height):
        grays = [cv2.resize(g, (tw, th), interpolation=cv2.INTER_AREA) for g in grays]

    n = len(grays)
    mot, conf, methods = estimate_motion(grays, cfg.readout, cfg.orb_fallback)

    def window(m):
        o = np.ones(n)
        return tuple(v * o for v in _view(tw, th, ar, focus, 1 + m))

    u, margin = solve_path(mot, tw, th, window, cfg.max_crop, cfg.readout)
    path = "l1"
    if cfg.gaussian_candidate and not cfg.readout and n > 2:
        other = _gaussian_path(mot, tw, th, window, cfg.max_crop, max(1.0, cfg.smoothing_seconds * fps))
        if other and _jitter(mot, other[0], tw, th) * (1 + other[1]) < 0.9 * _jitter(mot, u, tw, th) * (1 + margin):
            (u, margin), path = other, "gaussian"

    # scaling a correction toward zero can never push the view off the frame
    local = np.full(n, float(cfg.strength))
    if cfg.adaptive_strength:
        smooth_conf = gaussian_filter1d(conf, max(0.5, 0.1 * fps), mode="nearest")
        local *= cfg.confidence_floor + (1 - cfg.confidence_floor) * np.clip(smooth_conf, 0, 1)
    u = u * local[:, None]

    matrices = scale_correction_matrices(np.array([_mat(p, tw, th) for p in u]), (tw, th), (width, height))
    if not np.isfinite(matrices).all():
        raise RuntimeError("non-finite correction matrices")
    velocity = rs_velocity(mot) if n > 1 else mot.copy()
    velocity = velocity * [width / tw, height / th, 1, 1]

    dropout = longest = 0
    for name in methods:
        dropout = dropout + 1 if name == "coast" else 0
        longest = max(longest, dropout)
    counts = {k: methods.count(k) for k in ("lk", "dense", "orb", "phase", "coast")}
    warnings = []
    if longest >= fps / 3:
        warnings.append(f"tracking lost for {longest} frames in a row; check this shot by eye")
    diagnostics = {"frames": n, "tracking_size": [tw, th], "tracking_methods": counts,
                   "valid_pair_fraction": 1 - counts["coast"] / max(1, n - 1),
                   "longest_dropout": longest, "mean_confidence": float(conf.mean()), "path": path,
                   "crop_factor": 1 + margin, "warnings": warnings, "config": asdict(cfg)}
    return StabilizationResult(matrices, float(1 + margin), float(local.mean()), conf, tuple(methods), ar,
                               width, height, focus, diagnostics, velocity, cfg.readout)


def render_matrix(result, index, source_size, output_size, extra_zoom=1.0):
    """source -> output 2x3 matrix (no rolling-shutter term; render_stabilized_frame has it)"""
    if not 0 <= index < len(result.matrices):
        raise IndexError("frame index is outside the stabilization result")
    sw, sh = map(int, source_size)
    ow, oh = map(int, output_size)
    if min(sw, sh, ow, oh) <= 0 or extra_zoom < 1:
        raise ValueError("sizes must be positive and extra_zoom at least 1")
    if abs(ow / oh / result.aspect_ratio - 1) > 1e-3:
        raise ValueError("recompute stabilization with the output aspect ratio")
    if abs((sw / sh) / (result.width / result.height) - 1) > 0.01:
        raise ValueError("source_size must keep the tracked aspect ratio")
    A = scale_correction_matrices(result.matrices[index], (result.width, result.height), (sw, sh))
    cx, cy, vw, vh = _view(sw, sh, result.aspect_ratio, result.focus, result.crop_factor * extra_zoom)
    S = np.array([[ow / vw, 0, -(cx - vw / 2) * ow / vw], [0, oh / vh, -(cy - vh / 2) * oh / vh], [0, 0, 1.0]])
    return (S @ A)[:2]


def render_stabilized_frame(frame, index, result, output_size=None, interpolation=cv2.INTER_CUBIC, extra_zoom=1.0):
    """warp one frame; it may be larger than the analysed frames if the aspect ratio matches"""
    H, W = frame.shape[:2]
    ow, oh = map(int, output_size or (W, H))
    M = render_matrix(result, index, (W, H), (ow, oh), extra_zoom)
    if not result.readout or result.velocity is None:
        return cv2.warpAffine(frame, M, (ow, oh), flags=interpolation, borderMode=cv2.BORDER_REPLICATE)
    Mi = np.linalg.inv(np.vstack([M, [0, 0, 1]])).astype(np.float32)
    y, x = np.mgrid[0:oh, 0:ow].astype(np.float32)
    px = Mi[0, 0] * x + Mi[0, 1] * y + Mi[0, 2]
    py = Mi[1, 0] * x + Mi[1, 1] * y + Mi[1, 2]
    vx, vy, vr = result.velocity[index, :3] * [W / result.width, H / result.height, 1]
    tau = result.readout * (py / H - 0.5)
    mx = (px + (vx - vr * (py - H / 2)) * tau).astype(np.float32)
    my = (py + (vy + vr * (px - W / 2)) * tau).astype(np.float32)
    return cv2.remap(frame, mx, my, interpolation, borderMode=cv2.BORDER_REPLICATE)


def stabilize_and_render(frames, fps=30.0, output_size=None, config=None, focus=(0.5, 0.5)):
    """returns (rendered_frames, result)"""
    ar = output_size[0] / output_size[1] if output_size else None
    result = stabilize_frames(frames, fps, ar, config, focus)
    return [render_stabilized_frame(f, i, result, output_size) for i, f in enumerate(frames)], result


def _frames(path, w, h, fps):
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", path, "-an", "-vf", f"fps={fps},scale={w}:{h}",
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
    try:
        while len(b := p.stdout.read(w * h * 3)) == w * h * 3:
            yield np.frombuffer(b, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()


def main():
    ap = argparse.ArgumentParser(description="CUTS Stabilizer V2 (one continuous shot)")
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--crop-max", type=float, default=0.20)
    ap.add_argument("--readout", type=float, default=0.0)
    a = ap.parse_args()
    cap = cv2.VideoCapture(a.src)
    ok, first = cap.read()
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    cap.release()
    if not ok:
        raise SystemExit("cannot read " + a.src)
    H, W = first.shape[0] // 2 * 2, first.shape[1] // 2 * 2
    cfg = StabilizerConfig(max_crop=a.crop_max, readout=a.readout)
    tw = min(W, cfg.tracking_width)
    th = int(round(H * tw / W / 2)) * 2
    res = stabilize_frames([_to_gray_u8(f) for f in _frames(a.src, tw, th, fps)], fps, W / H, cfg)
    d = res.diagnostics
    print(f"{d['frames']} frames, path {d['path']}, zoom {res.crop_factor:.2f}x, {d['tracking_methods']}")
    for w in d["warnings"]:
        print("warning:", w)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                            "-r", str(fps), "-i", "-", "-i", a.src, "-map", "0:v", "-map", "1:a?",
                            "-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", a.out],
                           stdin=subprocess.PIPE)
    for i, f in enumerate(_frames(a.src, W, H, fps)):
        if i >= len(res.matrices):
            break
        enc.stdin.write(render_stabilized_frame(f, i, res, (W, H)).tobytes())
    enc.stdin.close()
    if enc.wait():
        raise SystemExit("ffmpeg failed")


if __name__ == "__main__":
    main()