"""D. Screen-pattern check: periodic energy (moire / pixel grid) in the face crop's spectrum."""
import time
import cv2
import numpy as np
from ..types import Signal


def _peakiness(gray: np.ndarray) -> float:
    g = cv2.resize(gray, (256, 256)).astype(np.float32)
    g = (g - g.mean()) * np.outer(np.hanning(256), np.hanning(256)).astype(np.float32)
    mag = np.log1p(np.abs(np.fft.fftshift(np.fft.fft2(g))))
    yy, xx = np.indices(mag.shape)
    r = np.hypot(yy - 128, xx - 128)
    band = (r > 40) & (r < 120)                     # mid-high spatial frequencies
    v = mag[band]
    med, mad = np.median(v), np.median(np.abs(v - np.median(v))) + 1e-6
    z = (v - med) / (1.4826 * mad)
    # count of strongly isolated peaks (periodic structure), normalised
    return float((z > 6).mean() * 100)


class Moire:
    def run(self, frames, max_frames=4) -> Signal:
        t0 = time.perf_counter()
        good = [f for f in frames if f.bbox is not None]
        if not good:
            return Signal("moire", None)
        idx = np.linspace(0, len(good) - 1, min(max_frames, len(good))).round().astype(int)
        vals = []
        for i in idx:
            f = good[i]
            x1, y1, x2, y2 = [int(max(v, 0)) for v in f.bbox]
            crop = f.image[y1:y2, x1:x2]
            if crop.size == 0:
                continue
            vals.append(_peakiness(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)))
        if not vals:
            return Signal("moire", None)
        p = float(np.mean(vals))
        # CALIBRATE: map peakiness -> P(live); 0 peaks = live-looking
        live = float(1.0 / (1.0 + np.exp((p - 1.5) * 1.5)))
        return Signal("moire", live, detail={"peakiness": p}, ms=(time.perf_counter() - t0) * 1000)
