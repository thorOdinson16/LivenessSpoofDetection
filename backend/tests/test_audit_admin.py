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
def test_admin_open_when_no_code_configured(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "")
    assert main.admin_ok(None) is True


def test_admin_code_enforced_and_locks_out(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "s3cret-code")
    monkeypatch.setattr(main, "admin_guard", main.stepup.AttemptGuard(3, 60))
    assert main.admin_ok("s3cret-code") is True
    assert main.admin_ok("wrong") is False and main.admin_ok(None) is False and main.admin_ok("nope") is False
    with pytest.raises(HTTPException) as e:                     # 3 failures => locked, even for the right code
        main.admin_ok("s3cret-code")
    assert e.value.status_code == 429


def test_require_admin_dependency(monkeypatch):
    monkeypatch.setattr(main, "ADMIN_CODE", "abc123")
    monkeypatch.setattr(main, "admin_guard", main.stepup.AttemptGuard(5, 60))
    with pytest.raises(HTTPException) as e:
        main.require_admin(None)
    assert e.value.status_code == 401
    main.require_admin("abc123")                                # no exception


def test_person_id_validation():
    assert main.ID_RE.match("emp-001") and main.ID_RE.match("A.b_c")
    assert not main.ID_RE.match("") and not main.ID_RE.match("a b") and not main.ID_RE.match("x" * 41)
    assert not main.ID_RE.match("../etc")
