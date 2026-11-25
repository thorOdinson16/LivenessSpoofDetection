"""High-security doors, hash-chained audit log, admin access code (no models or AWS needed)."""
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import main
from app.audit import AuditLog
from app.config import load_thresholds
import datetime as dt

IST = dt.timezone(dt.timedelta(minutes=330))
FRI_10 = dt.datetime(2026, 11, 13, 10, 0, tzinfo=IST)
PEOPLE = {"adm": {"name": "A", "role": "admin"}, "stu": {"name": "S", "role": "student"}}


def setup(monkeypatch, offline=False):
    cfg = load_thresholds()
    main.state.clear()
    main.state.update(
        pipe=SimpleNamespace(cfg=cfg, gallery=SimpleNamespace(people=PEOPLE, last_sync=time.time())),
        net=SimpleNamespace(offline=offline), clock_offset=None)
    monkeypatch.setattr(main, "kiosk_now", lambda: FRI_10)


def allow(pid):
    return {"outcome": "ALLOW", "reasons": ["live_and_identity_match"], "identity": {"best_id": pid}}


# ---------------- high-security doors ----------------
def test_high_security_door_always_needs_stepup(monkeypatch):
    setup(monkeypatch)
    out = main.policy_gate(allow("adm"), "adm", "server-room", False)
    assert out["outcome"] == "REQUEST_VERIFICATION" and out["action"] == "stepup"
    assert main.policy_gate(allow("adm"), "adm", "server-room", True)["outcome"] == "ALLOW"


def test_high_security_closed_when_offline_even_with_challenge(monkeypatch):
    setup(monkeypatch, offline=True)
    out = main.policy_gate(allow("adm"), "adm", "server-room", True)
    assert out["outcome"] == "DENY" and "closed while offline" in out["reasons"][0]


def test_lab_is_high_security_for_students(monkeypatch):
    setup(monkeypatch)
    assert main.policy_gate(allow("stu"), "stu", "lab", False)["outcome"] == "REQUEST_VERIFICATION"
    assert main.policy_gate(allow("stu"), "stu", "main-gate", False)["outcome"] == "ALLOW"   # standard door unchanged


# ---------------- hash-chained audit ----------------
def make(tmp_path):
    return AuditLog(store=None, directory=tmp_path)


def write_n(a, n):
    for i in range(n):
        a.write("decision", f"p{i}", {"outcome": "ALLOW", "reasons": ["x"], "live": 0.9 - i / 100})


def test_chain_is_intact(tmp_path):
    a = make(tmp_path)
    write_n(a, 5)
    v = a.verify_chain()
    assert v["records"] == 5 and v["intact"] and v["tampered"] == 0 and v["gaps"] == 0


def test_edited_record_is_detected(tmp_path):
    a = make(tmp_path)
    write_n(a, 4)
    lines = a.path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[1])
    rec["outcome"] = "DENY"                                   # someone rewrites history
    lines[1] = json.dumps(rec)
    a.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    v = a.verify_chain()
    assert not v["intact"] and v["tampered"] >= 1


def test_removed_record_is_detected(tmp_path):
    a = make(tmp_path)
    write_n(a, 4)
    lines = a.path.read_text(encoding="utf-8").splitlines()
    del lines[2]
    a.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    v = a.verify_chain()
    assert not v["intact"] and v["gaps"] == 1


def test_chain_continues_after_restart(tmp_path):
    a = make(tmp_path)
    write_n(a, 3)
    b = make(tmp_path)                                         # new process, same journal
    write_n(b, 2)
    v = b.verify_chain()
    assert v["records"] == 5 and v["intact"]


def test_legacy_unchained_records_are_skipped(tmp_path):
    (tmp_path / "audit.jsonl").write_text(json.dumps({"id": "old", "outcome": "ALLOW"}) + "\n", encoding="utf-8")
    a = make(tmp_path)
    write_n(a, 2)
    v = a.verify_chain()
    assert v["legacy_unchained"] == 1 and v["records"] == 2 and v["intact"]


def test_cutting_off_the_newest_records_is_detected(tmp_path):
    a = make(tmp_path)
    write_n(a, 4)
    lines = a.path.read_text(encoding="utf-8").splitlines()
    a.path.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")      # no gap: only the head anchor shows it
    v = a.verify_chain()
    assert v["truncated"] and not v["intact"] and v["gaps"] == 0 and v["tampered"] == 0


def test_intact_log_is_not_truncated(tmp_path):
    a = make(tmp_path)
    write_n(a, 3)
    assert make(tmp_path).verify_chain()["intact"]                         # also after a restart


# ---------------- admin access code ----------------
LOCAL, REMOTE, OTHER = "127.0.0.1", "203.0.113.7", "198.51.100.9"


def test_no_code_configured_means_this_machine_only(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "")
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    assert main.admin_ok(None, LOCAL) is True and main.admin_ok(None, "::1") is True
    assert main.admin_ok(None, REMOTE) is False                  # never open to the network
    monkeypatch.setattr(main, "TRUST_PROXY", True)               # behind a proxy "loopback" means nothing
    assert main.admin_ok(None, LOCAL) is False


def test_admin_code_enforced_and_locks_out(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "s3cret-code")
    monkeypatch.setattr(main, "admin_guard", main.stepup.AttemptGuard(3, 60))
    assert main.admin_ok("s3cret-code", REMOTE) is True
    assert all(main.admin_ok(c, REMOTE) is False for c in ("wrong", None, "nope"))
    with pytest.raises(HTTPException) as e:                     # 3 failures => locked, even for the right code
        main.admin_ok("s3cret-code", REMOTE)
    assert e.value.status_code == 429
    assert main.admin_ok("s3cret-code", OTHER) is True          # ...but only that caller: no global lockout


def req(ip, xff=None):
    return SimpleNamespace(client=SimpleNamespace(host=ip), headers={"x-forwarded-for": xff} if xff else {})


def test_require_admin_dependency(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "abc123")
    monkeypatch.setattr(main, "admin_guard", main.stepup.AttemptGuard(5, 60))
    with pytest.raises(HTTPException) as e:
        main.require_admin(req(REMOTE), None)
    assert e.value.status_code == 401
    main.require_admin(req(REMOTE), "abc123")                   # no exception


def test_client_ip_only_trusts_the_proxy_appended_entry(monkeypatch):
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    assert main.client_ip(req("10.0.0.1", "1.2.3.4")) == "10.0.0.1"          # header ignored without a proxy
    monkeypatch.setattr(main, "TRUST_PROXY", True)
    assert main.client_ip(req("10.0.0.1", "6.6.6.6, 1.2.3.4")) == "1.2.3.4"  # client-written entries ignored


def test_face_attempt_lockout_cannot_be_dodged_by_renaming_the_client(monkeypatch):
    setup(monkeypatch)
    main.state.update(guard=main.stepup.AttemptGuard(3, 60), sessions={})
    sess = {"keys": main.lockout_keys(None, REMOTE)}
    for _ in range(3):
        main.fail_attempt(sess)
    with pytest.raises(HTTPException) as e:
        main.new_session(main.SessionReq(client_id="a-new-name"), req(REMOTE))
    assert e.value.status_code == 429
    main.new_session(main.SessionReq(), req(OTHER))             # another device is unaffected


def test_failed_challenge_counts_against_identified_person(monkeypatch):
    setup(monkeypatch)
    main.state.update(guard=main.stepup.AttemptGuard(3, 60), sessions={})
    for ip in (REMOTE, OTHER, "192.0.2.1"):                      # 1:N attempts for the same face from three devices
        main.fail_attempt({"keys": main.lockout_keys(None, ip)}, person_id="stu")
    with pytest.raises(HTTPException):
        main.new_session(main.SessionReq(claimed_id="stu"), req("192.0.2.99"))


def test_person_id_validation():
    assert main.ID_RE.match("emp-001") and main.ID_RE.match("A.b_c")
    assert not main.ID_RE.match("") and not main.ID_RE.match("a b") and not main.ID_RE.match("x" * 41)
    assert not main.ID_RE.match("../etc")


def test_people_list_is_admin_only():
    deps = {r.path: r.dependencies for r in main.app.routes if getattr(r, "path", None) == "/api/people"}
    assert any(d.dependency is main.require_admin for d in deps["/api/people"])
