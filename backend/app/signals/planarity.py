"""C. Flatness check: a photo/screen moves as one flat plane; a real 3D face leaves parallax.

Fit a homography between landmark sets of two frames. Flat target => tiny residual, real face => larger.
Residual is normalised by inter-ocular distance. If there is not enough motion the check is inconclusive.
"""
import time
import cv2
import numpy as np
from ..types import Signal

STABLE = (list(range(43, 52)) + list(range(97, 105)) + list(range(72, 87)) + [35, 39, 89, 93])


def _pair_residual(a: np.ndarray, b: np.ndarray, iod: float):
    pa, pb = a[STABLE].astype(np.float32), b[STABLE].astype(np.float32)
    motion = float(np.median(np.linalg.norm(pa - pb, axis=1)) / iod)
    H, mask = cv2.findHomography(pa, pb, cv2.RANSAC, 0.02 * iod)
    if H is None:
        return None
    proj = cv2.perspectiveTransform(pa[None], H)[0]
    res = float(np.sqrt(np.mean(np.sum((proj - pb) ** 2, axis=1))) / iod)
    return motion, res


class Planarity:
    MIN_MOTION = 0.04   # fraction of inter-ocular distance; below this the pair says nothing

    def run(self, frames, mid=0.5) -> Signal:
        t0 = time.perf_counter()
        good = [f for f in frames if f.lm106 is not None and f.kps is not None]
        if len(good) < 4:
            return Signal("planar", None, detail={"error": "too_few_frames"})
        iod = float(np.mean([np.linalg.norm(f.kps[1] - f.kps[0]) for f in good]))
        res_list, mot_list = [], []
        n = len(good)
        for gap in (2, 3, 4):           # compare frames a few steps apart so motion is measurable
            for i in range(0, n - gap):
                r = _pair_residual(good[i].lm106, good[i + gap].lm106, iod)
                if r and r[0] >= self.MIN_MOTION:
                    mot_list.append(r[0]); res_list.append(r[1])
        if len(res_list) < 2:
            return Signal("planar", 0.5, detail={"conclusive": False, "pairs": len(res_list)},
                          ms=(time.perf_counter() - t0) * 1000)
        res = float(np.median(res_list))
        # CALIBRATE: residual -> P(live). Provisional from one real face (0.005-0.0105 of IOD) vs a simulated
        # flat slide (0.0025-0.005). Soft evidence only: never a hard DENY until calibrated on real spoof clips.
        live = float(1.0 / (1.0 + np.exp(-(res - 0.0055) / 0.0015)))
        return Signal("planar", live, hard_spoof=0.0,
                      detail={"conclusive": True, "residual": res, "motion": float(np.median(mot_list)),
                              "pairs": len(res_list)},
                      ms=(time.perf_counter() - t0) * 1000)
