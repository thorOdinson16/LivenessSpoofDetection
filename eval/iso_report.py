"""ISO/IEC 30107-3 style results for the BASELINE kiosk decision on the frozen recordings.

Per attack type: APCER = share of attack clips that got ALLOW (with 95% Wilson interval).
BPCER = share of live clips that got DENY; live friction (VERIFY) is reported separately.
Also a per-check AUC ablation. Metric layout adapted from a teammate's evaluation module.

Conditional liveness-only replay (identity assumed correct, no schedule or step-up). Descriptive only:
three people, phone replays only, no printed photos or masks. Does not change any threshold.
"""
import argparse
import math
from collections import Counter
from pathlib import Path

import numpy as np

from common import DATA, ROOT, SCENARIOS, digest, read_rows, replay, signals_from, validate_rows, write_json

SIGNAL_NAMES = {"antispoof": "Anti-spoof model", "device": "Phone/screen finder", "planar": "Flat-surface test",
                "moire": "Screen-pattern test", "motion": "Natural motion"}


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p, d = k / n, 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def rate(k, n):
    return {"k": k, "n": n, "rate": None if n == 0 else round(k / n, 4), "ci95": wilson(k, n)}


def auc(pos, neg):
    if not pos or not neg:
        return None
    p, n = np.asarray(pos)[:, None], np.asarray(neg)[None, :]
    return round(float(np.mean((p > n) + 0.5 * (p == n))), 3)


def summarise(rows, cfg):
    decisions = [replay(r, cfg) for r in rows]
    live = [(r, d) for r, d in zip(rows, decisions) if r["scenario"] == "live"]
    out = {"clips": len(rows), "participants": sorted({r["participant"] for r in rows}), "scenarios": {}}
    bpcer = rate(sum(d == "DENY" for _, d in live), len(live))
    out["live"] = {"clips": len(live), "allow": sum(d == "ALLOW" for _, d in live),
                   "verify": sum(d == "REQUEST_VERIFICATION" for _, d in live),
                   "deny": sum(d == "DENY" for _, d in live), "bpcer": bpcer,
                   "friction_rate": rate(sum(d != "ALLOW" for _, d in live), len(live))}
    for sc in SCENARIOS:
        if sc == "live":
            continue
        sel = [(r, d) for r, d in zip(rows, decisions) if r["scenario"] == sc]
        c = Counter(d for _, d in sel)
        apcer = rate(c["ALLOW"], len(sel))
        out["scenarios"][sc] = {"clips": len(sel), "allow": c["ALLOW"], "verify": c["REQUEST_VERIFICATION"], "deny": c["DENY"],
                                "apcer": apcer,
                                "acer": None if not sel or not live else round((apcer["rate"] + (bpcer["rate"] or 0)) / 2, 4),
                                "tested": bool(sel)}
    out["leaked_attacks"] = [{"clip_id": r["clip_id"], "scenario": r["scenario"], "participant": r["participant"],
                              "scores": {n: (None if s["score"] is None else round(s["score"], 3)) for n, s in r["signals"].items()}}
                             for r, d in zip(rows, decisions) if r["scenario"] != "live" and d == "ALLOW"]
    return out


def ablation(rows):
    """How well each check separates live from attack on its own (usable clips only). 1.0 = perfect, 0.5 = useless."""
    from app import fusion
    usable = [r for r in rows if r["quality_ok"] and not r["frozen"]]
    res = {}
    for name in SIGNAL_NAMES:
        pos = [r["signals"][name]["score"] for r in usable if r["label"] == 1 and r["signals"][name].get("score") is not None]
        neg = [r["signals"][name]["score"] for r in usable if r["label"] == 0 and r["signals"][name].get("score") is not None]
        res[name] = {"label": SIGNAL_NAMES[name], "auc": auc(pos, neg), "live_clips": len(pos), "attack_clips": len(neg)}
    return {"usable_clips": len(usable), "checks": res}


def md_table(title, s):
    pct = lambda r: "N/A" if r["rate"] is None else f"{100 * r['rate']:.1f}% ({100 * r['ci95'][0]:.0f}-{100 * r['ci95'][1]:.0f})"
    L = [f"### {title}", "", f"People: {', '.join(s['participants'])}. Clips: {s['clips']}.", "",
         "| Scenario | Clips | ALLOW | VERIFY | DENY | APCER (95% CI) | ACER |", "|---|---:|---:|---:|---:|---:|---:|"]
    lv = s["live"]
    L.append(f"| Live person | {lv['clips']} | {lv['allow']} | {lv['verify']} | {lv['deny']} | BPCER {pct(lv['bpcer'])} | |")
    for sc, v in s["scenarios"].items():
        if not v["tested"]:
            L.append(f"| {sc.replace('_', ' ')} | 0 | not tested | | | | |")
        else:
            acer = "N/A" if v["acer"] is None else f"{100 * v['acer']:.1f}%"
            L.append(f"| {sc.replace('_', ' ')} | {v['clips']} | {v['allow']} | {v['verify']} | {v['deny']} | {pct(v['apcer'])} | {acer} |")
    L += ["", f"Live friction (live clips that were not an immediate ALLOW): {pct(lv['friction_rate'])}.", ""]
    if s["leaked_attacks"]:
        L.append("Attack clips that received ALLOW: " + "; ".join(
            f"{a['scenario']} {a['clip_id'][:8]} ({a['participant']})" for a in s["leaked_attacks"]) + ".")
        L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--features", type=Path, default=DATA / "frozen-v1" / "features.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "eval/artifacts/iso_report.json")
    a = ap.parse_args()
    from app.config import load_thresholds
    cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
    rows = validate_rows(read_rows(a.features))
    test = [r for r in rows if r["split"] == "test"]
    report = {"scope": "Baseline decision, conditional liveness-only replay on frozen recordings (identity assumed correct)",
              "dataset_sha256": digest(a.features),
              "held_out_test": summarise(test, cfg), "all_people_descriptive": summarise(rows, cfg),
              "ablation_all_usable": ablation(rows), "ablation_test_only": ablation(test)}
    write_json(a.out, report)
    ab = report["ablation_all_usable"]
    abl = ["| Check | AUC (live vs attack) | Live clips | Attack clips |", "|---|---:|---:|---:|"] + [
        f"| {v['label']} | {v['auc']} | {v['live_clips']} | {v['attack_clips']} |" for v in ab["checks"].values()]
    md = ["# Results: baseline liveness decision on recorded clips", "", report["scope"] + ".", "",
          "**Read this first.** Three people, phone-photo and phone-video replays only, laptop webcam, indoor lighting. "
          "Printed photos and masks were not tested. Repeated clips from one person are correlated, so the confidence "
          "intervals (95% Wilson) are optimistic. These are descriptive numbers, not certified APCER/BPCER, and nothing "
          "was tuned on the held-out person. Quality-failed clips are kept: a capture the quality gate rejects becomes a "
          "recapture request, never an ALLOW.", "",
          md_table("Held-out test person (not used for any threshold)", report["held_out_test"]),
          md_table("All three people pooled (descriptive; the baseline weights were hand-set, not fitted)", report["all_people_descriptive"]),
          f"### Which checks carry the decision (per-check AUC, {ab['usable_clips']} usable clips)", "", *abl, "",
          "AUC 1.0 means the check alone perfectly separates live from attack; 0.5 means no separation. A check with a low "
          "AUC adds little on its own but may still help in combination.", "",
          "Timing, identity FAR/FRR, the schedule and step-up paths are not measured by this replay."]
    out_md = a.out.with_suffix(".md")
    out_md.write_text("\n".join(md), encoding="utf-8")
    print(f"Wrote {a.out}\nWrote {out_md}")


if __name__ == "__main__":
    main()
