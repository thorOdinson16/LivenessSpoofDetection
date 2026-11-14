from pathlib import Path
import logging
import os
import yaml

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
# Secrets (AWS keys) come from the project-root .env; never logged or committed.
load_dotenv(ROOT.parent / ".env")
load_dotenv(ROOT / ".env")
MODELS_DIR = ROOT / "models"
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)


def load_thresholds(path: Path | None = None) -> dict:
    p = path or (ROOT / "config" / "thresholds.yaml")
    with open(p, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    calib = ROOT / "config" / "calibrated.yaml"  # optional override written by calibrate.py
    if path is None and calib.exists():
        with open(calib, "r", encoding="utf-8") as f:
            over = yaml.safe_load(f) or {}
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    model_path = os.environ.get("LIVENESS_FUSION_MODEL") if path is None else None
    if model_path:
        from .learned_fusion import extractor_fingerprint, load_model
        try:
            cfg["_learned_model"] = load_model(model_path)
            if calib.exists() or cfg["_learned_model"].get("extractor_fingerprint") != extractor_fingerprint():
                raise ValueError("Trained fusion does not match the installed extractor/configuration")
            cfg["liveness"]["live_hi"] = cfg["_learned_model"]["live_hi"]
            cfg["liveness"]["live_lo"] = cfg["_learned_model"]["live_lo"]
        except Exception:
            # Explicit activation with a broken artifact must NEVER silently fail open.
            cfg["_learned_error"] = True
            logging.getLogger("liveness.config").error("Requested trained fusion model is invalid; automatic ALLOW disabled")
    return cfg
