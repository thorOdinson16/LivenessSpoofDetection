"""Merge clips recorded on ANOTHER machine, camera or person into eval/data/clips, with the recorder's own validation.

More people and more cameras are what the anti-spoof gate needs next, and not everyone can record on one laptop.
Zip layout (the recorder's format):  clips/<clip_id>/00.jpg ... 15.jpg  +  clips/<clip_id>/metadata.json

Checked per clip: explicit consent; safe names (no path traversal); size limits; every frame a real JPEG of sane size; 16
frames with strictly increasing timestamps spanning 0.4-4 s; content hash matches; scenario and split are known; and the
same person/session never appears in two splits (here or in clips already on disk). A bad clip is rejected whole and
nothing of it is written. Re-importing the same zip changes nothing. Idea adapted from a teammate's clip importer.

Use a unique participant id per real person across machines (for example q04), never reuse one for a different person.
After importing, run `python eval/extract.py` again: all rows must come from the same extractor version.

    python eval/import_clips.py clips.zip [--dry-run]
"""
import argparse
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path

import cv2
import numpy as np

from common import DATA, SCENARIOS, SPLITS, write_json

SAFE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ENTRY = re.compile(r"clips/([A-Za-z0-9_-]{1,64})/(metadata\.json|\d{2}\.jpg)")
MAX_CLIPS, MAX_TOTAL = 300, 300_000_000
KEYS = ("participant", "session", "scenario", "split", "condition", "consent", "clip_id", "timestamps", "n_frames",
        "content_sha256")


def read_zip(path: Path):
    """Group the archive into {clip_id: {"files": {name: bytes}}}, refusing anything unexpected or oversized."""
    clips, total = {}, 0
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            m = ENTRY.fullmatch(info.filename)
            if not m:
                raise ValueError(f"unexpected entry in archive: {info.filename[:80]!r}")
            limit = 20_000 if m.group(2) == "metadata.json" else 500_000
            if info.file_size > limit:
                raise ValueError(f"{info.filename} is too large")
            total += info.file_size
            if total > MAX_TOTAL or len(clips) > MAX_CLIPS:
                raise ValueError("archive is too large")
            clips.setdefault(m.group(1), {})[m.group(2)] = z.read(info)
    return clips


def check_clip(cid: str, files: dict) -> tuple[dict, list[bytes]]:
    if "metadata.json" not in files:
        raise ValueError("no metadata.json")
    try:
        meta = json.loads(files["metadata.json"])
    except ValueError:
        raise ValueError("metadata.json is not valid JSON") from None
    if not isinstance(meta, dict) or any(k not in meta for k in KEYS):
        raise ValueError("metadata is missing required fields")
    if meta["consent"] is not True:
        raise ValueError("no participant consent")
    if meta["clip_id"] != cid:
        raise ValueError("clip_id does not match its folder")
    for k in ("participant", "session"):
        if not isinstance(meta[k], str) or not SAFE.fullmatch(meta[k]):
            raise ValueError(f"{k} must be 1-64 letters, digits, underscores or hyphens")
    if meta["split"] not in SPLITS or meta["scenario"] not in SCENARIOS:
        raise ValueError("unknown split or scenario")
    if not isinstance(meta["condition"], str) or not 1 <= len(meta["condition"].strip()) <= 200:
        raise ValueError("condition must describe the lighting, camera and attack device")
    names = sorted(n for n in files if n != "metadata.json")
    if names != [f"{i:02d}.jpg" for i in range(16)] or meta["n_frames"] != 16:
        raise ValueError("exactly 16 frames 00.jpg-15.jpg required")
    ts = meta["timestamps"]
    if (not isinstance(ts, list) or len(ts) != 16 or not all(isinstance(t, (int, float)) and math.isfinite(t) for t in ts)
            or any(b <= a for a, b in zip(ts, ts[1:])) or not 0.4 <= ts[-1] - ts[0] <= 4):
        raise ValueError("timestamps invalid: need 16 increasing values spanning 0.4-4 s")
    frames = [files[n] for n in names]
    for raw in frames:
        if not 100 <= len(raw) <= 500_000 or not raw.startswith(b"\xff\xd8"):
            raise ValueError("a frame is not a JPEG of acceptable size")
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if img is None or max(img.shape[:2]) > 960 or min(img.shape[:2]) < 32:
            raise ValueError("a frame cannot be decoded or has a side outside 32-960 px")
    if hashlib.sha256(b"".join(frames)).hexdigest() != meta["content_sha256"]:
        raise ValueError("content hash does not match the frames")
    return meta, frames


def existing_state(root: Path):
    owner, ids, hashes = {}, {}, {}
    for p in root.glob("*/metadata.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        owner[("participant", d["participant"])] = d["split"]
        owner[("session", d["session"])] = d["split"]
        ids[d["clip_id"]] = d["content_sha256"]
        hashes[d["content_sha256"]] = d["clip_id"]
    return owner, ids, hashes


def import_zip(path: Path, root: Path = DATA / "clips", dry_run: bool = False) -> dict:
    groups = read_zip(path)
    owner, ids, hashes = existing_state(root)
    out = {"added": [], "already_there": [], "duplicates": [], "rejected": []}
    for cid in sorted(groups):
        try:
            meta, frames = check_clip(cid, groups[cid])
            if cid in ids:
                if ids[cid] != meta["content_sha256"]:
                    raise ValueError("a different clip with this id already exists")
                out["already_there"].append(cid)
                continue
            if meta["content_sha256"] in hashes:
                out["duplicates"].append(cid)
                continue
            for kind in ("participant", "session"):
                if owner.get((kind, meta[kind]), meta["split"]) != meta["split"]:
                    raise ValueError(f"{kind} {meta[kind]!r} already belongs to a different split")
            if not dry_run:
                target = root / cid
                target.mkdir(parents=True)
                for i, raw in enumerate(frames):
                    (target / f"{i:02d}.jpg").write_bytes(raw)
                write_json(target / "metadata.json", meta)     # metadata last: a partial clip is ignored
            owner[("participant", meta["participant"])] = meta["split"]
            owner[("session", meta["session"])] = meta["split"]
            ids[cid], hashes[meta["content_sha256"]] = meta["content_sha256"], cid
            out["added"].append(cid)
        except ValueError as e:
            out["rejected"].append((cid, str(e)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip", type=Path)
    ap.add_argument("--dry-run", action="store_true", help="validate only; write nothing")
    a = ap.parse_args()
    try:
        r = import_zip(a.zip, dry_run=a.dry_run)
    except (ValueError, zipfile.BadZipFile) as e:
        ap.error(str(e))
    print(f"{'would import' if a.dry_run else 'imported'} {len(r['added'])}, already there {len(r['already_there'])}, "
          f"duplicate content {len(r['duplicates'])}, rejected {len(r['rejected'])}")
    for cid, why in r["rejected"]:
        print(f"  rejected {cid}: {why}")
    if r["added"] and not a.dry_run:
        print("Next: python eval/extract.py   (re-extract everything so all rows share one extractor version)")


if __name__ == "__main__":
    main()
