"""Fusion + fail-safe decision logic (see docs/SYSTEM_DESIGN.md section 4)."""
import numpy as np

ALLOW, VERIFY, DENY = "ALLOW", "REQUEST_VERIFICATION", "DENY"


def is_frozen(diffs: list[float], cfg: dict) -> bool:
    """Frozen / injected still: most consecutive frames identical. A real camera occasionally repeats a frame (seen in
    1 live clip of 34), so one duplicate is not an attack; but on the recordings every live burst changed in >= 93% of
    its frame pairs, so a burst where fewer than `frozen_min_changed` of them change is a still image, even if a few
    frames were jittered to dodge an "every frame identical" test."""
    if not diffs:
        return True
    lc = cfg["liveness"]
    changed = sum(d >= lc["frozen_diff"] for d in diffs)
    return changed < lc.get("frozen_min_changed", 0.5) * len(diffs)


def fuse_liveness(signals: dict, cfg: dict):
    if cfg.get("_learned_error"):
        return 0.5, [], ["trained_fusion"]
    if cfg.get("_learned_model") is not None:
        from .learned_fusion import SIGNALS, predict
        missing = [n for n in SIGNALS if signals.get(n) is None or signals[n].score is None]
        try:
            return predict(cfg["_learned_model"], signals), [n for n in SIGNALS if n not in missing], missing
        except Exception:
            return 0.5, [], list(set(missing + ["trained_fusion"]))
    w = cfg["liveness"]["weights"]
    z = float(cfg["liveness"]["bias"])
    used, missing = [], []
    for name, wt in w.items():
        s = signals.get(name)
        if s is None or s.score is None:
            missing.append(name)
            continue                      # neutral contribution
        z += wt * (s.score - 0.5) * 2.0
        used.append(name)
    return float(1 / (1 + np.exp(-z))), used, missing


def decide(signals: dict, ident: dict | None, quality_ok: bool, quality_reasons: list, cfg: dict) -> dict:
    lc, ic = cfg["liveness"], cfg["identity"]
    reasons: list[str] = []
    live, used, missing = fuse_liveness(signals, cfg)

    if not quality_ok:
        return dict(outcome=VERIFY, reasons=["quality:" + r for r in quality_reasons] or ["quality"],
                    live=live, signals_missing=missing, action="recapture")

    # hard spoof flags -> DENY
    a = signals.get("antispoof")
    if a and a.score is not None and (1 - a.score) > lc["antispoof_spoof_deny"]:
        reasons.append("antispoof_model")
    d = signals.get("device")
    if d and d.hard_spoof > lc["device_hard"]:
        reasons.append(f"device_in_view:{d.detail.get('class')}")
    p = signals.get("planar")
    if p and p.hard_spoof > lc["planar_hard"]:   # disabled (hard_spoof=0) until calibrated
        reasons.append("flat_surface_motion")
    if reasons:
        return dict(outcome=DENY, reasons=["spoof:" + r for r in reasons], live=live, signals_missing=missing)

    # identity
    iscore, ireason, iband = 0.0, None, "ok"
    if ident is None or ident.get("error"):
        ireason = f"identity:{(ident or {}).get('error', 'not_run')}"
        iband = "fail"
    else:
        iscore = ident["best"]
        if ident["consistency"] < ic["consistency_min"]:
            ireason, iband = "identity:inconsistent_faces", "fail"
        elif iscore < ic["id_lo"]:
            ireason, iband = "identity:no_match", "fail"
        elif iscore < ic["id_hi"]:
            ireason, iband = "identity:low_confidence", "mid"
        elif (iscore - ident.get("second", 0.0)) < ic["margin"] and ident.get("second", 0.0) > ic["id_lo"]:
            # 1:N: two people are too close to tell apart. 1:1: the face matches someone ELSE about as well as (or
            # better than) the claimed person, so the claim is not confirmed.
            ireason, iband = "identity:ambiguous", "mid"

    # second opinion (AWS Rekognition): if it is available and clearly disagrees, do not auto-allow
    aws = (ident or {}).get("aws") or {}
    if iband == "ok" and aws and not aws.get("error") and aws.get("person_indexed"):
        if aws.get("person_id") != ident.get("best_id") or aws.get("similarity", 0) < cfg.get("aws", {}).get("min_similarity", 0.80):
            ireason, iband = "identity:providers_disagree", "mid"

    if live <= lc["live_lo"]:
        return dict(outcome=DENY, reasons=["spoof:low_liveness"], live=live, signals_missing=missing)
    if iband == "fail":
        return dict(outcome=DENY, reasons=[ireason], live=live, signals_missing=missing)

    # ALLOW needs positive evidence of life and no clearly negative signal (anti single-signal-dominance)
    veto = [n for n in ("antispoof", "device", "moire") if signals.get(n) and signals[n].score is not None
            and signals[n].score < lc["veto_below"]]
    mo = signals.get("motion")
    alive = bool(mo and mo.score is not None and (mo.detail.get("blinks", 0) >= 1 or (
        mo.detail.get("move", 0) >= lc["min_move"] and mo.detail.get("rot", 0) >= lc["min_rot"])))
    # The pretrained anti-spoof model is the one check that separates live from attack on our recordings, so it is a
    # GATE, not one vote among five: on train+validation people every live clip scored >= 0.99 and every attack
    # <= 0.78, yet the other (near-constant, live-leaning) votes outvoted it and let replayed video through.
    a_sig = signals.get("antispoof")
    gate_min = lc.get("antispoof_allow_min", 0.95)
    gate_ok = bool(a_sig is not None and a_sig.score is not None and a_sig.score >= gate_min)

    if live >= lc["live_hi"] and iband == "ok" and alive and not veto and gate_ok:
        outcome, reasons = ALLOW, ["live_and_identity_match"]
    else:
        outcome = VERIFY
        reasons = ([ireason] if ireason else []) + (["liveness:low_confidence"] if live < lc["live_hi"] else [])
        if not alive:
            reasons.append("liveness:no_motion_evidence")
        if not gate_ok:
            reasons.append("liveness:antispoof_below_gate")
        reasons += ["liveness:veto_" + v for v in veto]

    # fail-safe: an unavailable check can never yield ALLOW
    if outcome == ALLOW and missing:
        outcome, reasons = VERIFY, ["check_unavailable:" + ",".join(missing)]
    return dict(outcome=outcome, reasons=reasons, live=live, signals_missing=missing,
                action="stepup" if outcome == VERIFY else None)
