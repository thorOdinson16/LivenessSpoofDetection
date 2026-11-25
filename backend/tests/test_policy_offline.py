"""Context-aware access + offline fail-safe: unit tests (no models or AWS needed)."""
import datetime as dt
import json
import time
from types import SimpleNamespace

import pytest

from app import main
from app.audit import AuditLog
from app.config import load_thresholds
from app.connectivity import Connectivity

IST = dt.timezone(dt.timedelta(minutes=330))
FRI_10 = dt.datetime(2026, 11, 13, 10, 0, tzinfo=IST)          # Friday 10:00
FRI_2010 = dt.datetime(2026, 11, 13, 20, 10, tzinfo=IST)       # 10 min after student hours
FRI_22 = dt.datetime(2026, 11, 13, 22, 0, tzinfo=IST)
SAT_11 = dt.datetime(2026, 11, 14, 11, 0, tzinfo=IST)

PEOPLE = {
    "stu": {"name": "S", "role": "student"},
    "vis": {"name": "V", "role": "visitor"},
    "adm": {"name": "A", "role": "admin"},
    "old": {"name": "O"},                                       # no role => default (student)
}


def setup(monkeypatch, now, offline=False, cache_age_h=0.0):
    cfg = load_thresholds()
    cfg["policy"]["allow_demo_clock"] = True
    main.state.clear()
    main.state.update(
        pipe=SimpleNamespace(cfg=cfg, gallery=SimpleNamespace(people=PEOPLE, last_sync=time.time() - cache_age_h * 3600)),
        net=SimpleNamespace(offline=offline), clock_offset=None)
    monkeypatch.setattr(main, "kiosk_now", lambda: now)


def allow(pid="stu"):
    return {"outcome": "ALLOW", "reasons": ["live_and_identity_match"], "identity": {"best_id": pid}}


def gate(out, pid, zone="main-gate", extra=False):
    return main.policy_gate(out, pid, zone, extra)


def test_permit_inside_hours(monkeypatch):
    setup(monkeypatch, FRI_10)
    assert gate(allow(), "stu")["outcome"] == "ALLOW"


def test_grace_needs_stepup_then_allows(monkeypatch):
    setup(monkeypatch, FRI_2010)
    out = gate(allow(), "stu")
    assert out["outcome"] == "REQUEST_VERIFICATION" and out["action"] == "stepup"
    assert gate(allow(), "stu", extra=True)["outcome"] == "ALLOW"


@pytest.mark.parametrize("now", [FRI_22, SAT_11])
def test_outside_hours_denied_even_with_extra_proof(monkeypatch, now):
    setup(monkeypatch, now)
    assert gate(allow(), "stu")["outcome"] == "DENY"
    assert gate(allow(), "stu", extra=True)["outcome"] == "DENY"


def test_zone_not_allowed_denied(monkeypatch):
    setup(monkeypatch, FRI_10)
    assert gate(allow(), "stu", zone="server-room", extra=True)["outcome"] == "DENY"
    assert gate(allow("adm"), "adm", zone="server-room", extra=True)["outcome"] == "ALLOW"   # high-security door


def test_visitor_always_needs_stepup(monkeypatch):
    setup(monkeypatch, FRI_10)
    assert gate(allow("vis"), "vis")["outcome"] == "REQUEST_VERIFICATION"
    assert gate(allow("vis"), "vis", extra=True)["outcome"] == "ALLOW"


def test_unknown_person_never_allowed_alone(monkeypatch):
    setup(monkeypatch, FRI_10)
    assert gate(allow("ghost"), "ghost")["outcome"] == "REQUEST_VERIFICATION"


def test_missing_role_uses_default(monkeypatch):
    setup(monkeypatch, FRI_10)
    assert gate(allow("old"), "old")["outcome"] == "ALLOW"


@pytest.mark.parametrize("outcome", ["DENY", "REQUEST_VERIFICATION"])
def test_non_allow_outcomes_pass_through(monkeypatch, outcome):
    setup(monkeypatch, FRI_10)
    out = {"outcome": outcome, "reasons": ["x"]}
    assert gate(dict(out), "stu")["outcome"] == outcome


# ---------------- offline fail-safe ----------------
def test_offline_requires_challenge(monkeypatch):
    setup(monkeypatch, FRI_10, offline=True)
    out = gate(allow(), "stu")
    assert out["outcome"] == "REQUEST_VERIFICATION" and out["reasons"] == ["offline:challenge_required"]
    assert out["mode"] == "offline"
    assert gate(allow(), "stu", extra=True)["outcome"] == "ALLOW"


def test_offline_still_enforces_schedule(monkeypatch):
    setup(monkeypatch, FRI_22, offline=True)
    assert gate(allow(), "stu", extra=True)["outcome"] == "DENY"


def test_offline_stale_cache_denied(monkeypatch):
    setup(monkeypatch, FRI_10, offline=True, cache_age_h=30)
    assert gate(allow(), "stu", extra=True)["outcome"] == "DENY"


def test_offline_strict_thresholds():
    from app.pipeline import Pipeline
    cfg = load_thresholds()
    fake = SimpleNamespace(cfg=cfg, is_offline=lambda: True)
    strict = Pipeline.effective_cfg(fake)
    assert strict["identity"]["id_hi"] > cfg["identity"]["id_hi"]
    assert strict["liveness"]["live_hi"] > cfg["liveness"]["live_hi"]
    assert cfg["identity"]["id_hi"] == load_thresholds()["identity"]["id_hi"]       # original untouched


# ---------------- audit outbox + sync ----------------
class FakeStore:
    def __init__(self):
        self.up, self.rows = True, {}
        self.available = True

    def put_audit(self, rec):
        if not self.up:
            return False
        self.rows[rec["id"]] = rec
        return True


def make_audit(tmp_path, store, offline_flag):
    return AuditLog(store=store, is_offline=lambda: offline_flag["v"], directory=tmp_path)


def test_offline_decisions_queue_then_sync_once(tmp_path):
    store, flag = FakeStore(), {"v": True}
    a = make_audit(tmp_path, store, flag)
    for i in range(3):
        a.write("decision", f"p{i}", {"outcome": "ALLOW", "reasons": ["x"]})
    assert a.pending == 3 and not store.rows                      # nothing reached central while offline
    assert a.flush() == 0                                         # flush is a no-op while offline

    flag["v"] = False                                             # connectivity returns
    assert a.flush() == 3 and a.pending == 0 and len(store.rows) == 3
    assert all(r["offline"] for r in store.rows.values())         # marked as made offline
    assert a.flush() == 0 and len(store.rows) == 3                # idempotent, no duplicates


def test_outbox_survives_restart(tmp_path):
    store, flag = FakeStore(), {"v": True}
    a = make_audit(tmp_path, store, flag)
    a.write("decision", "p", {"outcome": "DENY", "reasons": ["x"]})
    b = make_audit(tmp_path, store, {"v": False})                 # new process, same files
    assert b.pending == 1
    assert b.flush() == 1 and len(store.rows) == 1


def test_failed_push_stays_queued(tmp_path):
    store, flag = FakeStore(), {"v": False}
    store.up = False
    a = make_audit(tmp_path, store, flag)
    a._push_or_queue({"id": "r1", "ts": 1.0, "kind": "decision", "subject": "p"})
    assert a.pending == 1
    store.up = True
    assert a.flush() == 1


def test_audit_records_contain_no_biometrics(tmp_path):
    a = make_audit(tmp_path, None, {"v": False})
    a.write("decision", "p", {"outcome": "ALLOW", "reasons": ["x"], "live": 0.9, "embedding": [0.1] * 512,
                              "image": b"raw", "templates": [[0.1]]})
    rec = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert not {"embedding", "image", "templates"} & set(rec)


# ---------------- connectivity monitor ----------------
def test_connectivity_trips_and_recovers():
    state = {"ok": True}
    calls = []
    net = Connectivity(lambda: state["ok"], interval_s=999, failures_to_trip=2, on_reconnect=lambda: calls.append(1))
    net.check_now()
    assert net.mode == "online"
    state["ok"] = False
    net.check_now()
    assert net.mode == "online"                                   # one failure is tolerated
    net.check_now()
    assert net.mode == "offline"
    state["ok"] = True
    net.check_now()
    time.sleep(0.2)
    assert net.mode == "online" and calls == [1]                  # reconnect triggers the sync


def test_simulated_offline_forces_offline_and_resyncs():
    calls = []
    net = Connectivity(lambda: True, interval_s=999, on_reconnect=lambda: calls.append(1))
    net.check_now()
    net.set_simulated(True)
    assert net.mode == "offline"
    net.check_now()
    assert net.mode == "offline"                                  # real connectivity must not override the switch
    net.set_simulated(False)
    time.sleep(0.2)
    assert net.mode == "online" and calls == [1]


def test_probe_exception_counts_as_failure():
    def boom():
        raise RuntimeError("network down")
    net = Connectivity(boom, interval_s=999, failures_to_trip=1)
    net.check_now()
    assert net.mode == "offline"


# ---------------- gallery sync must never treat a failed fetch as "everyone was deleted" ----------------
def test_failed_central_fetch_keeps_cache(tmp_path):
    import numpy as np
    from app.identity import Gallery

    class Store:
        available = True
        fail = False
        def load_people(self):
            return None if self.fail else {}
        def save_person(self, *a, **k):
            return True

    st = Store()
    g = Gallery(path=tmp_path / "g.json", store=st)
    emb = [np.random.default_rng(i).normal(size=512).astype("float32") for i in range(4)]
    g.enroll("p1", "P", emb)
    st.fail = True
    assert g.sync_from_store() is False and "p1" in g.people          # failed read: cache intact
    st.fail = False
    assert g.sync_from_store() is True and "p1" not in g.people       # genuine empty central: revoked


# ---------------- a change central did not confirm must never be undone by the next sync ----------------
class FlakyStore:
    """In-memory central gallery whose writes can be made to fail."""
    available = True

    def __init__(self):
        self.items, self.down = {}, False

    def load_people(self):
        return {k: dict(v) for k, v in self.items.items()}

    def save_person(self, pid, name, templates, email=None, role=None, policy=None, totp=None):
        if self.down:
            return False
        self.items[pid] = {"name": name, "email": email, "role": role, "policy": policy, "totp": totp,
                           "templates": [t.tolist() for t in templates]}
        return True

    def delete_person(self, pid):
        if self.down:
            return False
        self.items.pop(pid, None)
        return True


def _embs():
    import numpy as np
    return [np.random.default_rng(i).normal(size=512).astype("float32") for i in range(4)]


def test_failed_central_delete_is_not_resurrected(tmp_path):
    from app.identity import Gallery
    st = FlakyStore()
    g = Gallery(path=tmp_path / "g.json", store=st)
    assert g.enroll("p1", "P", _embs()) is True and "p1" in st.items
    st.down = True
    assert g.delete("p1") is False                         # central did not confirm
    assert g.sync_from_store() is True and "p1" not in g.people     # central still has p1: must NOT come back
    g2 = Gallery(path=tmp_path / "g.json", store=st)       # survives a restart
    assert "p1" not in g2.people and g2.pending == {"p1": "delete"}
    st.down = False
    assert g2.sync_from_store() and "p1" not in st.items and not g2.pending


def test_failed_central_revocation_is_not_reverted(tmp_path):
    from app.identity import Gallery
    st = FlakyStore()
    g = Gallery(path=tmp_path / "g.json", store=st)
    g.enroll("p1", "P", _embs())
    st.down = True
    g.set_policy("p1", "student", {"valid_to": "2026-01-01"})
    g.sync_from_store()
    assert g.people["p1"]["policy"] == {"valid_to": "2026-01-01"}
    st.down = False
    g.sync_from_store()
    assert st.items["p1"]["policy"] == {"valid_to": "2026-01-01"}


def test_failed_enrolment_is_not_dropped(tmp_path):
    from app.identity import Gallery
    st = FlakyStore()
    g = Gallery(path=tmp_path / "g.json", store=st)
    g.enroll("seed", "S", _embs())
    st.down = True
    assert g.enroll("p2", "Q", _embs()) is False
    g.sync_from_store()
    assert "p2" in g.people
    st.down = False
    g.sync_from_store()
    assert "p2" in st.items and "p2" in g.people


def test_unreachable_at_boot_starts_offline():
    net = Connectivity(lambda: False, interval_s=999, failures_to_trip=2)
    net.start()
    try:
        assert net.mode == "offline"                        # never "online" just because the first probe failed
    finally:
        net.stop()


# ---------------- access validity dates are dates, not text ----------------
@pytest.mark.parametrize("valid_to,expired", [("2026-11-12", True), ("2026-11-13", False), ("2026-12-01", False)])
def test_valid_to_compared_as_date(monkeypatch, valid_to, expired):
    setup(monkeypatch, FRI_10)
    PEOPLE["tmp"] = {"name": "T", "role": "student", "policy": {"valid_to": valid_to}}
    try:
        assert (gate(allow("tmp"), "tmp")["outcome"] == "DENY") is expired
    finally:
        PEOPLE.pop("tmp")


@pytest.mark.parametrize("bad", ["2026-11-1", "never", "13/11/2026"])
def test_unreadable_validity_date_denies(monkeypatch, bad):
    setup(monkeypatch, FRI_10)
    PEOPLE["tmp"] = {"name": "T", "role": "student", "policy": {"valid_to": bad}}
    try:
        out = gate(allow("tmp"), "tmp", extra=True)
        assert out["outcome"] == "DENY" and "unreadable" in out["reasons"][0]
    finally:
        PEOPLE.pop("tmp")


def test_policy_endpoint_rejects_bad_dates():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        main.PolicyReq(valid_to="2026-12-1")
    assert main.PolicyReq(valid_to="2026-12-01").valid_to.isoformat() == "2026-12-01"
