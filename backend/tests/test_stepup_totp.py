"""Authenticator-app step-up and the rule that codes only work after a matching face attempt."""
import datetime as dt
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import main, stepup, totp
from app.config import load_thresholds

IST = dt.timezone(dt.timedelta(minutes=330))
FRI_10 = dt.datetime(2026, 11, 13, 10, 0, tzinfo=IST)
FRI_22 = dt.datetime(2026, 11, 13, 22, 0, tzinfo=IST)
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"          # ASCII "12345678901234567890"


# ---------------- RFC 6238 ----------------
@pytest.mark.parametrize("t,expect8", [(59, "94287082"), (1111111109, "07081804"), (2000000000, "69279037")])
def test_rfc6238_reference_vectors(t, expect8):
    assert totp.code_at(RFC_SECRET, t // 30, digits=8) == expect8
    assert totp.code_at(RFC_SECRET, t // 30, digits=6) == expect8[-6:]


def test_clock_skew_window():
    now = 1_700_000_000.0
    step = int(now // 30)
    for d, ok in ((-1, True), (0, True), (1, True), (-2, False), (2, False)):
        assert (totp.verify(RFC_SECRET, totp.code_at(RFC_SECRET, step + d), now=now) is not None) is ok


def test_code_cannot_be_reused():
    now = 1_700_000_000.0
    code = totp.code_at(RFC_SECRET, int(now // 30))
    s = totp.verify(RFC_SECRET, code, now=now)
    assert s is not None
    assert totp.verify(RFC_SECRET, code, now=now, last_step=s) is None          # replay refused


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", None])
def test_malformed_codes_rejected(bad):
    assert totp.verify(RFC_SECRET, bad) is None


def test_provisioning_uri():
    uri = totp.provisioning_uri("ABC", "Ann (a1)")
    assert uri.startswith("otpauth://totp/") and "secret=ABC" in uri and "issuer=" in uri


# ---------------- endpoints ----------------
class Audit:
    def __init__(self):
        self.rows = []

    def write(self, kind, subject, payload):
        self.rows.append((kind, subject, payload))


class Gallery:
    def __init__(self, people):
        self.people, self.last_sync = people, time.time()

    def set_totp(self, pid, secret):
        self.people[pid]["totp"] = secret


def setup(monkeypatch, offline=False, now=FRI_10):
    people = {"adm": {"name": "A", "role": "admin", "totp": RFC_SECRET, "email": "a@example.com"},
              "stu": {"name": "S", "role": "student", "totp": RFC_SECRET},
              "nok": {"name": "N", "role": "staff", "totp": None}}
    main.state.clear()
    main.state.update(pipe=SimpleNamespace(cfg=load_thresholds(), gallery=Gallery(people)),
                      net=SimpleNamespace(offline=offline), audit=Audit(), otp=stepup.OtpProvider(),
                      guard=stepup.AttemptGuard(3, 60), clock_offset=None)
    monkeypatch.setattr(main, "kiosk_now", lambda: now)
    return people


def now_code():
    return totp.code_at(RFC_SECRET, int(time.time() // 30))


def test_code_without_a_face_attempt_is_refused(monkeypatch):
    setup(monkeypatch)
    with pytest.raises(HTTPException) as e:
        main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))
    assert e.value.status_code == 403


def test_code_after_face_attempt_allows_once(monkeypatch):
    setup(monkeypatch)
    main.register_pending("adm", "main-gate")
    out = main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))
    assert out["outcome"] == "ALLOW"
    with pytest.raises(HTTPException):                           # the attempt is consumed: a second entry needs a new face check
        main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))


def test_same_code_cannot_be_replayed_on_a_new_attempt(monkeypatch):
    setup(monkeypatch)
    main.register_pending("adm", "main-gate")
    code = now_code()
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=code))["outcome"] == "ALLOW"
    main.register_pending("adm", "main-gate")
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=code))["outcome"] == "DENY"


def test_three_wrong_codes_lock_out(monkeypatch):
    setup(monkeypatch)
    main.register_pending("adm", "main-gate")
    bad = "000000" if now_code() != "000000" else "111111"
    for _ in range(3):
        assert main.totp_verify(main.TotpVerify(person_id="adm", code=bad))["outcome"] == "DENY"
    with pytest.raises(HTTPException) as e:
        main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))     # even the right code is refused now
    assert e.value.status_code == 429


def test_person_without_authenticator(monkeypatch):
    setup(monkeypatch)
    main.register_pending("nok", "main-gate")
    with pytest.raises(HTTPException) as e:
        main.totp_verify(main.TotpVerify(person_id="nok", code="123456"))
    assert e.value.status_code == 409


def test_pending_attempt_expires(monkeypatch):
    setup(monkeypatch)
    main.register_pending("adm", "main-gate")
    main.state["pending"]["adm"]["ts"] -= main.PENDING_TTL + 5
    with pytest.raises(HTTPException) as e:
        main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))
    assert e.value.status_code == 403


def test_door_comes_from_the_face_attempt_not_the_request(monkeypatch):
    setup(monkeypatch)
    main.register_pending("stu", "server-room")                   # a student's face at a door they may not use
    out = main.totp_verify(main.TotpVerify(person_id="stu", code=now_code()))
    assert out["outcome"] == "DENY" and out["schedule"]["zone"] == "server-room"


def test_totp_does_not_bypass_the_schedule(monkeypatch):
    setup(monkeypatch, now=FRI_22)
    main.register_pending("stu", "main-gate")                     # students are not allowed at 22:00
    assert main.totp_verify(main.TotpVerify(person_id="stu", code=now_code()))["outcome"] == "DENY"


def test_totp_works_offline_for_standard_doors_but_not_high_security(monkeypatch):
    setup(monkeypatch, offline=True)
    main.register_pending("adm", "main-gate")
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))["outcome"] == "ALLOW"
    setup(monkeypatch, offline=True)
    main.register_pending("adm", "server-room")
    out = main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))
    assert out["outcome"] == "DENY" and "closed while offline" in out["reasons"][0]


def test_emailed_code_also_needs_a_face_attempt(monkeypatch):
    setup(monkeypatch)
    with pytest.raises(HTTPException) as e:
        main.otp_request(main.OtpReq(person_id="adm"))
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        main.otp_verify(main.OtpVerify(person_id="adm", code="123456"))
    assert e.value.status_code == 403


# ---------------- a face attempt that needs more proof opens a step-up ----------------
def verify_out(reasons, best=0.8, outcome="REQUEST_VERIFICATION", best_id="adm"):
    return {"outcome": outcome, "reasons": reasons, "live": 0.9, "identity": {"best_id": best_id, "best": best}}


def finalize(out):
    return main.finalize(out, {"challenge": None, "zone": "main-gate", "key": "k"}, [])


def test_matched_face_needing_proof_opens_stepup(monkeypatch):
    setup(monkeypatch)
    out = finalize(verify_out(["identity:low_confidence"]))
    assert out.get("stepup_person") == "adm" and main.pending_for("adm")["zone"] == "main-gate"
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))["outcome"] == "ALLOW"


@pytest.mark.parametrize("reason", ["liveness:antispoof_below_gate", "liveness:veto_moire"])
def test_doubted_liveness_needs_a_liveness_step_before_any_code(monkeypatch, reason):
    """A code proves who someone is, not that they are live: a photo plus a stolen code must not open the door."""
    setup(monkeypatch)
    out = finalize(verify_out([reason]))
    assert out["stepup_person"] == "adm" and out["stepup_needs"] == "liveness"
    for call in (lambda: main.totp_verify(main.TotpVerify(person_id="adm", code=now_code())),
                 lambda: main.otp_request(main.OtpReq(person_id="adm")),
                 lambda: main.otp_verify(main.OtpVerify(person_id="adm", code="123456"))):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403 and "liveness_step_required" in e.value.detail


def challenge_finalize(monkeypatch, out, passed=True):
    monkeypatch.setattr(main.stepup, "check_challenge", lambda frames, chal: {"passed": passed, "detail": []})
    return main.finalize(out, {"challenge": ["turn_left", "blink_twice"], "zone": "main-gate", "key": "k"}, [])


def test_passed_challenge_settles_motion_doubt(monkeypatch):
    setup(monkeypatch)
    out = challenge_finalize(monkeypatch, verify_out(["liveness:no_motion_evidence", "liveness:low_confidence"]))
    assert out["outcome"] == "ALLOW"


@pytest.mark.parametrize("reasons", [
    ["liveness:antispoof_below_gate"],                 # the anti-spoof model is a gate, the challenge does not replace it
    ["liveness:no_motion_evidence", "liveness:veto_device"],
    ["identity:providers_disagree"],                   # Rekognition holds ALLOW back; a head turn proves nothing about who
    ["identity:ambiguous"],
    ["identity:low_confidence"],
])
def test_passed_challenge_does_not_override_gate_or_identity(monkeypatch, reasons):
    setup(monkeypatch)
    out = challenge_finalize(monkeypatch, verify_out(reasons))
    assert out["outcome"] == "REQUEST_VERIFICATION"
    assert main.state["guard"].fails.get("k") is None                 # passing the challenge is not a failed attempt


def test_challenge_then_code_clears_liveness_doubt(monkeypatch):
    setup(monkeypatch)
    out = challenge_finalize(monkeypatch, verify_out(["liveness:antispoof_below_gate"]))
    assert out["outcome"] == "REQUEST_VERIFICATION" and "stepup_needs" not in out
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=now_code()))["outcome"] == "ALLOW"


@pytest.mark.parametrize("out", [
    verify_out(["spoof:antispoof_model"]),                         # looked like a spoof
    verify_out(["x"], best=0.1),                                    # face did not match them
    verify_out(["spoof:low_liveness"], outcome="DENY"),
])
def test_spoof_or_nonmatch_does_not_open_stepup(monkeypatch, out):
    setup(monkeypatch)
    finalize(out)
    assert main.pending_for("adm") is None


# ---------------- admin endpoints ----------------
def test_totp_setup_returns_secret_once_and_stores_it(monkeypatch):
    people = setup(monkeypatch)
    r = main.totp_setup("nok")
    assert r["uri"].startswith("otpauth://totp/") and people["nok"]["totp"] == r["secret"]


def test_totp_setup_blocked_offline_and_for_unknown(monkeypatch):
    setup(monkeypatch, offline=True)
    with pytest.raises(HTTPException) as e:
        main.totp_setup("nok")
    assert e.value.status_code == 503
    setup(monkeypatch)
    with pytest.raises(HTTPException) as e:
        main.totp_setup("ghost")
    assert e.value.status_code == 404


def test_admin_people_never_exposes_secrets(monkeypatch):
    setup(monkeypatch)
    rows = main.admin_people()
    assert {r["person_id"] for r in rows} == {"adm", "stu", "nok"}
    assert all("totp" not in r and "secret" not in r for r in rows)
    assert next(r for r in rows if r["person_id"] == "adm")["has_totp"] is True


def test_used_code_stays_used_after_restart(monkeypatch, tmp_path):
    setup(monkeypatch)
    main.state["totp_last_path"] = tmp_path / "totp_last.json"
    main.register_pending("adm", "main-gate")
    code = now_code()
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=code))["outcome"] == "ALLOW"
    setup(monkeypatch)                                             # "restart": in-memory state is gone
    main.state["totp_last"] = main.load_totp_last(tmp_path / "totp_last.json")
    main.register_pending("adm", "main-gate")
    assert main.totp_verify(main.TotpVerify(person_id="adm", code=code))["outcome"] == "DENY"
