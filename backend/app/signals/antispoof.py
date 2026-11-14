"""A. Passive anti-spoof: MiniFASNetV2 + MiniFASNetV1SE (Silent-Face-Anti-Spoofing) via ONNX.

Output classes: 0 = spoof-2D, 1 = real, 2 = spoof-3D. Score = P(real).
"""
import time
import cv2
import numpy as np
import onnxruntime as ort

from ..config import MODELS_DIR
from ..types import Signal

SPECS = [("MiniFASNetV2.onnx", 2.7), ("MiniFASNetV1SE.onnx", 4.0)]


def _crop(img, bbox, scale, out=80):
    h, w = img.shape[:2]
    x1, y1, x2, y2 = bbox
    bw, bh = x2 - x1, y2 - y1
    scale = min((h - 1) / bh, (w - 1) / bw, scale)
    nw, nh = bw * scale, bh * scale
    cx, cy = x1 + bw / 2, y1 + bh / 2
    l, t = cx - nw / 2, cy - nh / 2
    r, b = cx + nw / 2, cy + nh / 2
    if l < 0: r -= l; l = 0
    if t < 0: b -= t; t = 0
    if r > w - 1: l -= r - (w - 1); r = w - 1
    if b > h - 1: t -= b - (h - 1); b = h - 1
    c = img[int(max(t, 0)): int(b) + 1, int(max(l, 0)): int(r) + 1]
    return cv2.resize(c, (out, out))


def _softmax(x):
    e = np.exp(x - x.max())
    return e / e.sum()


class AntiSpoof:
    def __init__(self):
        self.sessions = []
        for fname, scale in SPECS:
            p = MODELS_DIR / fname
            if p.exists():
                self.sessions.append((ort.InferenceSession(str(p), providers=["CPUExecutionProvider"]), scale))
        self.available = len(self.sessions) > 0

    def run(self, frames, max_frames=5) -> Signal:
        t0 = time.perf_counter()
        if not self.available:
            return Signal("antispoof", None, detail={"error": "model_missing"})
        good = [f for f in frames if f.bbox is not None]
        if not good:
            return Signal("antispoof", None, detail={"error": "no_face"})
        idx = np.linspace(0, len(good) - 1, min(max_frames, len(good))).round().astype(int)
        probs = []
        for i in idx:
            f = good[i]
            per_model = []
            for sess, scale in self.sessions:
                x = _crop(f.image, f.bbox, scale).astype(np.float32).transpose(2, 0, 1)[None]
                logits = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]
                per_model.append(_softmax(logits))
            probs.append(np.mean(per_model, axis=0))
        probs = np.array(probs)
        real = float(probs[:, 1].mean())
        real_min = float(probs[:, 1].min())
        spoof = 1.0 - real
        return Signal(
            "antispoof", real,
            hard_spoof=spoof,
            detail={"real_mean": real, "real_min": real_min, "n": int(len(probs))},
            ms=(time.perf_counter() - t0) * 1000,
        )
