"""Encryption at rest for face templates (no models or AWS needed)."""
import json

import numpy as np
import pytest
from cryptography.fernet import Fernet

from app import vault
from app.identity import Gallery


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setattr(vault, "_f", Fernet(Fernet.generate_key()))


def embs(seed=0, n=4):
    rng = np.random.default_rng(seed)
    return [rng.normal(size=512).astype("float32") for _ in range(n)]


def test_roundtrip_and_ciphertext_differs():
    token = vault.enc_str("secret templates")
    assert vault.is_token(token) and "secret" not in token
    assert vault.dec_str(token) == "secret templates"


def test_plaintext_passes_through_for_migration():
    assert vault.dec_str('[[0.1, 0.2]]') == '[[0.1, 0.2]]'


def test_wrong_key_is_refused(monkeypatch):
    token = vault.enc_str("x")
    monkeypatch.setattr(vault, "_f", Fernet(Fernet.generate_key()))
    with pytest.raises(ValueError):
        vault.dec_str(token)


def test_gallery_file_holds_no_plaintext_templates(tmp_path):
    g = Gallery(path=tmp_path / "g.json")
    g.enroll("p1", "P", embs())
    text = (tmp_path / "g.json").read_text(encoding="utf-8")
    raw = json.loads(text)["p1"]
    assert "templates" not in raw and vault.is_token(raw["templates_enc"])
    first = g.people["p1"]["templates"][0].tolist()[0]
    assert repr(float(first))[:8] not in text                     # no template numbers visible in the file


def test_gallery_reloads_and_still_matches(tmp_path):
    e = embs(1)
    Gallery(path=tmp_path / "g.json").enroll("p1", "P", e)
    g2 = Gallery(path=tmp_path / "g.json")                         # new process, same key
    m = g2.match(e, "p1")
    assert m["best"] > 0.95


def test_legacy_plaintext_gallery_is_migrated(tmp_path):
    e = embs(2)
    plain = Gallery(path=tmp_path / "g.json")
    plain.enroll("p1", "P", e)
    raw = json.loads((tmp_path / "g.json").read_text(encoding="utf-8"))
    raw["p1"]["templates"] = json.loads(vault.dec_str(raw["p1"].pop("templates_enc")))   # simulate an old file
    (tmp_path / "g.json").write_text(json.dumps(raw), encoding="utf-8")
    g = Gallery(path=tmp_path / "g.json")
    assert "p1" in g.people
    after = json.loads((tmp_path / "g.json").read_text(encoding="utf-8"))["p1"]
    assert "templates" not in after and "templates_enc" in after   # rewritten encrypted


def test_gallery_with_wrong_key_skips_person_instead_of_crashing(tmp_path, monkeypatch):
    Gallery(path=tmp_path / "g.json").enroll("p1", "P", embs(3))
    monkeypatch.setattr(vault, "_f", Fernet(Fernet.generate_key()))
    g = Gallery(path=tmp_path / "g.json")
    assert "p1" not in g.people                                    # cannot be recognised: fails safe
