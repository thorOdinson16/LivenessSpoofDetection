"""Flat-surface test by optical flow (adapted from a teammate's kiosk implementation).

Track real image corners inside the face with Lucas-Kanade flow. A photo or screen is a plane, so one homography
explains every track up to noise even when it moves; a real head that turns or changes expression leaves parallax
no homography can absorb. The measure is ratio = homography residual / similarity residual (low = flat, high = 3-D).
Model-free: needs only a face box per frame.
"""
import time

import cv2
import numpy as np

from ...types import Signal

LK = dict(winSize=(21, 21), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
MIN_MOTION = 0.01      # similarity residual / face width needed before a pair can judge
FLAT, DEEP = 0.22, 0.45


def fit_similarity(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    n = len(src)
    a = np.zeros((2 * n, 4), np.float64)
    a[0::2] = np.c_[src[:, 0], -src[:, 1], np.ones(n), np.zeros(n)]
    a[1::2] = np.c_[src[:, 1], src[:, 0], np.zeros(n), np.ones(n)]
    p, q, tx, ty = np.linalg.lstsq(a, dst.reshape(-1).astype(np.float64), rcond=None)[0]
    return np.array([[p, -q, tx], [q, p, ty]], np.float32)


def _residuals(src, dst):
    m = fit_similarity(src, dst)
    sim = np.linalg.norm(src @ m[:, :2].T + m[:, 2] - dst, axis=1)
    h, _ = cv2.findHomography(src, dst, 0)
    if h is None:
        return float(np.median(sim)), float("nan")
    pred = cv2.perspectiveTransform(src.reshape(-1, 1, 2), h).reshape(-1, 2)
    return float(np.median(sim)), float(np.median(np.linalg.norm(pred - dst, axis=1)))


def measure(frames) -> dict:
    """Raw measurement: {'ratio', 'pairs', 'max_motion'} or {'reason'} when inconclusive."""
    faces = [f for f in frames if f.bbox is not None]
    if len(faces) < 3:
        return {"reason": "too few face frames"}
    ref = max(faces, key=lambda f: f.quality.get("blur", 0.0))
    x1, y1, x2, y2 = [float(v) for v in ref.bbox]
    x, y, w, h = x1, y1, x2 - x1, y2 - y1
    H, W = ref.image.shape[:2]
    rx0, ry0, rx1, ry1 = int(max(0, x - .4 * w)), int(max(0, y - .4 * h)), int(min(W, x + 1.4 * w)), int(min(H, y + 1.4 * h))

    def gray(img):
        return cv2.cvtColor(img[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)

    g_ref = gray(ref.image)
    mask = np.zeros_like(g_ref)
    mask[int(y - ry0 + .1 * h):int(y - ry0 + .95 * h), int(x - rx0 + .12 * w):int(x - rx0 + .88 * w)] = 255
    p0 = cv2.goodFeaturesToTrack(g_ref, maxCorners=200, qualityLevel=0.005, minDistance=4, mask=mask)
    if p0 is None or len(p0) < 20:
        return {"reason": "too little face texture"}
    sr2 = hr2 = max_motion = 0.0
    used = 0
    for f in faces:
        if f is ref:
            continue
        g = gray(f.image)
        p1, st, _ = cv2.calcOpticalFlowPyrLK(g_ref, g, p0, None, **LK)
        pb, st2, _ = cv2.calcOpticalFlowPyrLK(g, g_ref, p1, None, **LK)
        ok = (st[:, 0] == 1) & (st2[:, 0] == 1) & (np.linalg.norm(pb - p0, axis=2)[:, 0] < 0.7)
        if ok.sum() < 20:
            continue
        sr, hr = _residuals(p0[ok, 0].astype(np.float32), p1[ok, 0].astype(np.float32))
        sr, hr = sr / w, hr / w
        max_motion = max(max_motion, sr)
        if sr < MIN_MOTION or not np.isfinite(hr):
            continue
        sr2, hr2, used = sr2 + sr * sr, hr2 + hr * hr, used + 1
    if used == 0:
        return {"reason": "not enough head motion", "max_motion": max_motion}
    return {"ratio": float(np.sqrt(hr2 / sr2)), "pairs": used, "max_motion": max_motion}


class FlowFlatness:
    def run(self, frames) -> Signal:
        t0 = time.perf_counter()
        m = measure(frames)
        if "ratio" not in m:
            return Signal("flow_flat", None, detail=m, ms=(time.perf_counter() - t0) * 1000)
        score = float(np.clip((m["ratio"] - FLAT) / (DEEP - FLAT), 0.0, 1.0))
        return Signal("flow_flat", score, detail=m, ms=(time.perf_counter() - t0) * 1000)
