"""Versioned features and portable JSON logistic inference; no sklearn needed at runtime."""
import json
import hashlib
from importlib.metadata import version
import math
from pathlib import Path

import numpy as np

SIGNALS = ("antispoof", "device", "planar", "moire", "motion")
DETAILS = (("antispoof", "real_min"), ("device", "conf"),
           ("planar", "residual"), ("planar", "conclusive"),
           ("moire", "peakiness"), ("motion", "blinks"),
           ("motion", "ear_range"), ("motion", "move"), ("motion", "rot"))
FEATURE_NAMES = ([n + ".score" for n in SIGNALS] +
                 [n + ".missing" for n in SIGNALS] + [n + "." + k for n, k in DETAILS])
SCHEMA = "liveness-fusion-v1"


def extractor_fingerprint() -> str:
    """Bind a trained artifact to signal code, thresholds, weights and numerical runtimes."""
    import cv2
    import onnxruntime
    root = Path(__file__).resolve().parent.parent
    h = hashlib.sha256()
    files = list((root / "app/signals").glob("*.py"))
    files += [root / "app" / n for n in ("face_engine.py", "quality.py", "learned_fusion.py")]
    files += [root / "config/thresholds.yaml"]
    files += list((root / "models").glob("*.onnx")) + list((root / "models").glob("*.pt"))
    for name in ("buffalo_l", "buffalo_s"):
        files += list((Path.home() / ".insightface/models" / name).glob("*.onnx"))
    for p in sorted(files):
        h.update(p.name.encode())
        with p.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
    h.update(f"{cv2.__version__}/{np.__version__}/{onnxruntime.__version__}".encode())
    h.update("/".join(version(n) for n in ("torch", "ultralytics", "insightface")).encode())
    return h.hexdigest()


def feature_vector(signals: dict) -> np.ndarray:
    """Same extractor used by experiments and the live kiosk. Missing scores are neutral."""
    def value(name, key, default):
        s = signals.get(name)
        raw = (getattr(s, "score", None) if key == "score" else getattr(s, "detail", {}).get(key)) if s else None
        if raw is None:
            return default
        x = float(raw)
        if not math.isfinite(x):
            raise ValueError("non-finite liveness feature")
        return x

    scores = [value(n, "score", 0.5) for n in SIGNALS]
    if any(x < 0 or x > 1 for x in scores):
        raise ValueError("invalid liveness score")
    missing = [float(signals.get(n) is None or signals[n].score is None) for n in SIGNALS]
    detail = [value(n, k, 0.0) for n, k in DETAILS]
    return np.array(scores + missing + detail, dtype=np.float64)


def validate_model(model: dict) -> dict:
    if model.get("schema") != SCHEMA or model.get("features") != FEATURE_NAMES or model.get("classes") != [0, 1]:
        raise ValueError("incompatible fusion model")
    for key in ("mean", "scale", "coef"):
        a = np.asarray(model[key], dtype=np.float64)
        if a.shape != (len(FEATURE_NAMES),) or not np.isfinite(a).all():
            raise ValueError("invalid model " + key)
        if key == "scale" and (a <= 0).any():
            raise ValueError("invalid model scale")
    if not math.isfinite(float(model["intercept"])):
        raise ValueError("invalid model intercept")
    lo, hi = float(model["live_lo"]), float(model["live_hi"])
    if not 0 <= lo < hi <= 1:
        raise ValueError("invalid model thresholds")
    return model


def load_model(path: str | Path) -> dict:
    return validate_model(json.loads(Path(path).read_text(encoding="utf-8")))


def predict(model: dict, signals: dict) -> float:
    x = feature_vector(signals)
    z = float(np.dot((x - model["mean"]) / model["scale"], model["coef"]) + model["intercept"])
    if not math.isfinite(z):
        raise ValueError("non-finite model prediction")
    return float(1 / (1 + np.exp(-np.clip(z, -700, 700))))
