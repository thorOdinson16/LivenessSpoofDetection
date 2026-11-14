"""Consent-based webcam burst recorder, bound to loopback. python eval/record.py"""
import argparse
import base64
import hashlib
import json
import math
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from common import DATA, SCENARIOS, SPLITS, write_json

MAX_BODY = 12_000_000
TOKEN = secrets.token_urlsafe(24)
LOCK = threading.Lock()


def validate_clip(d):
    import cv2
    import numpy as np
    if d.get("consent") is not True:
        raise ValueError("Confirm the participant's consent first")
    for k in ("participant", "session"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", d.get(k, "")):
            raise ValueError(k + " must use 1-64 letters, digits, underscores or hyphens")
    if d.get("split") not in SPLITS or d.get("scenario") not in SCENARIOS:
        raise ValueError("Invalid split or scenario")
    if not isinstance(d.get("condition"), str) or not 1 <= len(d["condition"].strip()) <= 200:
        raise ValueError("Describe the lighting, camera and attack device (max 200 characters)")
    frames = d.get("frames", [])
    if len(frames) != 16:
        raise ValueError("Exactly 16 frames required")
    decoded, ts = [], []
    for f in frames:
        t = float(f["ts"])
        if not math.isfinite(t):
            raise ValueError("Invalid frame timestamp")
        ts.append(t)
        raw = base64.b64decode(f["jpeg"], validate=True)
        if not 100 <= len(raw) <= 500_000 or not raw.startswith(b"\xff\xd8"):
            raise ValueError("Invalid JPEG frame")
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if image is None or max(image.shape[:2]) > 960 or min(image.shape[:2]) < 32:
            raise ValueError("Frame must be a JPEG with sides between 32 and 960 pixels")
        decoded.append(raw)
    if any(b <= a for a, b in zip(ts, ts[1:])) or not 0.4 <= ts[-1] - ts[0] <= 4:
        raise ValueError("Capture timing invalid or too slow; please retry")
    return decoded, [t - ts[0] for t in ts]


def save_clip(root: Path, d):
    frames, ts = validate_clip(d)
    with LOCK:
        # The participant represents the person depicted, even when another person holds the phone.
        for p in root.glob("*/metadata.json"):
            old = json.loads(p.read_text(encoding="utf-8"))
            if (old["participant"] == d["participant"] or old["session"] == d["session"]) and old["split"] != d["split"]:
                raise ValueError("Participant/session already belongs to a different split")
        cid = uuid.uuid4().hex
        target = root / cid
        target.mkdir(parents=True)
        for i, raw in enumerate(frames):
            (target / f"{i:02d}.jpg").write_bytes(raw)
        meta = {k: d[k] for k in ("participant", "session", "scenario", "split", "condition", "consent")}
        meta.update(clip_id=cid, captured_at=time.time(), timestamps=ts, n_frames=len(frames),
                    content_sha256=hashlib.sha256(b"".join(frames)).hexdigest(), capture_span_ms=(ts[-1] - ts[0]) * 1000)
        write_json(target / "metadata.json", meta)  # metadata committed last; partial clips ignored
        return meta


def summary(root):
    counts = {}
    for p in root.glob("*/metadata.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        key = "/".join(d[k] for k in ("participant", "split", "scenario"))
        counts[key] = counts.get(key, 0) + 1
    return counts


def handler(root, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, data, mime="application/json"):
            body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") not in (f"localhost:{port}", f"127.0.0.1:{port}"):
                self.respond(403, {"error": "Local recorder only"})
            elif self.path == "/":
                html = Path(__file__).with_name("recorder.html").read_text(encoding="utf-8")
                self.respond(200, html.replace("__TOKEN__", TOKEN), "text/html")
            elif self.path == "/api/counts":
                self.respond(200, summary(root))
            else:
                self.respond(404, {"error": "Not found"})

        def do_POST(self):
            origins = (f"http://localhost:{port}", f"http://127.0.0.1:{port}")
            if (self.path != "/api/clip" or self.headers.get("Origin") not in origins
                    or not secrets.compare_digest(self.headers.get("X-Recorder-Token", ""), TOKEN)):
                self.respond(403, {"error": "Open the recorder locally and reload the page"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    raise ValueError("Recording too large")
                self.connection.settimeout(20)
                d = json.loads(self.rfile.read(length))
                meta = save_clip(root, d)
                self.respond(201, {"saved": meta["clip_id"], "counts": summary(root)})
            except (ValueError, KeyError, TypeError) as e:
                self.respond(400, {"error": str(e)})
            except Exception:
                self.respond(500, {"error": "Could not save recording; check terminal and disk space"})
                raise
    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8078)
    p.add_argument("--data", type=Path, default=DATA)
    args = p.parse_args()
    root = args.data.resolve() / "clips"
    root.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(root, args.port))
    print(f"Recorder ready: http://localhost:{args.port}", flush=True)
    print(f"Local recordings: {root}\nNo camera is opened until you click Enable camera.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
