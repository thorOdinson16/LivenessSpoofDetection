import asyncio
import json
import logging
import secrets
import struct
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import fusion, stepup
from .audit import AuditLog
from .pipeline import Pipeline
from .providers.aws_email import SesMailer, mask

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("hid.api")

state: dict = {}
SESSION_TTL = 30.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    pipe = Pipeline()
    pipe.warmup()
    state.update(
        pipe=pipe, mailer=SesMailer(), sessions={}, otp=stepup.OtpProvider(), audit=AuditLog(store=pipe.store),
        guard=stepup.AttemptGuard(**{k: pipe.cfg["stepup"][k] for k in ("max_attempts", "lockout_s")}),
    )
    log.info("pipeline warm, ready")
    yield


app = FastAPI(title="HID Liveness Kiosk", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
def health():
    p = state.get("pipe")
    return {
        "ready": bool(p and p.ready),
        "antispoof": bool(p and p.antispoof.available),
        "device": bool(p and p.device.available),
        "enrolled": len(p.gallery.people) if p else 0,
        "aws_rekognition": bool(p and p.aws and p.aws.available),
        "aws_dynamodb": bool(p and p.store and p.store.available),
    }


class SessionReq(BaseModel):
    claimed_id: str | None = None
    stepup: bool = False          # request a random active challenge
    client_id: str = "kiosk-1"


@app.post("/api/session")
def new_session(req: SessionReq):
    guard: stepup.AttemptGuard = state["guard"]
    key = req.claimed_id or req.client_id
    wait = guard.locked(key)
    if wait > 0:
        raise HTTPException(429, f"locked_out:{int(wait) + 1}s")
    now = time.time()
    for sid in [s for s, v in state["sessions"].items() if now - v["created"] > SESSION_TTL]:
        state["sessions"].pop(sid, None)
    sid, nonce = secrets.token_urlsafe(12), secrets.token_urlsafe(16)
    chal = stepup.new_challenge() if req.stepup else None
    state["sessions"][sid] = dict(nonce=nonce, created=now, claimed_id=req.claimed_id, key=key,
                                  challenge=chal, used=False)
    return {"session_id": sid, "nonce": nonce, "challenge": chal, "ttl_s": SESSION_TTL}


@app.websocket("/ws/enroll")
async def ws_enroll(ws: WebSocket):
    """Client sends binary frames (8-byte float64 ts + JPEG), then text {"t":"end","person_id":..,"name":..}."""
    await ws.accept()
    pipe: Pipeline = state["pipe"]
    loop = asyncio.get_running_loop()
    frames = []
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                b = msg["bytes"]
                fr = pipe.decode(b[8:], struct.unpack("<d", b[:8])[0])
                if fr is not None:
                    frames.append(await loop.run_in_executor(pipe.pool, pipe.analyse_frame, fr))
            elif msg.get("text"):
                d = json.loads(msg["text"])
                if d.get("t") == "end":
                    good = [f for f in frames if f.good]
                    if len(good) < 3:
                        await ws.send_json({"t": "enrolled", "ok": False,
                                            "reason": f"need 3 good frames, got {len(good)}"})
                        return
                    best = sorted(good, key=lambda f: -f.quality["blur"])[:8]
                    embs = await loop.run_in_executor(pipe.pool, lambda: [pipe.engine.embed(f) for f in best])
                    pipe.gallery.enroll(d["person_id"], d["name"], [e for e in embs if e is not None], (d.get("email") or "").strip() or None)
                    aws_n = 0
                    if pipe.aws and pipe.aws.available:
                        aws_n = await loop.run_in_executor(pipe.pool, pipe.aws.enroll, d["person_id"],
                                                           [f.image for f in best[:3]])
                    state["audit"].write("enroll", d["person_id"], {"outcome": "ENROLLED"})
                    await ws.send_json({"t": "enrolled", "ok": True, "aws_faces": aws_n})
                    return
    except WebSocketDisconnect:
        return


@app.websocket("/ws/{sid}")
async def ws_session(ws: WebSocket, sid: str, nonce: str):
    sess = state["sessions"].get(sid)
    await ws.accept()
    if (not sess or sess["used"] or not secrets.compare_digest(sess["nonce"], nonce)
            or time.time() - sess["created"] > SESSION_TTL):
        await ws.send_json({"t": "decision", "outcome": fusion.DENY, "reasons": ["session:invalid_or_replayed"]})
        await ws.close()
        return
    sess["used"] = True                      # nonce is single use
    pipe: Pipeline = state["pipe"]
    loop = asyncio.get_running_loop()
    pending, t_first = [], None
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                b = msg["bytes"]
                if len(b) < 100 or len(b) > 2_000_000:
                    continue
                t_first = t_first or time.perf_counter()
                fr = pipe.decode(b[8:], struct.unpack("<d", b[:8])[0])
                if fr is not None and len(pending) < pipe.cfg["max_frames"]:
                    pending.append(loop.run_in_executor(pipe.pool, pipe.analyse_frame, fr))  # overlaps capture
            elif msg.get("text") and json.loads(msg["text"]).get("t") == "end":
                t_end = time.perf_counter()
                frames = list(await asyncio.gather(*pending))
                out = await loop.run_in_executor(
                    pipe.pool, lambda: pipe.decide(frames, sess["claimed_id"], analysed=True))
                out = finalize(out, sess, frames)
                out["server_after_last_frame_ms"] = (time.perf_counter() - t_end) * 1000
                out["server_total_ms"] = (time.perf_counter() - (t_first or t_end)) * 1000
                state["audit"].write("decision", sess["claimed_id"] or "1:N", out)
                await ws.send_json({"t": "decision", **json.loads(json.dumps(out, default=float))})
                await ws.close()
                return
    except WebSocketDisconnect:
        return


def finalize(out: dict, sess: dict, frames) -> dict:
    """Apply step-up (random challenge) and the lockout policy on top of the raw decision."""
    guard: stepup.AttemptGuard = state["guard"]
    cfg = state["pipe"].cfg
    if sess["challenge"]:
        chal = stepup.check_challenge(frames, sess["challenge"])
        out["challenge"] = chal
        lc, ic = cfg["liveness"], cfg["identity"]
        ident = out.get("identity") or {}
        ident_ok = ident.get("best", 0) >= ic["id_lo"] and not ident.get("error")
        live_ok = out.get("live", 0) >= (lc["live_lo"] + lc["live_hi"]) / 2
        if (out["outcome"] == fusion.VERIFY and chal["passed"] and ident_ok and live_ok
                and not out.get("signals_missing")):
            out.update(outcome=fusion.ALLOW, reasons=["stepup_challenge_passed"])
            guard.reset(sess["key"])
        elif out["outcome"] != fusion.ALLOW:
            if guard.fail(sess["key"]):
                out.update(outcome=fusion.DENY, reasons=out["reasons"] + ["stepup:locked_out"])
        else:
            guard.reset(sess["key"])
    elif out["outcome"] == fusion.ALLOW:
        guard.reset(sess["key"])
    return out


class OtpReq(BaseModel):
    person_id: str


@app.post("/api/otp/request")
def otp_request(r: OtpReq):
    person = state["pipe"].gallery.people.get(r.person_id)
    if not person:
        raise HTTPException(404, "unknown person")
    email = person.get("email")
    if not email:
        raise HTTPException(409, "no email on file for this person")
    code = state["otp"].issue(r.person_id)
    ok, why = state["mailer"].send_otp(email, code, person["name"])
    if not ok:
        state["otp"].codes.pop(r.person_id, None)         # never leave a usable code that was not delivered
        raise HTTPException(502, "email_not_sent:" + why)
    log.info("OTP emailed for %s", r.person_id)
    return {"sent": True, "to": mask(email)}


class OtpVerify(BaseModel):
    person_id: str
    code: str


@app.post("/api/otp/verify")
def otp_verify(r: OtpVerify):
    ok = state["otp"].verify(r.person_id, r.code)
    return {"outcome": fusion.ALLOW if ok else fusion.DENY, "reasons": ["otp_ok" if ok else "otp_failed"]}


@app.get("/api/people")
def people():
    return [{"person_id": k, "name": v["name"], "has_email": bool(v.get("email"))} for k, v in state["pipe"].gallery.people.items()]


@app.delete("/api/people/{person_id}")
def delete_person(person_id: str):
    if person_id not in state["pipe"].gallery.people:
        raise HTTPException(404, "unknown person")
    state["pipe"].gallery.delete(person_id)
    if state["pipe"].aws:
        state["pipe"].aws.delete(person_id)
    state["audit"].write("delete_person", person_id, {"outcome": "DELETED"})
    return {"deleted": person_id}


# ---------------- AWS Rekognition Face Liveness (step-up) ----------------
LV_TTL = 300.0


@app.get("/api/aws-config")
def aws_config():
    import json as _json
    from .config import ROOT
    p = ROOT / "config" / "aws_resources.json"
    if not p.exists():
        raise HTTPException(404, "aws liveness not configured")
    return _json.loads(p.read_text(encoding="utf-8"))


class LvStart(BaseModel):
    claimed_id: str | None = None
    client_id: str = "kiosk-1"


@app.post("/api/liveness/session")
def lv_session(r: LvStart):
    pipe: Pipeline = state["pipe"]
    key = r.claimed_id or r.client_id
    wait = state["guard"].locked(key)
    if wait > 0:
        raise HTTPException(429, f"locked_out:{int(wait) + 1}s")
    if not (pipe.aws and pipe.aws.available):
        raise HTTPException(503, "aws unavailable")
    try:
        sid = pipe.aws.rk.create_face_liveness_session(Settings={"AuditImagesLimit": 1})["SessionId"]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "aws_session_failed:" + getattr(e, "response", {}).get("Error", {}).get("Code", type(e).__name__))
    now = time.time()
    lv = state.setdefault("lv", {})
    for k in [k for k, v in lv.items() if now - v["created"] > LV_TTL]:
        lv.pop(k, None)
    lv[sid] = dict(created=now, claimed_id=r.claimed_id, key=key, used=False)
    return {"session_id": sid}


class LvResult(BaseModel):
    session_id: str


@app.post("/api/liveness/result")
def lv_result(r: LvResult):
    pipe: Pipeline = state["pipe"]
    cfg = pipe.cfg
    sess = state.get("lv", {}).get(r.session_id)
    if not sess or sess["used"] or time.time() - sess["created"] > LV_TTL:
        return {"outcome": fusion.DENY, "reasons": ["session:invalid_or_replayed"]}
    sess["used"] = True                                   # single use
    guard: stepup.AttemptGuard = state["guard"]

    def fail(reasons, outcome=fusion.DENY):
        locked = guard.fail(sess["key"])
        if locked:
            reasons = reasons + ["stepup:locked_out"]
            outcome = fusion.DENY
        return {"outcome": outcome, "reasons": reasons, "provider": "aws_face_liveness"}

    try:
        res = pipe.aws.rk.get_face_liveness_session_results(SessionId=r.session_id)
    except Exception as e:  # noqa: BLE001
        return {"outcome": fusion.VERIFY, "reasons": ["aws_error:" + getattr(e, "response", {}).get("Error", {}).get("Code", type(e).__name__)],
                "action": "recapture", "provider": "aws_face_liveness"}
    conf = float(res.get("Confidence") or 0.0)
    status = res.get("Status")
    need = cfg.get("aws", {}).get("liveness_min", 90.0)
    info = {"aws_confidence": conf, "aws_status": status}
    if status != "SUCCEEDED":
        return {**fail(["liveness:aws_" + str(status).lower()], fusion.VERIFY), **info}
    if conf < need:
        return {**fail(["spoof:aws_liveness_low"]), **info}
    ref = (res.get("ReferenceImage") or {}).get("Bytes")
    if not ref:
        return {**fail(["liveness:no_reference_image"], fusion.VERIFY), **info}

    # identity on AWS's own reference frame: local ArcFace + Rekognition search must both agree
    fr = pipe.decode(ref, 0.0)
    if fr is None:
        return {**fail(["liveness:bad_reference_image"], fusion.VERIFY), **info}
    pipe.analyse_frame(fr)
    emb = pipe.engine.embed(fr) if fr.face_obj is not None else None
    if emb is None:
        return {**fail(["identity:no_face_in_reference"], fusion.VERIFY), **info}
    ident = pipe.gallery.match([emb], sess["claimed_id"])
    ic = cfg["identity"]
    if ident.get("error") or ident["best"] < ic["id_hi"]:
        return {**fail(["identity:no_match"]), **info, "identity": ident}
    aws_id = pipe.aws.search(fr.image)
    if (ident["best_id"] in pipe.aws.indexed and not aws_id.get("error")
            and (aws_id.get("person_id") != ident["best_id"] or aws_id.get("similarity", 0) < cfg["aws"]["min_similarity"])):
        return {**fail(["identity:providers_disagree"], fusion.VERIFY), **info, "identity": ident}
    guard.reset(sess["key"])
    out = {"outcome": fusion.ALLOW, "reasons": ["aws_liveness_passed", "live_and_identity_match"], "provider": "aws_face_liveness",
           "identity": {"best_id": ident["best_id"], "best": ident["best"], "mode": ident["mode"], "consistency": 1.0}, **info}
    state["audit"].write("decision", ident["best_id"], out)
    return out


# ---------------- static kiosk UI (production build served by the same origin) ----------------
from pathlib import Path as _Path  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

_DIST = _Path(__file__).resolve().parent.parent / "static"
if _DIST.exists():
    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="ui")
