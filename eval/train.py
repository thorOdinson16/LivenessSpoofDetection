"""Fit on TRAIN people, select ALLOW threshold on VALIDATION people. Never fit on TEST."""
import argparse
import json
import time
from pathlib import Path

import numpy as np

from common import DATA, ROOT, digest, read_rows, replay, signals_from, validate_rows, write_json


def fit(rows, cfg, dataset_hash):
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn import __version__ as sklearn_version
    from app.learned_fusion import FEATURE_NAMES, SCHEMA, feature_vector, predict, validate_model

    validate_rows(rows)
    train = [r for r in rows if r["split"] == "train" and r["quality_ok"] and not r["frozen"]
             and all(s.get("score") is not None for s in r["signals"].values())]
    validation = [r for r in rows if r["split"] == "validation"]
    if {r["label"] for r in train} != {0, 1}:
        raise ValueError("Training needs usable live AND attack clips with every signal available")
    for label in (0, 1):
        if sum(r["label"] == label for r in train) < 5:
            raise ValueError("Need at least 5 usable training clips per class; collect more recordings")
    x = np.array([feature_vector(signals_from(r)) for r in train])
    y = np.array([r["label"] for r in train])
    start = time.perf_counter()
    scaler = StandardScaler().fit(x)  # TRAIN only
    clf = LogisticRegression(C=0.1, class_weight="balanced", solver="lbfgs", max_iter=2000, random_state=42)
    clf.fit(scaler.transform(x), y)
    fit_ms = (time.perf_counter() - start) * 1000
    if clf.n_iter_.max() >= clf.max_iter:
        raise ValueError("Classifier did not converge")
    model = dict(schema=SCHEMA, features=FEATURE_NAMES, classes=clf.classes_.tolist(),
                 mean=scaler.mean_.tolist(), scale=scaler.scale_.tolist(), coef=clf.coef_[0].tolist(),
                 intercept=float(clf.intercept_[0]), live_lo=cfg["liveness"]["live_lo"], live_hi=0.7,
                 status="candidate_not_activated", trained_at=time.time(), fit_ms=fit_ms,
                 sklearn_version=sklearn_version, extractor_fingerprint=rows[0]["extractor_fingerprint"],
                 dataset_sha256=dataset_hash, base_thresholds_sha256=digest(ROOT / "backend/config/thresholds.yaml"),
                 train_clips=len(train), train_excluded=sum(r["split"] == "train" for r in rows) - len(train),
                 participants={s: sorted({r["participant"] for r in rows if r["split"] == s})
                               for s in ("train", "validation", "test")},
                 limitations=["Small local dataset; no claim of generalization or ISO certification",
                              "Scores are not independently probability-calibrated",
                              "DENY threshold retained from provisional baseline; only ALLOW threshold selected"])
    validate_model(model)
    # Prove the portable runtime uses exactly the trained classifier's class-1 score.
    exported = np.array([predict(model, signals_from(r)) for r in train])
    if not np.allclose(exported, clf.predict_proba(scaler.transform(x))[:, 1], atol=1e-10):
        raise ValueError("JSON export parity failed")
    scores = [predict(model, signals_from(r)) for r in validation]
    low = max(0.5, model["live_lo"] + 0.01)
    candidates = sorted({low, 0.7, 0.8, 0.9, 0.95, 0.99, 1.0} |
                        {min(1.0, float(np.nextafter(s, 1.0))) for s in scores if s >= low})
    eligible = []
    for threshold in candidates:
        decisions = [replay(r, cfg, model, threshold) for r in validation]
        attacks_allowed = sum(r["label"] == 0 and o == "ALLOW" for r, o in zip(validation, decisions))
        live_allowed = sum(r["label"] == 1 and o == "ALLOW" for r, o in zip(validation, decisions))
        if attacks_allowed == 0:
            eligible.append((live_allowed, threshold))
    if not eligible:
        raise ValueError("No threshold met zero observed validation attack acceptance")
    # Maximise usable live acceptance subject to zero OBSERVED validation accepts; choose safer threshold on ties.
    n_live, threshold = max(eligible)
    model.update(live_hi=threshold, validation_live_allowed=n_live,
                 validation_live_total=sum(r["label"] == 1 for r in validation),
                 validation_attack_total=sum(r["label"] == 0 for r in validation),
                 threshold_rule="zero observed validation attack ALLOW; maximise live ALLOW; higher threshold breaks ties")
    return validate_model(model)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--features", type=Path, default=DATA / "features.jsonl")
    p.add_argument("--out", type=Path, default=ROOT / "eval/artifacts/fusion_candidate.json")
    args = p.parse_args()
    from app.config import load_thresholds
    cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
    try:
        model = fit(read_rows(args.features), cfg, digest(args.features))
    except (ValueError, FileNotFoundError) as e:
        p.error(str(e))
    write_json(args.out, model)
    print(f"Candidate saved: {args.out}\nFit: {model['fit_ms']:.1f}ms; ALLOW threshold: {model['live_hi']:.6f}")
    print(f"Validation live ALLOW: {model['validation_live_allowed']}/{model['validation_live_total']}; zero observed attack ALLOW.")
    print("Not activated. Run evaluate.py on the reserved test split. Zero observed errors does not prove zero risk.")


if __name__ == "__main__":
    main()
