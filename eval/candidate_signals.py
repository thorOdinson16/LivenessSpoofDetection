"""Do the teammate's flatness / screen-pattern / glare checks separate live from attack better than ours?

Decision rule (fixed BEFORE looking): use only TRAIN and VALIDATION people. The held-out TEST person is excluded
unless --include-test is passed, and that is done once, after the rule is frozen. Descriptive only: 2 people.
"""
import argparse
import json
from pathlib import Path

import numpy as np

from common import DATA, ROOT, read_rows


def auc(pos, neg):
    if not pos or not neg:
        return None
    p, n = np.asarray(pos)[:, None], np.asarray(neg)[None, :]
    return round(float(np.mean((p > n) + 0.5 * (p == n))), 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", type=Path, default=DATA / "frozen-v1" / "features.jsonl")
    ap.add_argument("--include-test", action="store_true", help="only after the decision rule is frozen")
    a = ap.parse_args()
    import cv2
    from app import quality
    from app.config import load_thresholds
    from app.face_engine import FaceEngine
    from app.signals.experimental import flow_flatness, screen_glare
    from app.types import Frame

    cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
    eng = FaceEngine()
    eng.warmup()
    rows = [r for r in read_rows(a.features) if (a.include_test or r["split"] != "test") and r["quality_ok"] and not r["frozen"]]
    out = []
    for r in rows:
        d = DATA / "clips" / r["clip_id"]
        frames = []
        for i, ts in enumerate(r["timestamps"]):
            img = cv2.imread(str(d / f"{i:02d}.jpg"))
            f = Frame(img, ts)
            eng.analyse(f)
            quality.assess(f, cfg)
            frames.append(f)
        good = [f for f in frames if f.good]
        fl = flow_flatness.measure(good)
        peaks = [p for p in (screen_glare.moire_peak(f.image, f.bbox) for f in screen_glare._sharpest(good)) if p is not None]
        gl = [x for x in (screen_glare.glare_fraction(f) for f in screen_glare._sharpest(good)) if x is not None]
        out.append({"clip": r["clip_id"], "person": r["participant"], "scenario": r["scenario"], "label": r["label"],
                    "flow_ratio": fl.get("ratio"), "flow_reason": fl.get("reason"),
                    "moire_peak": float(np.median(peaks)) if peaks else None,
                    "glare_frac": float(np.median(gl)) if gl else None,
                    "old_planar": r["signals"]["planar"].get("score"), "old_moire": r["signals"]["moire"].get("score"),
                    "old_antispoof": r["signals"]["antispoof"].get("score")})
    (ROOT / "eval/artifacts").mkdir(parents=True, exist_ok=True)
    (ROOT / "eval/artifacts/candidate_signals.json").write_text(json.dumps(out, indent=1), encoding="utf-8")

    def table(group, name):
        print(f"\n== {name}: {sum(o['label'] == 1 for o in group)} live / {sum(o['label'] == 0 for o in group)} attack clips")
        for label, key, sign in (("flow ratio (teammate)", "flow_ratio", 1), ("moire peak (teammate)", "moire_peak", -1),
                                 ("glare fraction (teammate)", "glare_frac", -1), ("flat score (ours, landmarks)", "old_planar", 1),
                                 ("screen pattern (ours)", "old_moire", 1), ("anti-spoof model (reference)", "old_antispoof", 1)):
            pos = [sign * o[key] for o in group if o["label"] == 1 and o[key] is not None]
            neg = [sign * o[key] for o in group if o["label"] == 0 and o[key] is not None]
            video = [sign * o[key] for o in group if o["scenario"] == "phone_video" and o[key] is not None]
            print(f"  {label:32} AUC all-attacks {auc(pos, neg)}  | video-only {auc(pos, video)}  (live n={len(pos)}, attack n={len(neg)})")

    table(out, "TRAIN + VALIDATION pooled")
    for p in sorted({o["person"] for o in out}):
        table([o for o in out if o["person"] == p], p)
    inc = [o for o in out if o["flow_ratio"] is None]
    print(f"\nclips where the flow flat test was inconclusive: {len(inc)} of {len(out)} "
          f"({sum(o['label'] == 1 for o in inc)} live, {sum(o['label'] == 0 for o in inc)} attack)")


if __name__ == "__main__":
    main()
