"""Enrolment socket checks the admin code before accepting frames; malformed/oversized frames are dropped."""
import struct
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import load_thresholds


@pytest.fixture
def client(monkeypatch):
    calls = []
    pipe = SimpleNamespace(cfg=load_thresholds(), gallery=SimpleNamespace(people={}), pool=None,
                           decode=lambda *a: calls.append("decode"))
    main.state.clear()
    main.state.update(pipe=pipe, net=SimpleNamespace(offline=False))
    monkeypatch.setattr(main, "ADMIN_CODE", "right-code")
    monkeypatch.setattr(main, "admin_guard", main.stepup.AttemptGuard(5, 60))
    c = TestClient(main.app)            # no lifespan: no models are loaded
    c.calls = calls
    return c


@pytest.mark.parametrize("first", [None, {"t": "auth", "code": "wrong"}, {"t": "end", "person_id": "x", "name": "X"}])
def test_enrol_refused_before_any_frame_without_the_code(client, first):
    with client.websocket_connect("/ws/enroll") as ws:
        if first is None:
            ws.send_bytes(struct.pack("<d", 1.0) + b"\xff" * 200)          # frames first: refused straight away
        else:
            ws.send_json(first)
        reply = ws.receive_json()
    assert reply["ok"] is False and "admin code" in reply["reason"]
    assert client.calls == []                                           # nothing was decoded


def test_enrol_malformed_json_is_refused(client):
    with client.websocket_connect("/ws/enroll") as ws:
        ws.send_text("{not json")
        assert ws.receive_json()["ok"] is False


@pytest.mark.parametrize("b,ok", [
    (b"", False),
    (b"\x00" * 7, False),                                              # shorter than the timestamp
    (struct.pack("<d", 1.0) + b"\x00" * 50, False),                    # too small to be a frame
    (struct.pack("<d", float("nan")) + b"\x00" * 200, False),
    (struct.pack("<d", 1.0) + b"\x00" * (main.MAX_FRAME_BYTES + 1), False),
    (struct.pack("<d", 1.5) + b"\x00" * 200, True),
], ids=["empty", "short", "tiny", "nan_ts", "oversized", "valid"])
def test_parse_frame(b, ok):
    r = main.parse_frame(b)
    assert (r is not None) is ok
    if ok:
        assert r[0] == 1.5 and len(r[1]) == 200
