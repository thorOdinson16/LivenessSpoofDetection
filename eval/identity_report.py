"""Identity error rates (false accept / false reject) of the face match, on the recorded live clips.

Each person is enrolled IN MEMORY from their first usable live clip (their sharpest 5 good frames), exactly as the kiosk
turns frames into a template; nothing is written to the real gallery and AWS is not used. Every OTHER live clip of that
person is a genuine attempt (against their own template) and an impostor attempt against each other person's template.
The enrolment clip is left out. Live clips the quality gate rejects are counted as capture failures (the kiosk would ask
for a recapture) and excluded. Approach to the evaluation gallery adapted from a teammate's evaluation module.

Descriptive only: 3 people, one webcam, a single-clip enrolment (the kiosk's guided enrolment has several poses, so false
rejects here are pessimistic), thresholds are the kiosk's provisional values.
"""
import argparse
import json
import math
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from common import DATA, ROOT, read_rows, write_json


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p, d = k / n, 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def rate(k, n):
    return {"k": k, "n": n, "rate": None if n == 0 else round(k / n, 4), "ci95": wilson(k, n)}


def stats(xs):
    return None if not xs else {"min": round(min(xs), 3), "median": round(float(np.median(xs)), 3), "max": round(max(xs), 3), "n": len(xs)}


def good_embeddings(eng, quality, cfg, clip_dir, timestamps, k):
    """Embeddings of the k sharpest good frames of a clip, and how many frames were good."""
    import cv2
    from app.types import Frame
    good = []
    for i, ts in enumerate(timestamps):
        img = cv2.imread(str(clip_dir / f"{i:02d}.jpg"))
        f = Frame(img, ts)
        eng.analyse(f)
        quality.assess(f, cfg)
        if f.good:
            good.append(f)
    top = sorted(good, key=lambda f: f.quality.get("blur", 0.0), reverse=True)[:k]
    embs = [e for e in (eng.embed(f) for f in top) if e is not None]
    return embs, len(good)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--features", type=Path, default=DATA / "frozen-v1" / "features.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "eval/artifacts/identity_report.json")
    a = ap.parse_args()
    from cryptography.fernet import Fernet
    from app import quality, vault
    from app.config import load_thresholds
    from app.face_engine import FaceEngine
    from app.identity import Gallery

    vault._f = Fernet(Fernet.generate_key())          # throwaway key: this evaluation never touches the real gallery or key
    cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
    id_hi, id_lo, min_good = cfg["identity"]["id_hi"], cfg["identity"]["id_lo"], cfg["quality"]["min_good_frames"]
    eng = FaceEngine()
    eng.warmup()

    live = [r for r in read_rows(a.features) if r["scenario"] == "live"]
    by_person = defaultdict(list)
    for r in live:
        by_person[r["participant"]].append(r)
    for rs in by_person.values():
        rs.sort(key=lambda r: r["captured_at"])

    # embeddings for every live clip (sharpest 3 good frames for probes, 5 for the enrolment template)
    probe, enrol, failures = {}, {}, []
    for pid, rs in by_person.items():
        for r in rs:
            d = DATA / "clips" / r["clip_id"]
            embs5, n_good = good_embeddings(eng, quality, cfg, d, r["timestamps"], 5)
            if n_good < min_good or len(embs5) < 3:
                failures.append({"person": pid, "clip": r["clip_id"][:8], "good_frames": n_good})
                continue
            enrol[r["clip_id"]] = embs5
            probe[r["clip_id"]] = embs5[:3]

    tmp = Path(tempfile.mkdtemp())
    gal = Gallery(path=tmp / "eval-gallery.json", store=None)
    enrolled_from = {}
    for pid, rs in by_person.items():
        first = next((r for r in rs if r["clip_id"] in enrol and len(enrol[r["clip_id"]]) >= 3), None)
        if first:
            gal.enroll(pid, pid, enrol[first["clip_id"]])
            enrolled_from[pid] = first["clip_id"]

    genuine, impostor, rank1 = [], [], []
    for pid, rs in by_person.items():
        for r in rs:
            cid = r["clip_id"]
            if cid not in probe or enrolled_from.get(pid) == cid:
                continue
            genuine.append(gal.match(probe[cid], pid)["best"])
            for other in gal.people:
                if other != pid:
                    impostor.append(gal.match(probe[cid], other)["best"])
            rank1.append(gal.match(probe[cid], None).get("best_id") == pid)

    g, i = np.array(genuine), np.array(impostor)
    rep = {
        "scope": "Face-match error rates on recorded live clips; in-memory gallery, single-clip enrolment, no AWS",
        "people": sorted(by_person), "enrolled_from_clip": {p: c[:8] for p, c in enrolled_from.items()},
        "thresholds": {"allow_needs_at_least": id_hi, "below_this_is_denied": id_lo},
        "genuine_attempts": len(g), "impostor_attempts": len(i), "capture_failures_excluded": failures,
        "genuine_scores": stats(g.tolist()), "impostor_scores": stats(i.tolist()),
        "frr_at_allow_threshold": rate(int((g < id_hi).sum()), len(g)),      # real person NOT immediately matched (needs step-up)
        "frr_hard_reject": rate(int((g < id_lo).sum()), len(g)),             # real person denied outright
        "far_at_allow_threshold": rate(int((i >= id_hi).sum()), len(i)),     # impostor matched well enough to ALLOW
        "far_at_deny_threshold": rate(int((i >= id_lo).sum()), len(i)),      # impostor above the deny line (would go to step-up)
        "rank1_1toN": rate(int(sum(rank1)), len(rank1)),
        "caveats": ["3 people, one webcam", "enrolment from one short clip (kiosk enrolment is multi-pose: real false rejects "
                    "should be lower)", "repeated clips of a person are correlated, intervals are optimistic"],
    }
    write_json(a.out, rep)
    pct = lambda r: "N/A" if r["rate"] is None else f"{100 * r['rate']:.1f}% ({r['k']}/{r['n']}, 95% CI {100 * r['ci95'][0]:.0f}-{100 * r['ci95'][1]:.0f}%)"
    md = ["# Identity error rates (recorded live clips)", "", rep["scope"] + ".", "",
          f"People: {', '.join(rep['people'])}. Genuine attempts: {rep['genuine_attempts']}. Impostor attempts: {rep['impostor_attempts']}. "
          f"Capture failures excluded (recapture requested): {len(failures)}.", "",
          "| Measure | Result |", "|---|---|",
          f"| False reject at the ALLOW threshold ({id_hi}): real person not immediately matched | {pct(rep['frr_at_allow_threshold'])} |",
          f"| Hard reject below {id_lo}: real person denied outright | {pct(rep['frr_hard_reject'])} |",
          f"| **False accept at the ALLOW threshold ({id_hi}): impostor matched** | **{pct(rep['far_at_allow_threshold'])}** |",
          f"| Impostor above the deny line ({id_lo}) | {pct(rep['far_at_deny_threshold'])} |",
          f"| Face-only (1:N) correct person ranked first | {pct(rep['rank1_1toN'])} |", "",
          f"Genuine scores: {rep['genuine_scores']}. Impostor scores: {rep['impostor_scores']}.", "",
          "Caveats: " + "; ".join(rep["caveats"]) + ".", ""]
    a.out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
