"""Shared local experiment paths, feature records and liveness-only replay."""
import copy
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
DATA = ROOT / "eval" / "data"
SCENARIOS = ("live", "phone_photo", "phone_video", "printed_photo", "mask")
SPLITS = ("train", "validation", "test")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_rows(path):
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def signals_from(row):
    from app.types import Signal
    return {n: Signal(n, s.get("score"), s.get("hard", 0), s.get("detail", {}), s.get("ms", 0))
            for n, s in row["signals"].items()}


def validate_rows(rows, require_splits=True):
    """Reject person/session/content leakage before fitting OR reporting results."""
    if not rows:
        raise ValueError("No feature records. Record clips and run extract.py first.")
    seen = {k: {} for k in ("participant", "session", "content_sha256")}
    ids = set()
    fingerprints = set()
    for r in rows:
        if r["clip_id"] in ids:
            raise ValueError("duplicate clip_id")
        ids.add(r["clip_id"])
        split = r["split"]
        if split not in SPLITS or r["scenario"] not in SCENARIOS or r["label"] != int(r["scenario"] == "live"):
            raise ValueError("invalid labels or split")
        if r.get("consent") is not True:
            raise ValueError("missing participant consent")
        from app.learned_fusion import SIGNALS, feature_vector
        import numpy as np
        if set(r["signals"]) != set(SIGNALS):
            raise ValueError("feature record must contain every signal")
        expected = feature_vector(signals_from(r))
        actual = np.asarray(r["features"], dtype=float)
        if expected.shape != actual.shape or not np.allclose(expected, actual, atol=1e-10):
            raise ValueError("feature vector does not match recorded signals")
        for k in seen:
            v = r.get(k)
            if not v:
                raise ValueError("missing " + k)
            if v in seen[k] and seen[k][v] != split:
                raise ValueError(k + " leaks across splits")
            seen[k][v] = split
        fingerprints.add(r["extractor_fingerprint"])
    if len(fingerprints) != 1:
        raise ValueError("mixed feature extractor versions; re-extract all clips")
    if require_splits:
        for s in SPLITS:
            part = [r for r in rows if r["split"] == s]
            if {r["label"] for r in part} != {0, 1}:
                raise ValueError(s + " needs both live and attack clips")
    return rows


def replay(row, cfg, model=None, threshold=None):
    """Conditional liveness decision ONLY: assume a perfect identity match, no schedule/step-up."""
    from app import fusion
    c = copy.deepcopy(cfg)
    c.pop("_learned_model", None)
    c.pop("_learned_error", None)
    if model is not None:
        c["_learned_model"] = model
        c["liveness"]["live_lo"] = model["live_lo"]
        c["liveness"]["live_hi"] = model["live_hi"] if threshold is None else threshold
    if row.get("frozen"):
        return "DENY"
    identity = {"best": 1.0, "best_id": "evaluation-only", "second": 0.0, "mode": "1:1", "consistency": 1.0}
    return fusion.decide(signals_from(row), identity, row["quality_ok"], ["unusable_frames"], c)["outcome"]
