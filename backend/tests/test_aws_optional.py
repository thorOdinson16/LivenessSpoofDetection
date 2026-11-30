"""AWS is an opt-in add-on: the kiosk must load and behave sensibly without it (no models or AWS needed)."""
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app import main, pipeline, stepup, vault
from app.audit import AuditLog
from app.config import aws_enabled, load_thresholds
from app.identity import Gallery

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("LIVENESS_AWS", "LIVENESS_SSM_PREFIX"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(vault, "_f", Fernet(Fernet.generate_key()))


# ---------------- the switch ----------------
def test_credentials_alone_do_not_switch_aws_on(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    assert aws_enabled() is False


@pytest.mark.parametrize("flag,ssm,expected", [
    ("1", None, True), ("on", None, True), ("0", None, False), ("off", "/p/", False), ("", "/p/", True)])
def test_flag_and_cloud_deployment(monkeypatch, flag, ssm, expected):
    monkeypatch.setenv("LIVENESS_AWS", flag)
    if ssm:
        monkeypatch.setenv("LIVENESS_SSM_PREFIX", ssm)
    assert aws_enabled() is expected


def test_a_typo_is_an_error_not_silently_off(monkeypatch):
    monkeypatch.setenv("LIVENESS_AWS", "ture")
    with pytest.raises(ValueError):
        aws_enabled()


# ---------------- nothing AWS is needed ----------------
def test_app_imports_without_boto3():
    code = ("import sys; sys.modules['boto3'] = sys.modules['botocore'] = None\n"      # any import of them now fails
            "import app.main, app.pipeline\n"
            "assert not [m for m in sys.modules if m.startswith('app.providers.aws')]")
    r = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def stub_models(monkeypatch):
    for name in ("FaceEngine", "AntiSpoof", "DeviceFinder", "Moire", "Motion", "Planarity"):
        monkeypatch.setattr(pipeline, name, lambda: None)
    monkeypatch.setattr(pipeline, "Gallery", lambda store=None: SimpleNamespace(store=store, people={}))


def test_pipeline_without_aws_has_no_providers(monkeypatch):
    stub_models(monkeypatch)
    monkeypatch.setattr(pipeline, "aws_providers", lambda: pytest.fail("AWS code must not be loaded"))
    p = pipeline.Pipeline()
    assert p.use_aws is False and p.store is None and p.aws is None and p.gallery.store is None


def test_pipeline_with_aws_but_no_boto3_fails_loudly(monkeypatch):
    stub_models(monkeypatch)
    monkeypatch.setenv("LIVENESS_AWS", "1")
    for name in ("app.providers.aws_identity", "app.providers.aws_store"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(RuntimeError, match="requirements-aws"):
        pipeline.Pipeline()


# ---------------- behaviour without AWS ----------------
def embs():
    return [np.random.default_rng(i).normal(size=512).astype("float32") for i in range(4)]


class Central:
    """A central gallery that is switched on later."""
    available = True

    def __init__(self, items):
        self.items = items

    def load_people(self):
        return {k: dict(v) for k, v in self.items.items()}

    def save_person(self, pid, name, templates, email=None, role=None, policy=None, totp=None):
        self.items[pid] = {"name": name, "role": role, "templates": [t.tolist() for t in templates]}
        return True

    def delete_person(self, pid):
        self.items.pop(pid, None)
        return True


def test_delete_made_without_aws_sticks_when_it_is_switched_on_again(tmp_path):
    central = Central({})
    Gallery(path=tmp_path / "g.json", store=central).enroll("gone", "G", embs())
    alone = Gallery(path=tmp_path / "g.json")
    assert alone.delete("gone") is True                       # standalone: complete as far as the user is concerned
    assert alone.enroll("new", "N", embs()) is True
    again = Gallery(path=tmp_path / "g.json", store=central)
    assert set(again.people) == {"new"} and set(central.items) == {"new"} and not again.pending


@pytest.mark.parametrize("standalone,expected", [(True, "REQUEST_VERIFICATION"), (False, "DENY")])
def test_simulated_offline_only_distrusts_a_cache_of_a_central_copy(monkeypatch, standalone, expected):
    main.state.clear()
    gallery = SimpleNamespace(people={"s": {"name": "S", "role": "admin"}}, standalone=standalone,
                              last_sync=time.time() - 400 * 3600)
    main.state.update(pipe=SimpleNamespace(cfg=load_thresholds(), gallery=gallery),
                      net=SimpleNamespace(offline=True), clock_offset=None)
    out = main.policy_gate({"outcome": "ALLOW", "reasons": []}, "s", "main-gate", False)
    assert out["outcome"] == expected                         # offline still asks for a challenge


def test_no_aws_features_are_offered_and_email_codes_are_refused(monkeypatch):
    main.state.clear()
    pipe = SimpleNamespace(cfg=load_thresholds(), store=None, aws=None,
                           gallery=SimpleNamespace(people={"p": {"name": "P", "email": "p@example.com"}}))
    main.state.update(pipe=pipe, mailer=None, net=SimpleNamespace(offline=False), otp=stepup.OtpProvider())
    assert main.features() == {"central": False, "email_codes": False, "aws_liveness": False}
    with pytest.raises(HTTPException) as e:
        main.aws_config()
    assert e.value.status_code == 404
    main.register_pending("p", "main-gate")
    with pytest.raises(HTTPException) as e:
        main.otp_request(main.OtpReq(person_id="p"))
    assert e.value.status_code == 503 and not main.state["otp"].codes


def test_leftover_outbox_is_not_reported_as_waiting_but_is_kept(tmp_path):
    class Down:
        def put_audit(self, rec):
            return False

    AuditLog(store=Down(), is_offline=lambda: True, directory=tmp_path).write("decision", "p", {"outcome": "DENY"})
    assert AuditLog(store=None, directory=tmp_path).pending == 0
    assert AuditLog(store=Down(), directory=tmp_path).pending == 1
