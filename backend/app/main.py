import asyncio
import json
import logging
import os
import re
import secrets
import struct
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import datetime as dt

from . import fusion, policy, stepup, totp
from .audit import AuditLog
from .connectivity import Connectivity
from .pipeline import Pipeline
from .providers.aws_email import SesMailer, mask

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("liveness.api")

state: dict = {}
SESSION_TTL = 30.0

# Admin endpoints (enrol, delete, policy edits, demo controls) need LIVENESS_ADMIN_CODE when it is set.
ADMIN_CODE = os.environ.get("LIVENESS_ADMIN_CODE", "")
admin_guard = stepup.AttemptGuard(5, 60)          # 5 wrong codes => 60 s lockout
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


def admin_ok(code: str | None) -> bool:
    if not ADMIN_CODE:
        return True                                # no code configured: open (local development)
    if admin_guard.locked("admin") > 0:
        raise HTTPException(429, "admin locked after too many wrong codes")
    ok = bool(code) and secrets.compare_digest(code.encode(), ADMIN_CODE.encode())
    if ok:
        admin_guard.reset("admin")
    else:
        admin_guard.fail("admin")
    return ok


def require_admin(x_admin_code: str | None = Header(None)):
    if not admin_ok(x_admin_code):
        raise HTTPException(401, "admin code required")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pipe = Pipeline()
    pipe.warmup()
    cfg = pipe.cfg
    probe = pipe.store.ping if (pipe.store and pipe.store.available) else None   # no central configured => standalone

    net = Connectivity(probe, cfg["offline"]["check_interval_s"], cfg["offline"]["failures_to_trip"],
                       on_reconnect=lambda: resync())
    audit = AuditLog(store=pipe.store, is_offline=lambda: net.offline)
    pipe.is_offline = lambda: net.offline
    state.update(
        pipe=pipe, mailer=SesMailer(), sessions={}, otp=stepup.OtpProvider(), audit=audit, net=net, clock_offset=None,
        guard=stepup.AttemptGuard(**{k: cfg["stepup"][k] for k in ("max_attempts", "lockout_s")}),
    )
    net.start()
    stop = threading.Event()
    threading.Thread(target=maintenance, args=(stop,), daemon=True, name="maintenance").start()
    log.info("pipeline warm, ready (mode=%s)", net.mode)
    yield
    stop.set()
    net.stop()


def resync():
    """On (re)connect: pull the latest gallery/policies, then push queued offline decisions."""
    pipe: Pipeline = state["pipe"]
    pipe.gallery.sync_from_store()
    if pipe.aws:
        pipe.aws.refresh_index()
    n = state["audit"].flush()
    log.info("resync done: %d queued decision(s) synced", n)


def maintenance(stop: threading.Event):
    last_pull = time.time()
    while not stop.wait(10):
        try:
            net = state["net"]
            if net.offline:
                continue
            if state["audit"].pending:
                state["audit"].flush()
            if time.time() - last_pull > 60:          # keep the offline cache (and revocations) fresh
                state["pipe"].gallery.sync_from_store()
                last_pull = time.time()
        except Exception:  # noqa: BLE001
            log.exception("maintenance error")


app = FastAPI(title="Liveness Kiosk", lifespan=lifespan)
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
        "fusion_model": ("invalid" if p and p.cfg.get("_learned_error") else
                         "trained" if p and p.cfg.get("_learned_model") is not None else "baseline"),
    }


class SessionReq(BaseModel):
    claimed_id: str | None = None
    stepup: bool = False          # request a random active challenge
    client_id: str = "kiosk-1"
    zone: str | None = None       # which door this kiosk guards


@app.post("/api/session")
def new_session(req: SessionReq):
    guard: stepup.AttemptGuard = state["guard"]
    zone = check_zone(req.zone)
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
                                  challenge=chal, used=False, zone=zone)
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
                    if state["net"].offline:
                        await ws.send_json({"t": "enrolled", "ok": False, "reason": "offline: enrolment needs the central server"})
                        return
                    if not admin_ok(d.get("code")):
                        await ws.send_json({"t": "enrolled", "ok": False, "reason": "admin code required"})
                        return
                    pid, name = (d.get("person_id") or "").strip(), (d.get("name") or "").strip()
                    if not ID_RE.match(pid) or not (1 <= len(name) <= 80):
                        await ws.send_json({"t": "enrolled", "ok": False,
                                            "reason": "ID must be 1-40 letters, digits, . _ - and a name is required"})
                        return
                    if pid in pipe.gallery.people:
                        await ws.send_json({"t": "enrolled", "ok": False,
                                            "reason": f"ID '{pid}' is already enrolled. Delete it first or pick another ID."})
                        return
                    d["person_id"], d["name"] = pid, name
                    role = d.get("role") if d.get("role") in pipe.cfg["policy"]["roles"] else None
                    good = [f for f in frames if f.good]
                    if len(good) < 3:
                        await ws.send_json({"t": "enrolled", "ok": False,
                                            "reason": f"need 3 good frames, got {len(good)}"})
                        return
                    best = sorted(good, key=lambda f: -f.quality["blur"])[:8]
                    embs = await loop.run_in_executor(pipe.pool, lambda: [pipe.engine.embed(f) for f in best])
                    embs = [e for e in embs if e is not None]
                    if len(embs) < 3:
                        await ws.send_json({"t": "enrolled", "ok": False, "reason": "could not read the face clearly: try again"})
                        return
                    if pipe.gallery.people:                 # the same face must not be enrolled under a second ID
                        m = pipe.gallery.match(embs, None)
                        if m.get("best_id") and m["best"] >= pipe.cfg["identity"]["id_hi"]:
                            who = pipe.gallery.people[m["best_id"]]["name"]
                            await ws.send_json({"t": "enrolled", "ok": False,
                                                "reason": f"This face is already enrolled as {who} ({m['best_id']})."})
                            return
                    pipe.gallery.enroll(d["person_id"], d["name"], embs, (d.get("email") or "").strip() or None, role)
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
    pending, t_first, aws_fut = [], None, None
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if aws_fut is None and pipe.aws and pipe.aws.available and not state["net"].offline:
                for pf in pending:      # start the Rekognition lookup on the first good frame: its latency overlaps the capture
                    if pf.done() and not pf.cancelled() and pf.exception() is None and pf.result().good:
                        aws_fut = pipe.pool.submit(pipe.aws.search, pf.result().image)
                        break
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
                    pipe.pool, lambda: pipe.decide(frames, sess["claimed_id"], analysed=True, aws_future=aws_fut))
                out = finalize(out, sess, frames)
                out["server_after_last_frame_ms"] = (time.perf_counter() - t_end) * 1000
                out["server_total_ms"] = (time.perf_counter() - (t_first or t_end)) * 1000
                state["audit"].write("decision", sess["claimed_id"] or "1:N", out)
                await ws.send_json({"t": "decision", **json.loads(json.dumps(out, default=float))})
                await ws.close()
                return
    except WebSocketDisconnect:
        return


PENDING_TTL = 120.0


def register_pending(person_id: str, zone: str | None):
    """A face attempt matched this person but needs more proof. Codes are only accepted after such an attempt, for the
    door that attempt was at (the client cannot switch doors), so a code alone can never open anything."""
    state.setdefault("pending", {})[person_id] = {"ts": time.time(), "zone": zone}


def pending_for(person_id: str):
    p = state.setdefault("pending", {}).get(person_id)
    if p and time.time() - p["ts"] <= PENDING_TTL:
        return p
    state["pending"].pop(person_id, None)
    return None


def stepup_guard() -> "stepup.AttemptGuard":
    return state.setdefault("stepup_guard", stepup.AttemptGuard(3, 60))


def check_zone(zone: str | None) -> str:
    cfg = state["pipe"].cfg["policy"]
    if zone is None:
        return cfg["default_zone"]
    if zone not in cfg["zones"]:
        raise HTTPException(422, "unknown zone")
    return zone


def kiosk_now():
    cfg = state["pipe"].cfg
    base = policy.now_local(cfg)
    off = state.get("clock_offset")
    return base + off if off is not None else base


def policy_gate(out: dict, person_id: str | None, zone: str | None, extra_ok: bool) -> dict:
    """Context-aware access + offline fail-safe, applied to every ALLOW.

    extra_ok = an additional verification (random challenge / OTP / AWS liveness) passed in this attempt.
    """
    pipe: Pipeline = state["pipe"]
    cfg = pipe.cfg
    offline = state["net"].offline
    out["mode"] = "offline" if offline else "online"
    if out.get("outcome") != fusion.ALLOW:
        return out
    if offline:                                   # an old cache must not be trusted indefinitely
        age_h = (time.time() - (pipe.gallery.last_sync or 0)) / 3600
        if age_h > cfg["offline"]["max_cache_age_h"]:
            out.update(outcome=fusion.DENY, reasons=["offline:cache_stale"])
            return out
    person = pipe.gallery.people.get(person_id) if person_id else None
    v = policy.evaluate(person, zone, kiosk_now(), cfg)
    out["schedule"] = v.public()
    if v.status in policy.DENY:
        out.update(outcome=fusion.DENY, reasons=["schedule:" + v.reason])
    elif v.status == "high_security" and offline:        # no central cross-checks: the riskiest doors stay closed
        out.update(outcome=fusion.DENY, reasons=["schedule:high-security doors are closed while offline"])
    elif v.status != "permit":                    # grace / exception / unknown => needs extra proof
        if extra_ok:
            out["reasons"] = list(out.get("reasons", [])) + ["schedule_exception_verified"]
        else:
            out.update(outcome=fusion.VERIFY, reasons=["schedule:" + v.reason], action="stepup")
    if out["outcome"] == fusion.ALLOW and offline and cfg["offline"]["require_challenge"] and not extra_ok:
        out.update(outcome=fusion.VERIFY, reasons=["offline:challenge_required"], action="stepup")
    return out


def finalize(out: dict, sess: dict, frames) -> dict:
    """Step-up (random challenge), the policy/offline gate, and the lockout policy on top of the raw decision."""
    guard: stepup.AttemptGuard = state["guard"]
    cfg = state["pipe"].cfg
    chal_passed = False
    if sess["challenge"]:
        chal = stepup.check_challenge(frames, sess["challenge"])
        out["challenge"] = chal
        chal_passed = bool(chal["passed"])
        lc, ic = cfg["liveness"], cfg["identity"]
        ident = out.get("identity") or {}
        ident_ok = ident.get("best", 0) >= ic["id_lo"] and not ident.get("error")
        live_ok = out.get("live", 0) >= (lc["live_lo"] + lc["live_hi"]) / 2
        if (out["outcome"] == fusion.VERIFY and chal["passed"] and ident_ok and live_ok
                and not out.get("signals_missing")):
            out.update(outcome=fusion.ALLOW, reasons=["stepup_challenge_passed"])
    person_id = (out.get("identity") or {}).get("best_id")
    out = policy_gate(out, person_id, sess.get("zone"), chal_passed)
    if sess["challenge"] and out["outcome"] != fusion.ALLOW:
        if guard.fail(sess["key"]):
            out.update(outcome=fusion.DENY, reasons=out["reasons"] + ["stepup:locked_out"])
    elif out["outcome"] == fusion.ALLOW:
        guard.reset(sess["key"])
    if out["outcome"] == fusion.VERIFY and person_id:
        ident = out.get("identity") or {}
        if (ident.get("best", 0) >= cfg["identity"]["id_lo"] and not ident.get("error")
                and not any(str(x).startswith("spoof:") for x in out.get("reasons", []))):
            register_pending(person_id, sess.get("zone"))
            out["stepup_person"] = person_id
    return out


class OtpReq(BaseModel):
    person_id: str


@app.post("/api/otp/request")
def otp_request(r: OtpReq):
    if state["net"].offline:
        raise HTTPException(503, "offline: emailed codes are unavailable")
    person = state["pipe"].gallery.people.get(r.person_id)
    if not person:
        raise HTTPException(404, "unknown person")
    if not pending_for(r.person_id):
        raise HTTPException(403, "face check required first")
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
    zone: str | None = None


@app.post("/api/otp/verify")
def otp_verify(r: OtpVerify):
    if state["net"].offline:
        raise HTTPException(503, "offline: emailed codes are unavailable")
    pend = pending_for(r.person_id)
    if not pend:
        raise HTTPException(403, "face check required first")
    g, key = stepup_guard(), "otp:" + r.person_id
    if g.locked(key) > 0:
        raise HTTPException(429, f"locked_out:{int(g.locked(key)) + 1}s")
    ok = state["otp"].verify(r.person_id, r.code)
    g.reset(key) if ok else g.fail(key)
    out = {"outcome": fusion.ALLOW if ok else fusion.DENY, "reasons": ["otp_ok" if ok else "otp_failed"],
           "identity": {"best_id": r.person_id}}
    out = policy_gate(out, r.person_id, pend["zone"], True)             # a code must not bypass the schedule
    if ok:
        state["pending"].pop(r.person_id, None)
    state["audit"].write("decision", r.person_id, out)
    return out


class TotpVerify(BaseModel):
    person_id: str
    code: str


@app.post("/api/totp/verify")
def totp_verify(r: TotpVerify):
    """Authenticator-app code. Needs no network, so it is the offline step-up. Bound to a prior face attempt."""
    person = state["pipe"].gallery.people.get(r.person_id)
    if not person or not person.get("totp"):
        raise HTTPException(409, "no authenticator set up for this person")
    pend = pending_for(r.person_id)
    if not pend:
        raise HTTPException(403, "face check required first")
    g, key = stepup_guard(), "totp:" + r.person_id
    if g.locked(key) > 0:
        raise HTTPException(429, f"locked_out:{int(g.locked(key)) + 1}s")
    last = state.setdefault("totp_last", {})
    step = totp.verify(person["totp"], r.code, last_step=last.get(r.person_id))
    ok = step is not None
    if ok:
        last[r.person_id] = step
        g.reset(key)
    else:
        g.fail(key)
    out = {"outcome": fusion.ALLOW if ok else fusion.DENY, "reasons": ["totp_ok" if ok else "totp_failed"],
           "identity": {"best_id": r.person_id}}
    out = policy_gate(out, r.person_id, pend["zone"], True)
    if ok:
        state["pending"].pop(r.person_id, None)
    state["audit"].write("decision", r.person_id, out)
    return out


@app.post("/api/people/{person_id}/totp", dependencies=[Depends(require_admin)])
def totp_setup(person_id: str):
    """Create or rotate a person's authenticator secret. The secret is shown once, in the response."""
    pipe: Pipeline = state["pipe"]
    if state["net"].offline:
        raise HTTPException(503, "offline: needs the central server")
    person = pipe.gallery.people.get(person_id)
    if not person:
        raise HTTPException(404, "unknown person")
    secret = totp.new_secret()
    pipe.gallery.set_totp(person_id, secret)
    state.setdefault("totp_last", {}).pop(person_id, None)
    state["audit"].write("totp_setup", person_id, {"outcome": "UPDATED"})
    return {"secret": secret, "uri": totp.provisioning_uri(secret, person["name"] + " (" + person_id + ")")}


@app.get("/api/admin/people", dependencies=[Depends(require_admin)])
def admin_people():
    cfg = state["pipe"].cfg["policy"]
    out = []
    for pid, v in state["pipe"].gallery.people.items():
        pol = v.get("policy") or {}
        out.append({"person_id": pid, "name": v["name"], "email": v.get("email"),
                    "role": v.get("role") or cfg["default_role"], "has_totp": bool(v.get("totp")),
                    "zones": pol.get("zones"), "valid_from": pol.get("valid_from"), "valid_to": pol.get("valid_to")})
    return out


RESULTS_DIRS = [Path(__file__).resolve().parent.parent / "results",                     # bundled with a deployment
                Path(__file__).resolve().parent.parent.parent / "eval" / "artifacts"]   # local checkout


@app.get("/api/admin/results", dependencies=[Depends(require_admin)])
def admin_results():
    """Measured results (aggregate numbers only: no images, no face data)."""
    def load(name):
        for d in RESULTS_DIRS:
            p = d / name
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
        return None
    return {"liveness": load("iso_report.json"), "identity": load("identity_report.json")}


@app.get("/api/admin/audit", dependencies=[Depends(require_admin)])
def admin_audit(n: int = 30):
    """Most recent audit records (metadata only: no images, no templates)."""
    path = state["audit"].path
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-max(1, min(n, 200)):]
    out = []
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        out.append({"ts": r.get("ts"), "kind": r.get("kind"), "subject": r.get("subject"), "outcome": r.get("outcome"),
                    "reasons": r.get("reasons"), "mode": "offline" if r.get("offline") else "online",
                    "zone": (r.get("schedule") or {}).get("zone"), "live": r.get("live")})
    return out


@app.get("/api/people")
def people():
    return [{"person_id": k, "name": v["name"], "has_email": bool(v.get("email")),
             "role": v.get("role") or state["pipe"].cfg["policy"]["default_role"]}
            for k, v in state["pipe"].gallery.people.items()]


@app.delete("/api/people/{person_id}", dependencies=[Depends(require_admin)])
def delete_person(person_id: str):
    if state["net"].offline:
        raise HTTPException(503, "offline: needs the central server")
    if person_id not in state["pipe"].gallery.people:
        raise HTTPException(404, "unknown person")
    state["pipe"].gallery.delete(person_id)
    if state["pipe"].aws:
        state["pipe"].aws.delete(person_id)
    state["audit"].write("delete_person", person_id, {"outcome": "DELETED"})
    return {"deleted": person_id}


# ---------------- context-aware policy, offline mode and demo controls ----------------
@app.get("/api/policy")
def policy_info():
    pol = state["pipe"].cfg["policy"]
    roles = {k: {"windows": policy.describe(v.get("windows", [])), "zones": v.get("zones", []),
                 "exception": bool(v.get("exception"))} for k, v in pol["roles"].items()}
    return {"zones": pol["zones"], "high_security_zones": pol.get("high_security_zones", policy.HIGH_DEFAULT),
            "default_zone": pol["default_zone"], "default_role": pol["default_role"],
            "grace_minutes": pol["grace_minutes"], "roles": roles}


@app.post("/api/admin/check", dependencies=[Depends(require_admin)])
def admin_check():
    return {"ok": True}


@app.get("/api/audit/verify")
def audit_verify():
    return {**state["audit"].verify_chain(), "pending_sync": state["audit"].pending}


@app.get("/api/status")
def status():
    pipe: Pipeline = state["pipe"]
    net: Connectivity = state["net"]
    audit: AuditLog = state["audit"]
    now = kiosk_now()
    last = pipe.gallery.last_sync
    return {
        "mode": net.mode, "simulated": net.simulated, "central_reachable": net.reachable,
        "pending_sync": audit.pending, "last_flush": audit.last_flush, "last_flush_count": audit.last_flush_count,
        "cache_age_h": None if last is None else round((time.time() - last) / 3600, 2),
        "clock": {"now": now.strftime("%a %d %b %H:%M"), "demo": state.get("clock_offset") is not None},
        "demo_controls": bool(pipe.cfg["policy"].get("allow_demo_clock")),
        "admin_protected": bool(ADMIN_CODE),
    }


class OfflineReq(BaseModel):
    simulate: bool


@app.post("/api/offline", dependencies=[Depends(require_admin)])
def set_offline(r: OfflineReq):
    if not state["pipe"].cfg["policy"].get("allow_demo_clock"):
        raise HTTPException(403, "demo controls disabled")
    state["net"].set_simulated(r.simulate)
    state["audit"].write("mode_change", "kiosk", {"outcome": "OFFLINE" if r.simulate else "ONLINE"})
    return status()


class ClockReq(BaseModel):
    preset: str = "live"


def _next(base: dt.datetime, weekday: int, hh: int, mm: int) -> dt.datetime:
    d = base + dt.timedelta(days=(weekday - base.weekday()) % 7)
    t = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return t if t > base else t + dt.timedelta(days=7)


@app.post("/api/demo/clock", dependencies=[Depends(require_admin)])
def demo_clock(r: ClockReq):
    cfg = state["pipe"].cfg
    if not cfg["policy"].get("allow_demo_clock"):
        raise HTTPException(403, "demo controls disabled")
    real = policy.now_local(cfg)
    presets = {
        "weekday_day": lambda: _next(real, 0, 10, 0),      # next Monday 10:00
        "weekday_grace": lambda: _next(real, 0, 20, 10),   # next Monday 20:10 (10 min after student hours)
        "weekday_night": lambda: _next(real, 0, 23, 0),    # next Monday 23:00
        "weekend": lambda: _next(real, 5, 11, 0),          # next Saturday 11:00
    }
    if r.preset == "live":
        state["clock_offset"] = None
    elif r.preset in presets:
        state["clock_offset"] = presets[r.preset]() - real
    else:
        raise HTTPException(422, "unknown preset")
    return status()


class PolicyReq(BaseModel):
    role: str | None = None
    zones: list[str] | None = None
    valid_from: str | None = None
    valid_to: str | None = None


@app.put("/api/people/{person_id}/policy", dependencies=[Depends(require_admin)])
def set_person_policy(person_id: str, r: PolicyReq):
    pipe: Pipeline = state["pipe"]
    if state["net"].offline:
        raise HTTPException(503, "offline: needs the central server")
    if person_id not in pipe.gallery.people:
        raise HTTPException(404, "unknown person")
    pol = pipe.cfg["policy"]
    if r.role is not None and r.role not in pol["roles"]:
        raise HTTPException(422, "unknown role")
    bad = [z for z in (r.zones or []) if z != "*" and z not in pol["zones"]]
    if bad:
        raise HTTPException(422, "unknown zone: " + ",".join(bad))
    over = {k: v for k, v in {"zones": r.zones, "valid_from": r.valid_from, "valid_to": r.valid_to}.items() if v}
    pipe.gallery.set_policy(person_id, r.role, over or None)
    state["audit"].write("policy_change", person_id, {"outcome": "UPDATED"})
    return {"ok": True}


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
    zone: str | None = None


@app.post("/api/liveness/session")
def lv_session(r: LvStart):
    pipe: Pipeline = state["pipe"]
    if state["net"].offline:
        raise HTTPException(503, "offline: AWS liveness is unavailable")
    zone = check_zone(r.zone)
    key = r.claimed_id or r.client_id
    wait = state["guard"].locked(key)
    if wait > 0:
        raise HTTPException(429, f"locked_out:{int(wait) + 1}s")
    if not (pipe.aws and pipe.aws.available):
        raise HTTPException(503, "aws unavailable")
    try:
        sid = pipe.aws.rk.create_face_liveness_session(Settings={"AuditImagesLimit": 1})["SessionId"]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "aws_session_failed:" + (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__))
    now = time.time()
    lv = state.setdefault("lv", {})
    for k in [k for k, v in lv.items() if now - v["created"] > LV_TTL]:
        lv.pop(k, None)
    lv[sid] = dict(created=now, claimed_id=r.claimed_id, key=key, used=False, zone=zone)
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
        return {"outcome": fusion.VERIFY, "reasons": ["aws_error:" + (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__)],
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
    out = policy_gate(out, ident["best_id"], sess.get("zone"), True)      # schedule applies here too
    state["audit"].write("decision", ident["best_id"], out)
    return out


# ---------------- static kiosk UI (production build served by the same origin) ----------------
from pathlib import Path as _Path  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

_DIST = _Path(__file__).resolve().parent.parent / "static"
if _DIST.exists():
    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="ui")
