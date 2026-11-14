"""Extract signal features from recorded bursts without AWS, gallery access or identity enrolment."""
import argparse
import hashlib
import json
import os
import time
from collections import Counter
from pathlib import Path

from common import DATA, ROOT, digest


def json_scalar(value):
    """YOLO detail values can be numpy scalars when a device is actually detected."""
    import numpy as np
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"Unsupported feature value: {type(value).__name__}")


def fingerprint():
    from app.learned_fusion import extractor_fingerprint
    return extractor_fingerprint()


def extract_clip(meta_path, engine, checks, cfg, fp):
    import cv2
    import numpy as np
    from app import quality
    from app.learned_fusion import feature_vector
    from app.types import Frame, Signal

    m = json.loads(meta_path.read_text(encoding="utf-8"))
    start = time.perf_counter()
    frames, content = [], hashlib.sha256()
    for i, ts in enumerate(m["timestamps"]):
        raw = (meta_path.parent / f"{i:02d}.jpg").read_bytes()
        content.update(raw)
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("corrupt image in " + m["clip_id"])
        f = Frame(image, ts)
        engine.analyse(f)
        quality.assess(f, cfg)
        frames.append(f)
    if content.hexdigest() != m["content_sha256"]:
        raise ValueError("clip content changed: " + m["clip_id"])
    if not cfg["min_frames"] <= len(frames) <= cfg["max_frames"]:
        raise ValueError("bad frame count")
    ts = [f.ts for f in frames]
    if any(b <= a for a, b in zip(ts, ts[1:])) or ts[-1] - ts[0] > cfg["max_ts_window_s"]:
        raise ValueError("invalid capture timing")
    good = [f for f in frames if f.good]
    gray = [cv2.cvtColor(cv2.resize(f.image, (96, 96)), cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames]
    diffs = [float(np.abs(a - b).mean()) for a, b in zip(gray, gray[1:])]
    results = {}
    errors = {}
    for name, check in checks.items():
        try:
            results[name] = check.run(good)
        except Exception as e:
            errors[name] = type(e).__name__
            results[name] = Signal(name, None, detail={"error": type(e).__name__})
    values = feature_vector(results).tolist()
    result = {**m, "label": int(m["scenario"] == "live"), "extractor_fingerprint": fp,
            "features": values, "quality_ok": len(good) >= cfg["quality"]["min_good_frames"],
            "good_frames": len(good), "quality_reasons": dict(Counter(r for f in frames for r in f.quality["reasons"])),
            "frozen": max(diffs) < cfg["liveness"]["frozen_diff"], "signal_errors": errors,
            "signals": {n: {"score": s.score, "hard": s.hard_spoof, "detail": s.detail, "ms": s.ms} for n, s in results.items()},
            "feature_extraction_ms": (time.perf_counter() - start) * 1000}
    # Normalize scalars here so every incremental caller gets portable feature rows too.
    return json.loads(json.dumps(result, default=json_scalar, allow_nan=False))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    clips = sorted((args.data / "clips").glob("*/metadata.json"))
    if not clips:
        p.error("No clips found. Run python eval/record.py and collect recordings first.")
    # Bound CPU thread fan-out before importing ONNX / torch; this is offline extraction, not a latency benchmark.
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    from app.config import load_thresholds
    from app.face_engine import FaceEngine
    from app.signals.antispoof import AntiSpoof
    from app.signals.device import DeviceFinder
    from app.signals.planarity import Planarity
    from app.signals.moire import Moire
    from app.signals.motion import Motion
    cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
    # CPU mirrors the kiosk's detector configuration; no biometric gallery is opened.
    engine = FaceEngine(providers=["CPUExecutionProvider"])
    checks = dict(antispoof=AntiSpoof(), device=DeviceFinder(), planar=Planarity(), moire=Moire(), motion=Motion())
    fp = fingerprint()
    out = args.out or args.data / "features.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for i, path in enumerate(clips, 1):
            row = extract_clip(path, engine, checks, cfg, fp)
            f.write(json.dumps(row, allow_nan=False) + "\n")
            f.flush()
            print(f"{i}/{len(clips)} {row['participant']} {row['scenario']}: good={row['good_frames']}/16 extraction={row['feature_extraction_ms']:.0f}ms", flush=True)
    tmp.replace(out)
    print(f"Features saved: {out}\nExtraction timing is NOT browser-to-decision latency.")


if __name__ == "__main__":
    main()
