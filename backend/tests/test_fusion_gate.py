"""The anti-spoof model is a gate for ALLOW: other, near-constant votes must not outvote it."""
import pytest

from app import fusion
from app.config import load_thresholds
from app.types import Signal

CFG = load_thresholds()
IDENT = {"best": 0.9, "best_id": "p", "second": 0.0, "mode": "1:1", "consistency": 0.99}


def sig(antispoof, device=1.0, planar=0.85, moire=0.90, blinks=1, move=0.06, rot=0.01):
    return {
        "antispoof": Signal("antispoof", antispoof, hard_spoof=1 - antispoof if antispoof is not None else 0.0),
        "device": Signal("device", device),
        "planar": Signal("planar", planar, detail={"conclusive": False}),
        "moire": Signal("moire", moire),
        "motion": Signal("motion", 1.0, detail={"blinks": blinks, "move": move, "rot": rot}),
    }


def decide(signals):
    return fusion.decide(signals, IDENT, True, [], CFG)


def test_clear_live_is_allowed():
    assert decide(sig(0.999))["outcome"] == "ALLOW"


def test_replayed_video_pattern_is_not_allowed():
    # the two recorded phone videos that used to be ALLOWed: anti-spoof 0.27 / 0.31, every other vote live-looking
    for a in (0.2655, 0.3126):
        out = decide(sig(a))
        assert out["outcome"] != "ALLOW", out


@pytest.mark.parametrize("a", [0.50, 0.78, 0.90, 0.949])
def test_between_attack_max_and_gate_needs_stepup(a):
    out = decide(sig(a))
    assert out["outcome"] == "REQUEST_VERIFICATION" and "liveness:antispoof_below_gate" in out["reasons"]


def test_gate_boundary():
    assert decide(sig(0.95))["outcome"] == "ALLOW"


def test_missing_antispoof_never_allows():
    assert decide(sig(None))["outcome"] != "ALLOW"


def test_very_low_antispoof_still_hard_denied():
    assert decide(sig(0.02))["outcome"] == "DENY"


def test_gate_does_not_relax_other_guards():
    assert decide(sig(0.999, blinks=0, move=0.0, rot=0.0))["outcome"] != "ALLOW"     # no motion evidence
    assert decide(sig(0.999, device=0.05))["outcome"] != "ALLOW"                      # phone found around the face


# ---------------- frozen / injected stills ----------------
def test_frozen_rule():
    from app.config import load_thresholds
    from app.fusion import is_frozen
    cfg = load_thresholds()
    live_with_one_repeat = [1.5] * 14 + [0.0]                       # seen on a real camera: must not be "frozen"
    still_with_jitter = [0.0] * 11 + [3.0, 3.0, 0.0, 0.0]          # dodged the old "every pair identical" test
    assert not is_frozen(live_with_one_repeat, cfg)
    assert is_frozen(still_with_jitter, cfg)
    assert is_frozen([0.0] * 15, cfg) and is_frozen([], cfg)


def test_one_to_one_claim_must_beat_everyone_else():
    from app.config import load_thresholds
    from app.fusion import decide
    cfg = load_thresholds()
    sig = {n: Signal(n, 0.99, detail={"blinks": 1}) for n in ("antispoof", "device", "planar", "moire", "motion")}
    other_matches_better = {**IDENT, "best": 0.60, "second": 0.80}
    out = decide(sig, other_matches_better, True, [], cfg)
    assert out["outcome"] != "ALLOW" and "identity:ambiguous" in out["reasons"]
