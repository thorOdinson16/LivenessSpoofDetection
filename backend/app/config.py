from pathlib import Path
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
    return cfg
