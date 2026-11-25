"""End-to-end check against a running server: python tests/e2e_ws.py [base_url]"""
import asyncio
import json
import struct
import sys
import time
import urllib.request

import os
from pathlib import Path

import cv2
import websockets
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

BASE = sys.argv[1] if len(sys.argv) > 1 else "localhost:8077"
TLS = not BASE.startswith("localhost")
HTTP, WS = ("https", "wss") if TLS else ("http", "ws")
IMG = cv2.resize(cv2.imread("tests/selfie.jpeg"), None, fx=0.5, fy=0.5)


def jpeg(img):
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()


def post(path, body):
    req = urllib.request.Request(f"{HTTP}://{BASE}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())


async def send_burst(ws, frames, fps=15):
    t0 = time.time()
    for i, f in enumerate(frames):
        await ws.send(struct.pack("<d", t0 + i / fps) + jpeg(f))
        await asyncio.sleep(1 / fps)


async def enroll(pid="p1"):
    async with websockets.connect(f"{WS}://{BASE}/ws/enroll") as ws:
        await ws.send(json.dumps({"t": "auth", "code": os.environ.get("LIVENESS_ADMIN_CODE", "")}))
        await send_burst(ws, [IMG] * 8)
        await ws.send(json.dumps({"t": "end", "person_id": pid, "name": "Test"}))
        print("enroll:", await ws.recv())


async def verify(frames, claimed="p1", stepup=False):
    s = post("/api/session", {"claimed_id": claimed, "stepup": stepup})
    t0 = time.perf_counter()
    async with websockets.connect(f"{WS}://{BASE}/ws/{s['session_id']}?nonce={s['nonce']}") as ws:
        await send_burst(ws, frames)
        await ws.send(json.dumps({"t": "end"}))
        out = json.loads(await ws.recv())
    out["client_total_ms"] = (time.perf_counter() - t0) * 1000
    return s, out


def noisy(n=12, shift=0.0, seed=0):
    import numpy as np
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        im = IMG.astype("float32") + rng.normal(0, 3, IMG.shape)
        if shift:
            M = np.float32([[1, 0, shift * i], [0, 1, 0]])
            im = cv2.warpAffine(im, M, (IMG.shape[1], IMG.shape[0]))
        out.append(im.clip(0, 255).astype("uint8"))
    return out


async def main():
    await enroll()
    s, out = await verify([IMG] * 12)
    print("1) identical frames   ->", out["outcome"], out["reasons"])
    assert out["outcome"] == "DENY"
    s2, out = await verify(noisy())
    print("2) still photo + sensor noise ->", out["outcome"], out["reasons"], f"after_last_frame={out['server_after_last_frame_ms']:.0f}ms")
    assert out["outcome"] != "ALLOW"
    s3, out = await verify(noisy(shift=1.5, seed=1))
    print("3) photo sliding sideways (flat motion) ->", out["outcome"], out["reasons"], out["signals"]["planar"])
    assert out["outcome"] != "ALLOW"
    async with websockets.connect(f"{WS}://{BASE}/ws/{s['session_id']}?nonce={s['nonce']}") as ws:
        r = json.loads(await ws.recv())
        print("4) replayed nonce     ->", r["outcome"], r["reasons"])
        assert r["outcome"] == "DENY"
    print("OK")


asyncio.run(main())
