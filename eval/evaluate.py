"""Compare baseline and frozen candidate on TEST people; write JSON and Markdown reports."""
import argparse
import math
import time
from collections import Counter
from pathlib import Path

import numpy as np

from common import DATA, ROOT, SCENARIOS, digest, read_rows, replay, validate_rows, write_json


def rate(k, n):
    return None if n == 0 else k / n


def wilson_upper(k, n):
    """Two-sided 95% Wilson interval's upper bound; clip independence is only an approximation."""
    if not n:
        return None
    z = 1.96
    p = k / n
    return (p + z*z/(2*n) + z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1+z*z/n)


def metrics(rows, decisions):
    scenarios = {}
    for scenario in SCENARIOS:
        selected = [(r, o) for r, o in zip(rows, decisions) if r["scenario"] == scenario]
        n = len(selected)
        c = Counter(o for _, o in selected)
        scenarios[scenario] = dict(n=n, allow=c["ALLOW"], verify=c["REQUEST_VERIFICATION"], deny=c["DENY"],
                                   attack_accept_rate=rate(c["ALLOW"], n) if scenario != "live" else None,
                                   attack_accept_wilson95_upper=wilson_upper(c["ALLOW"], n) if scenario != "live" else None)
    live = scenarios["live"]
    attacks = [(r, o) for r, o in zip(rows, decisions) if r["label"] == 0]
    return dict(scenarios=scenarios, attack_accept_rate=rate(sum(o == "ALLOW" for _, o in attacks), len(attacks)),
                live_deny_rate=rate(live["deny"], live["n"]), live_allow_rate=rate(live["allow"], live["n"]),
                live_non_allow_rate=rate(live["deny"]+live["verify"], live["n"]),
                verification_rate=rate(sum(o == "REQUEST_VERIFICATION" for o in decisions), len(rows)))


def evaluate(rows, model, cfg):
    validate_rows(rows)
    test = [r for r in rows if r["split"] == "test"]
    if rows[0]["extractor_fingerprint"] != model["extractor_fingerprint"]:
        raise ValueError("Candidate was trained with a different extractor")
    comparisons = {}
    predictions = {}
    for name, candidate in (("baseline", None), ("trained", model)):
        timings, decisions = [], []
        for r in test:
            start = time.perf_counter()
            decisions.append(replay(r, cfg, candidate))
            timings.append((time.perf_counter() - start) * 1000)
        comparisons[name] = metrics(test, decisions)
        comparisons[name]["fusion_replay_ms"] = {"p50": float(np.percentile(timings, 50)),
                                                  "p95": float(np.percentile(timings, 95)), "max": max(timings)}
        predictions[name] = decisions
    b, t = comparisons["baseline"], comparisons["trained"]
    improvement = (t["attack_accept_rate"] <= b["attack_accept_rate"] and
                   t["live_allow_rate"] >= b["live_allow_rate"] and
                   (t["attack_accept_rate"] < b["attack_accept_rate"] or t["live_allow_rate"] > b["live_allow_rate"]))
    observed = sorted({r["scenario"] for r in test})
    return dict(scope="Conditional liveness-only replay: assumes identity matches; no schedule or step-up",
                participants=sorted({r["participant"] for r in test}), test_clips=len(test),
                untested_scenarios=[s for s in SCENARIOS if s not in observed], comparisons=comparisons,
                observed_improvement=improvement, automatically_activated=False,
                interpretation="Preliminary, descriptive test result only. Do not tune using these test results.",
                latency_note="Fusion replay timings exclude model feature extraction, capture, network, identity and rendering. Two-second requirement NOT measured.",
                offline_feature_extraction_ms={k: float(np.percentile([r["feature_extraction_ms"] for r in test], q))
                                               for k, q in (("p50", 50), ("p95", 95))}
                                               if all("feature_extraction_ms" in r for r in test) else None,
                predictions=[dict(clip_id=r["clip_id"], scenario=r["scenario"], quality_ok=r["quality_ok"],
                                  baseline=predictions["baseline"][i], trained=predictions["trained"][i]) for i, r in enumerate(test)])


def markdown(report):
    lines = ["# Held-out liveness experiment", "", report["scope"], "",
             f"Test participants: {', '.join(report['participants'])}. Test clips: {report['test_clips']}.", "",
             "| Model | Scenario | Clips | ALLOW | VERIFY | DENY | Attack acceptance | 95% upper bound* |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    pct = lambda x: "N/A" if x is None else f"{100*x:.1f}%"
    for name, values in report["comparisons"].items():
        for scenario, s in values["scenarios"].items():
            lines.append(f"| {name} | {scenario} | {s['n']} | {s['allow']} | {s['verify']} | {s['deny']} | {pct(s['attack_accept_rate'])} | {pct(s['attack_accept_wilson95_upper'])} |")
    lines += ["", "*Wilson upper bound assumes independent clips; repeated clips from one person/device are correlated. This bound can overstate confidence.", "",
              "VERIFY is reported separately from DENY; neither means an attack was accepted. Live non-ALLOW includes both friction outcomes.", "",
              f"Observed improvement under the comparison rule: **{report['observed_improvement']}**. No automatic activation.", "",
              "Untested: " + (", ".join(report["untested_scenarios"]) or "none of the listed scenarios") + ".", "",
              report["interpretation"], "", report["latency_note"], "",
              "No identity FAR/FRR, certified APCER/BPCER, demographic fairness, mask robustness or end-to-end access security claims can be inferred from this experiment.", ""]
    lines += ["## Aggregate outcomes", "", "| Model | Attack acceptance | Live ALLOW | Live DENY | Live non-ALLOW | Verification rate |",
              "|---|---:|---:|---:|---:|---:|"]
    for name, m in report["comparisons"].items():
        lines.append("| " + name + " | " + " | ".join(pct(m[k]) for k in
                     ("attack_accept_rate", "live_allow_rate", "live_deny_rate", "live_non_allow_rate", "verification_rate")) + " |")
    lines += ["", "## Timing scope", "", "| Model | Fusion replay p50 (ms) | Fusion replay p95 (ms) |", "|---|---:|---:|"]
    for name, m in report["comparisons"].items():
        t = m["fusion_replay_ms"]
        lines.append(f"| {name} | {t['p50']:.3f} | {t['p95']:.3f} |")
    if report["offline_feature_extraction_ms"] is not None:
        t = report["offline_feature_extraction_ms"]
        lines += ["", f"Offline sequential feature extraction: p50 {t['p50']:.0f} ms, p95 {t['p95']:.0f} ms. This is not kiosk latency."]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--features", type=Path, default=DATA / "features.jsonl")
    p.add_argument("--model", type=Path, default=ROOT / "eval/artifacts/fusion_candidate.json")
    p.add_argument("--out", type=Path, default=ROOT / "eval/artifacts/report.json")
    args = p.parse_args()
    from app.config import load_thresholds
    from app.learned_fusion import load_model
    try:
        model = load_model(args.model)
        if model["dataset_sha256"] != digest(args.features):
            raise ValueError("Feature dataset changed after training; preserve the frozen test snapshot")
        if model["base_thresholds_sha256"] != digest(ROOT / "backend/config/thresholds.yaml"):
            raise ValueError("Baseline thresholds changed since training")
        cfg = load_thresholds(ROOT / "backend/config/thresholds.yaml")
        report = evaluate(read_rows(args.features), model, cfg)
    except (ValueError, FileNotFoundError) as e:
        p.error(str(e))
    report.update(dataset_sha256=digest(args.features), model_sha256=digest(args.model))
    write_json(args.out, report)
    md = args.out.with_suffix(".md")
    md.write_text(markdown(report), encoding="utf-8")
    print(f"Reports: {args.out}\n{md}\nObserved improvement: {report['observed_improvement']}; model remains inactive.")


if __name__ == "__main__":
    main()
