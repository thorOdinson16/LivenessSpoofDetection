"""Screen-pattern (whitened FFT peak, JPEG block grid excluded) and specular-glare checks.

Adapted from a teammate's kiosk implementation. Both are model-free and need only a face box (glare also excludes
glasses lenses, found from our eye landmarks, because lens reflections are normal on a real face).
"""
import time

import cv2
import numpy as np

from ...types import Signal

PEAK_FLAT, PEAK_SCREEN = 4.0, 9.0
GLARE_CLEAN, GLARE_BAD = 0.004, 0.04
L_EYE, R_EYE = list(range(33, 43)), list(range(87, 97))


def _crop(img, x, y, w, h):
    H, W = img.shape[:2]
    x0, y0, x1, y1 = int(max(0, x)), int(max(0, y)), int(min(W, x + w)), int(min(H, y + h))
    return img[y0:y1, x0:x1]


def moire_peak(img, bbox):
    """99.95th percentile of the radially whitened spectrum: high = periodic structure (screen pixel grid)."""
    x1, y1, x2, y2 = [float(v) for v in bbox]
    w, h = x2 - x1, y2 - y1
    g = cv2.cvtColor(_crop(img, x1 + .15 * w, y1 + .2 * h, .7 * w, .7 * h), cv2.COLOR_BGR2GRAY).astype(np.float32)
    n = min(g.shape[:2])
    if n < 64:
        return None
    oy, ox = (g.shape[0] - n) // 2, (g.shape[1] - n) // 2
    g = g[oy:oy + n, ox:ox + n]
    g = (g - g.mean()) * np.outer(np.hanning(n), np.hanning(n))
    mag = np.abs(np.fft.fftshift(np.fft.fft2(g)))
    fy, fx = np.indices((n, n)) - n // 2
    r = np.sqrt(fx ** 2 + fy ** 2) / (n / 2)
    band = (r > .15) & (r < .95) & (np.abs(fx) > 2) & (np.abs(fy) > 2)
    for k in (1, 2, 3):                                   # JPEG 8x8 block grid lines
        b = round(k * n / 8)
        for v in (fx, fy):
            band &= np.abs(np.abs(v) - b) > 1
    rb = np.minimum((r * 40).astype(int), 59)
    med = np.zeros(60)
    for i in np.unique(rb[band]):
        med[i] = np.median(mag[band & (rb == i)])
    return float(np.percentile(mag[band] / (med[rb[band]] + 1e-9), 99.95))


def glare_fraction(f):
    """Share of saturated pixels in the face crop, ignoring glasses lens regions."""
    x1, y1, x2, y2 = [float(v) for v in f.bbox]
    crop = _crop(f.image, x1, y1, x2 - x1, y2 - y1)
    if crop.size == 0:
        return None
    sat = np.all(crop >= 250, axis=2)
    if f.lm106 is not None:
        ox, oy = int(max(0, x1)), int(max(0, y1))
        fw = x2 - x1
        keep = np.ones(sat.shape, bool)
        for idx in (L_EYE, R_EYE):
            p = f.lm106[idx]
            cx, cy = p[:, 0].mean(), p[:, 1].mean()
            hw, hh = .18 * fw, .14 * fw
            keep[max(0, int(cy - hh) - oy):max(0, int(cy + hh) - oy), max(0, int(cx - hw) - ox):max(0, int(cx + hw) - ox)] = False
        if keep.any():
            sat = sat[keep]
    return float(np.mean(sat))


def _sharpest(frames, k=5):
    fs = [f for f in frames if f.bbox is not None]
    return sorted(fs, key=lambda f: f.quality.get("blur", 0.0), reverse=True)[:k]


def _ramp(x, lo, hi):
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


class ScreenPattern:
    def run(self, frames) -> Signal:
        t0 = time.perf_counter()
        peaks = [p for p in (moire_peak(f.image, f.bbox) for f in _sharpest(frames)) if p is not None]
        if not peaks:
            return Signal("screen_pattern", None, detail={"reason": "face too small"})
        peak = float(np.median(peaks))
        return Signal("screen_pattern", 1.0 - _ramp(peak, PEAK_FLAT, PEAK_SCREEN), detail={"peak": peak},
                      ms=(time.perf_counter() - t0) * 1000)


class Glare:
    def run(self, frames) -> Signal:
        t0 = time.perf_counter()
        fr = [x for x in (glare_fraction(f) for f in _sharpest(frames)) if x is not None]
        if not fr:
            return Signal("glare", None)
        frac = float(np.median(fr))
        return Signal("glare", 1.0 - _ramp(frac, GLARE_CLEAN, GLARE_BAD), detail={"frac": frac},
                      ms=(time.perf_counter() - t0) * 1000)
