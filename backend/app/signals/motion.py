"""E. Natural motion: blink (baseline-relative EAR drop) + micro head movement.

Blink idea adapted from the KYC repo's liveness_service (baseline-relative threshold).
Eye extents use the 106-pt layout: left eye 33..42, right eye 87..96.
"""
import time
import numpy as np
from ..types import Signal

L_EYE = list(range(33, 43))
R_EYE = list(range(87, 97))


def eye_ratio(lm: np.ndarray) -> float:
    def r(idx):
        p = lm[idx]
        w = p[:, 0].max() - p[:, 0].min()
        h = p[:, 1].max() - p[:, 1].min()
        return h / (w + 1e-9)
    return float((r(L_EYE) + r(R_EYE)) / 2)


def count_blinks(ears, rel=0.82, floor=0.08):
    if len(ears) < 4:
        return 0
    base = float(np.percentile(ears, 75))
    thr = max(floor, base * rel)
    n, below = 0, False
    for e in ears:
        if e < thr and not below:
            n, below = n + 1, True
        elif e >= thr:
            below = False
    return n


class Motion:
    def run(self, frames) -> Signal:
        t0 = time.perf_counter()
        good = [f for f in frames if f.lm106 is not None]
        if len(good) < 4:
            return Signal("motion", None, detail={"error": "too_few_frames"})
        ears = [eye_ratio(f.lm106) for f in good]
        blinks = count_blinks(ears)
        ear_range = float(np.percentile(ears, 90) - np.percentile(ears, 10))
        # head micro-movement of the nose tip, normalised by inter-ocular distance
        iod = np.mean([np.linalg.norm(f.kps[1] - f.kps[0]) for f in good])
        nose = np.array([f.kps[2] for f in good])
        move = float(np.std(nose, axis=0).mean() / (iod + 1e-9))
        # head ROTATION (yaw wobble): a flat slide/shift changes no nose-vs-eyes geometry, a real head does
        yaw = [(f.kps[2][0] - (f.kps[0][0] + f.kps[1][0]) / 2) / (np.linalg.norm(f.kps[1] - f.kps[0]) + 1e-9) for f in good]
        rot = float(np.std(yaw))
        blink_s = 1.0 if blinks >= 1 else min(ear_range / 0.06, 0.6)
        move_s = min(move / 0.015, 1.0)
        live = float(0.6 * blink_s + 0.4 * move_s)
        return Signal("motion", live,
                      detail={"blinks": blinks, "ear_range": ear_range, "move": move, "rot": rot},
                      ms=(time.perf_counter() - t0) * 1000)
