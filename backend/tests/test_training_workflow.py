"""Synthetic software tests only; these are NOT biometric accuracy results."""
import copy
import importlib.util
import json
import sys
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "backend"))

from app import fusion
from app.config import load_thresholds
from app.learned_fusion import FEATURE_NAMES, SCHEMA, feature_vector, load_model, predict, validate_model
from app.types import Signal
from common import signals_from, validate_rows
from evaluate import evaluate, metrics
from record import save_clip, validate_clip
from train import fit


def test_detected_device_numpy_details_serialize_without_losing_boolean_type():
    from extract import json_scalar
    encoded = json.dumps({"conf": np.float32(0.85), "conclusive": np.bool_(True), "n": np.int64(2)},
                         default=json_scalar, allow_nan=False)
    restored = json.loads(encoded)
    assert restored["conf"] == pytest.approx(0.85)
    assert restored["conclusive"] is True
    assert restored["n"] == 2


def signals(live=True):
    score = 0.92 if live else 0.15
    return {n: Signal(n, score, detail={"real_min": score, "conf": 0 if live else 0.8,
                                      "residual": 0.01 if live else 0.002, "conclusive": True,
                                      "peakiness": 0.1 if live else 3, "blinks": 1 if live else 0,
                                      "ear_range": 0.1 if live else 0.01,
                                      "move": 0.01 if live else 0, "rot": 0.02 if live else 0})
            for n in ("antispoof", "device", "planar", "moire", "motion")}


def rows():
    out = []
    for split, person in (("train", "p1"), ("validation", "p2"), ("test", "p3")):
        for scenario in ("live", "phone_photo", "phone_video"):
            for i in range(6):
                s = signals(scenario == "live")
                cid = f"{split}-{scenario}-{i}"
                out.append(dict(clip_id=cid, participant=person, session=person + "-session",
                                scenario=scenario, split=split, consent=True, label=int(scenario == "live"),
                                content_sha256=cid, extractor_fingerprint="synthetic-test-only",
                                quality_ok=True, frozen=False, features=feature_vector(s).tolist(),
                                signals={n: {"score": v.score, "hard": v.hard_spoof, "detail": v.detail} for n, v in s.items()}))
    return out


def cfg():
    return load_thresholds(ROOT / "backend/config/thresholds.yaml")


def test_json_export_round_trip_and_report(tmp_path):
    data = rows()
    model = fit(data, cfg(), "synthetic")
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model))
    restored = load_model(path)
    assert predict(restored, signals()) == pytest.approx(predict(model, signals()))
    report = evaluate(data, restored, cfg())
    assert report["test_clips"] == 18
    assert report["participants"] == ["p3"]
    assert set(report["untested_scenarios"]) == {"printed_photo", "mask"}
    assert report["automatically_activated"] is False
    assert report["comparisons"]["trained"]["attack_accept_rate"] == 0


def test_test_values_do_not_change_fit_or_threshold():
    original = rows()
    changed = copy.deepcopy(original)
    for r in changed:
        if r["split"] == "test":
            s = signals(not r["label"])
            r["signals"] = {n: {"score": v.score, "hard": v.hard_spoof, "detail": v.detail} for n, v in s.items()}
            r["features"] = feature_vector(s).tolist()
    a, b = fit(original, cfg(), "a"), fit(changed, cfg(), "b")
    for k in ("coef", "intercept", "mean", "scale", "live_hi"):
        assert a[k] == b[k]


@pytest.mark.parametrize("key", ["participant", "session", "content_sha256"])
def test_split_leakage_rejected(key):
    data = rows()
    data[-1][key] = data[0][key]
    with pytest.raises(ValueError, match="leaks"):
        validate_rows(data)


def test_unconsented_and_corrupt_features_rejected():
    data = rows()
    data[0]["consent"] = False
    with pytest.raises(ValueError, match="consent"):
        validate_rows(data)
    data = rows()
    data[0]["features"][0] = 999
    with pytest.raises(ValueError, match="does not match"):
        validate_rows(data)


@pytest.mark.parametrize("fault", ["missing", "hard_spoof", "quality", "invalid_prediction"])
def test_trained_score_cannot_bypass_existing_guards(fault):
    c = cfg()
    model = fit(rows(), c, "synthetic")
    model["coef"] = [0.0] * len(FEATURE_NAMES)
    model["intercept"] = 100.0  # force high score; guards must still block ALLOW
    c["_learned_model"] = model
    c["liveness"]["live_hi"] = 0.7
    s = signals()
    if fault == "missing":
        s["device"].score = None
    elif fault == "hard_spoof":
        s["device"].hard_spoof = 1.0
    elif fault == "invalid_prediction":
        s["motion"].detail["move"] = float("nan")
    identity = dict(best=1, second=0, mode="1:1", consistency=1)
    out = fusion.decide(s, identity, fault != "quality", ["blurry"], c)
    assert out["outcome"] != "ALLOW"


def test_broken_requested_artifact_caps_allow(monkeypatch, tmp_path):
    monkeypatch.setenv("HID_FUSION_MODEL", str(tmp_path / "missing.json"))
    c = load_thresholds()
    assert c["_learned_error"] is True
    identity = dict(best=1, second=0, mode="1:1", consistency=1)
    assert fusion.decide(signals(), identity, True, [], c)["outcome"] != "ALLOW"


def test_invalid_artifact_shapes_and_values():
    model = fit(rows(), cfg(), "synthetic")
    for key, value in (("scale", [0.] * len(FEATURE_NAMES)), ("coef", [float("nan")] * len(FEATURE_NAMES)),
                       ("features", ["wrong"]), ("classes", [1, 0]), ("live_hi", 0.1)):
        bad = copy.deepcopy(model)
        bad[key] = value
        with pytest.raises(ValueError):
            validate_model(bad)


def test_runtime_activation_requires_matching_extractor(monkeypatch, tmp_path):
    import app.learned_fusion as learned
    model = fit(rows(), cfg(), "synthetic")
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model))
    monkeypatch.setenv("HID_FUSION_MODEL", str(path))
    monkeypatch.setattr(learned, "extractor_fingerprint", lambda: "synthetic-test-only")
    c = load_thresholds()
    assert c["_learned_model"]["schema"] == SCHEMA
    assert not c.get("_learned_error")
    assert c["liveness"]["live_hi"] == model["live_hi"]
    monkeypatch.setattr(learned, "extractor_fingerprint", lambda: "wrong")
    assert load_thresholds()["_learned_error"] is True


def clip():
    import base64
    import cv2
    rng = np.random.default_rng(42)
    frames = []
    for i in range(16):
        raw = cv2.imencode(".jpg", rng.integers(0, 255, (64, 64, 3), dtype=np.uint8))[1].tobytes()
        frames.append(dict(ts=i * 0.066, jpeg=base64.b64encode(raw).decode()))
    return dict(participant="synthetic", session="synthetic-session", scenario="live", split="train",
                condition="Synthetic noise, software test only", consent=True, frames=frames)


def test_record_save_and_cross_split_protection(tmp_path):
    d = clip()
    saved = save_clip(tmp_path, d)
    folder = tmp_path / saved["clip_id"]
    assert len(list(folder.glob("*.jpg"))) == 16
    assert json.loads((folder / "metadata.json").read_text())["consent"] is True
    d["split"] = "test"
    with pytest.raises(ValueError, match="different split"):
        save_clip(tmp_path, d)


@pytest.mark.parametrize("fault", ["consent", "path", "timing", "image"])
def test_recorder_rejects_invalid_capture(fault):
    d = clip()
    if fault == "consent":
        d["consent"] = False
    elif fault == "path":
        d["participant"] = "../outside"
    elif fault == "timing":
        d["frames"][-1]["ts"] = 0
    else:
        d["frames"][0]["jpeg"] = "aW52YWxpZA=="
    with pytest.raises(ValueError):
        validate_clip(d)


def test_rates_keep_verify_separate_and_empty_scenarios_unknown():
    m = metrics([dict(scenario="live", label=1), dict(scenario="phone_photo", label=0)],
                ["REQUEST_VERIFICATION", "DENY"])
    assert m["live_deny_rate"] == 0
    assert m["live_non_allow_rate"] == 1
    assert m["attack_accept_rate"] == 0
    assert m["scenarios"]["mask"]["attack_accept_rate"] is None
    assert m["scenarios"]["phone_photo"]["attack_accept_wilson95_upper"] > 0


def test_http_recorder_requires_local_origin_and_token(tmp_path):
    import record
    server = ThreadingHTTPServer(("127.0.0.1", 0), record.handler(tmp_path, 0))
    port = server.server_port
    server.RequestHandlerClass = record.handler(tmp_path, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(url) as response:
            html = response.read().decode()
            assert "__TOKEN__" not in html
            assert "Enable camera" in html
        payload = json.dumps(clip()).encode()
        headers = {"Content-Type": "application/json", "Origin": url}
        request = urllib.request.Request(url + "/api/clip", payload, headers)
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(request)
        assert exc.value.code == 403
        headers["X-Recorder-Token"] = record.TOKEN
        request = urllib.request.Request(url + "/api/clip", payload, headers)
        with urllib.request.urlopen(request) as response:
            assert response.status == 201
        with urllib.request.urlopen(url + "/api/counts") as response:
            assert list(json.load(response).values()) == [1]
        headers["Origin"] = "https://unrelated.example"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(urllib.request.Request(url + "/api/clip", payload, headers))
        assert exc.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_train_and_evaluate_clis_on_synthetic_fixture(tmp_path):
    """Exercise file provenance checks and both report formats without personal recordings."""
    features = tmp_path / "features.jsonl"
    features.write_text("".join(json.dumps(r) + "\n" for r in rows()), encoding="utf-8")
    artifact, report = tmp_path / "candidate.json", tmp_path / "report.json"
    for command in ([sys.executable, "eval/train.py", "--features", str(features), "--out", str(artifact)],
                    [sys.executable, "eval/evaluate.py", "--features", str(features), "--model", str(artifact), "--out", str(report)]):
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(report.read_text())["automatically_activated"] is False
    assert "Two-second requirement NOT measured" in report.with_suffix(".md").read_text()
    features.write_text(features.read_text() + "\n")
    changed = subprocess.run([sys.executable, "eval/evaluate.py", "--features", str(features), "--model", str(artifact),
                              "--out", str(report)], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert changed.returncode != 0
    assert "changed after training" in changed.stderr
