"""Importing clips from another machine: validation and safety (synthetic images only; not accuracy results)."""
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "backend"))

import import_clips as ic  # noqa: E402


def jpeg(seed):
    rng = np.random.default_rng(seed)
    return cv2.imencode(".jpg", rng.integers(0, 255, (64, 64, 3), dtype=np.uint8))[1].tobytes()


def make_clip(cid="a" * 8, participant="q01", session="q01-s1", split="train", scenario="live", seed=0, **over):
    frames = [jpeg(seed * 100 + i) for i in range(16)]
    meta = dict(participant=participant, session=session, scenario=scenario, split=split, condition="office light, laptop webcam",
                consent=True, clip_id=cid, captured_at=1.0, timestamps=[i * 0.066 for i in range(16)], n_frames=16,
                content_sha256=hashlib.sha256(b"".join(frames)).hexdigest(), capture_span_ms=990.0)
    meta.update(over)
    return meta, frames


def build_zip(path, clips, extra=None):
    with zipfile.ZipFile(path, "w") as z:
        for meta, frames in clips:
            cid = meta["clip_id"]
            z.writestr(f"clips/{cid}/metadata.json", json.dumps(meta))
            for i, f in enumerate(frames):
                z.writestr(f"clips/{cid}/{i:02d}.jpg", f)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "clips"
    r.mkdir()
    return r


def run(tmp_path, root, clips, **kw):
    return ic.import_zip(build_zip(tmp_path / "in.zip", clips, **kw), root)


def test_valid_clip_is_imported_and_reimport_changes_nothing(tmp_path, root):
    clip = make_clip()
    r = run(tmp_path, root, [clip])
    assert r["added"] == ["a" * 8] and not r["rejected"]
    assert (root / ("a" * 8) / "metadata.json").exists() and len(list((root / ("a" * 8)).glob("*.jpg"))) == 16
    r2 = run(tmp_path, root, [clip])
    assert r2["added"] == [] and r2["already_there"] == ["a" * 8]


@pytest.mark.parametrize("over,why", [
    ({"consent": False}, "consent"),
    ({"content_sha256": "0" * 64}, "hash"),
    ({"scenario": "hologram"}, "scenario"),
    ({"split": "dev"}, "scenario"),
    ({"participant": "../x"}, "participant"),
    ({"timestamps": [0.0] * 16}, "timestamps"),
    ({"timestamps": [i * 0.5 for i in range(16)]}, "timestamps"),         # spans 7.5 s
    ({"condition": ""}, "condition"),
    ({"clip_id": "zzzzzzzz"}, "folder"),
])
def test_bad_metadata_is_rejected_and_nothing_is_written(tmp_path, root, over, why):
    meta, frames = make_clip(**{k: v for k, v in over.items()})
    meta["clip_id"] = over.get("clip_id", "b" * 8)
    # folder name stays "b"*8 so a clip_id override is a genuine mismatch
    with zipfile.ZipFile(tmp_path / "in.zip", "w") as z:
        z.writestr(f"clips/{'b' * 8}/metadata.json", json.dumps(meta))
        for i, f in enumerate(frames):
            z.writestr(f"clips/{'b' * 8}/{i:02d}.jpg", f)
    r = ic.import_zip(tmp_path / "in.zip", root)
    assert r["added"] == [] and len(r["rejected"]) == 1 and why in r["rejected"][0][1]
    assert list(root.iterdir()) == []


def test_wrong_frame_count_or_corrupt_frame_rejected(tmp_path, root):
    meta, frames = make_clip(cid="c" * 8)
    r = run(tmp_path, root, [(meta, frames[:15])])
    assert r["rejected"] and "16 frames" in r["rejected"][0][1]
    meta2, frames2 = make_clip(cid="d" * 8)
    frames2[3] = b"\xff\xd8" + b"not an image" * 20
    meta2["content_sha256"] = hashlib.sha256(b"".join(frames2)).hexdigest()
    r2 = run(tmp_path, root, [(meta2, frames2)])
    assert r2["rejected"] and "decoded" in r2["rejected"][0][1]


def test_path_traversal_and_unexpected_entries_refuse_the_archive(tmp_path, root):
    meta, frames = make_clip()
    for bad in ("clips/../evil/00.jpg", "../evil.txt", "clips/a/b/00.jpg", "readme.txt"):
        z = build_zip(tmp_path / "bad.zip", [(meta, frames)], extra={bad: b"x"})
        with pytest.raises(ValueError):
            ic.import_zip(z, root)
    assert list(root.iterdir()) == []


def test_oversized_member_refused(tmp_path, root):
    z = tmp_path / "big.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("clips/aaaa/00.jpg", b"\xff\xd8" + b"\0" * 600_000)
    with pytest.raises(ValueError, match="too large"):
        ic.import_zip(z, root)


def test_person_cannot_appear_in_two_splits_across_imports(tmp_path, root):
    run(tmp_path, root, [make_clip(cid="e" * 8, participant="q02", session="q02-s1", split="train", seed=1)])
    r = run(tmp_path, root, [make_clip(cid="f" * 8, participant="q02", session="q02-s2", split="test", seed=2)])
    assert r["added"] == [] and "different split" in r["rejected"][0][1]


def test_person_cannot_appear_in_two_splits_within_one_zip(tmp_path, root):
    r = run(tmp_path, root, [make_clip(cid="1" * 8, participant="q03", session="s3a", split="train", seed=3),
                             make_clip(cid="2" * 8, participant="q03", session="s3b", split="validation", seed=4)])
    assert r["added"] == ["1" * 8] and len(r["rejected"]) == 1


def test_same_content_under_another_id_is_a_duplicate(tmp_path, root):
    meta, frames = make_clip(cid="3" * 8, seed=5)
    run(tmp_path, root, [(meta, frames)])
    meta2 = dict(meta, clip_id="4" * 8)
    r = run(tmp_path, root, [(meta2, frames)])
    assert r["added"] == [] and r["duplicates"] == ["4" * 8]


def test_same_id_with_different_content_is_rejected(tmp_path, root):
    run(tmp_path, root, [make_clip(cid="5" * 8, seed=6)])
    r = run(tmp_path, root, [make_clip(cid="5" * 8, seed=7)])
    assert r["added"] == [] and "already exists" in r["rejected"][0][1]


def test_dry_run_writes_nothing(tmp_path, root):
    r = ic.import_zip(build_zip(tmp_path / "in.zip", [make_clip()]), root, dry_run=True)
    assert r["added"] == ["a" * 8] and list(root.iterdir()) == []
