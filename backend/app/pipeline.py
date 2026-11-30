"""Decision pipeline. Transport-agnostic so the WebSocket server and eval.py share it."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait

import cv2
import numpy as np

from . import fusion, quality
from .config import aws_enabled, load_thresholds
from .face_engine import FaceEngine
from .identity import Gallery
from .signals.antispoof import AntiSpoof
from .signals.device import DeviceFinder
from .signals.moire import Moire
from .signals.motion import Motion
from .signals.planarity import Planarity
from .types import Frame, Signal

log = logging.getLogger("liveness.pipeline")


def aws_providers():
    """The AWS classes, imported only when AWS is on, so boto3 is not needed otherwise."""
    try:
        from .providers.aws_identity import AwsIdentity
        from .providers.aws_store import AwsStore
    except ImportError as e:
        raise RuntimeError("AWS is on but its packages are missing: pip install -r backend/requirements-aws.txt "
                           "(or set LIVENESS_AWS=0)") from e
    return AwsStore, AwsIdentity


class Pipeline:
    def __init__(self, cfg: dict | None = None, gallery: Gallery | None = None):
        self.cfg = cfg or load_thresholds()
        self.engine = FaceEngine()
        self.antispoof, self.device = AntiSpoof(), DeviceFinder()
        self.moire, self.motion, self.planar = Moire(), Motion(), Planarity()
        self.use_aws = aws_enabled() and self.cfg.get("aws", {}).get("enabled", True)
        store_cls, identity_cls = aws_providers() if self.use_aws else (None, None)
        if not self.use_aws:
            log.info("AWS is off: running standalone (set LIVENESS_AWS=1 to use it)")
        self.store = store_cls() if self.use_aws and gallery is None else None
        self.gallery = gallery or Gallery(store=self.store)
        self.aws = identity_cls() if self.use_aws else None
        self.pool = ThreadPoolExecutor(max_workers=6)
        self.ready = False
        self.is_offline = lambda: False          # set by the API layer (connectivity monitor)

    def effective_cfg(self) -> dict:
        """Stricter thresholds while OFFLINE (no central cross-checks available)."""
        if not self.is_offline():
            return self.cfg
        import copy
        c = copy.deepcopy(self.cfg)
        o = self.cfg.get("offline", {})
        c["identity"]["id_hi"] += o.get("id_hi_bonus", 0.10)
        c["liveness"]["live_hi"] = min(0.99, c["liveness"]["live_hi"] + o.get("live_hi_bonus", 0.10))
        return c

    def warmup(self):
        dummy = np.random.randint(0, 255, (480, 640, 3), np.uint8)
        f = Frame(dummy, 0.0)
        self.engine.analyse(f)
        if self.device.available:
            for _ in range(2):
                self.device.model.predict(dummy, imgsz=320, verbose=False, device=self.device.dev)
        self.ready = True

    # -- per frame (called as frames stream in, overlapping capture) --
    def decode(self, jpeg: bytes, ts: float) -> Frame | None:
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        m = self.cfg["frame_max_side"]
        h, w = img.shape[:2]
        if max(h, w) > m:
            s = m / max(h, w)
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        return Frame(img, ts)

    def analyse_frame(self, fr: Frame) -> Frame:
        self.engine.analyse(fr)
        return quality.assess(fr, self.cfg)

    # -- whole burst --
    def decide(self, frames: list[Frame], claimed_id: str | None = None, analysed: bool = False,
               aws_future=None) -> dict:
        t0 = time.perf_counter()
        timings: dict[str, float] = {}
        try:
            return self._decide(frames, claimed_id, analysed, t0, timings, aws_future)
        except Exception as e:  # fail safe: never ALLOW on error
            log.exception("decision error")
            return dict(outcome=fusion.VERIFY, reasons=[f"internal_error:{type(e).__name__}"], action="recapture",
                        decision_ms=(time.perf_counter() - t0) * 1000, timings=timings)

    def _decide(self, frames, claimed_id, analysed, t0, timings, aws_future=None):
        cfg = self.cfg
        if len(frames) < cfg["min_frames"] or len(frames) > cfg["max_frames"]:
            return dict(outcome=fusion.DENY, reasons=["session:bad_frame_count"], decision_ms=0.0)
        ts = [f.ts for f in frames]
        if any(b <= a for a, b in zip(ts, ts[1:])):          # time going backwards = tampering
            return dict(outcome=fusion.DENY, reasons=["session:bad_timestamps"], decision_ms=0.0)
        if (ts[-1] - ts[0]) > cfg["max_ts_window_s"]:        # slow device/network is not an attack: retry
            return dict(outcome=fusion.VERIFY, reasons=["session:slow_capture"], action="recapture", decision_ms=0.0)

        if not analysed:
            for f in frames:
                self.analyse_frame(f)
        timings["analyse_ms"] = (time.perf_counter() - t0) * 1000

        # injected / frozen input: a real sensor never yields (near-)identical consecutive frames
        grays = [cv2.cvtColor(cv2.resize(f.image, (96, 96)), cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames]
        diffs = [float(np.abs(a - b).mean()) for a, b in zip(grays, grays[1:])]
        timings["min_frame_diff"] = min(diffs)
        if fusion.is_frozen(diffs, cfg):
            return dict(outcome=fusion.DENY, reasons=["spoof:frozen_or_injected_frames"],
                        decision_ms=(time.perf_counter() - t0) * 1000, timings=timings)

        good = [f for f in frames if f.good]
        if len(good) < cfg["quality"]["min_good_frames"]:
            counts: dict[str, int] = {}
            for f in frames:
                for r in f.quality.get("reasons", []):
                    counts[r] = counts.get(r, 0) + 1
            top = sorted(counts, key=counts.get, reverse=True)[:2] or ["unusable_frames"]
            out = fusion.decide({}, None, False, top, cfg)
            out.update(decision_ms=(time.perf_counter() - t0) * 1000, timings=timings, good_frames=len(good))
            return out

        # liveness signals in parallel, with the remaining time budget as deadline
        remaining = cfg["deadline_s"] - (time.perf_counter() - t0)
        jobs = {
            "antispoof": self.pool.submit(self.antispoof.run, good),
            "device": self.pool.submit(self.device.run, good),
            "planar": self.pool.submit(self.planar.run, good),
            "moire": self.pool.submit(self.moire.run, good),
            "motion": self.pool.submit(self.motion.run, good),
        }
        sharp = sorted(good, key=lambda f: f.quality.get("blur", 0), reverse=True)[:3]
        id_job = self.pool.submit(lambda: [self.engine.embed(f) for f in sharp])
        use_aws = self.aws and self.aws.available and not self.is_offline()
        aws_job = aws_future if aws_future is not None else (
            self.pool.submit(self.aws.search, sharp[0].image) if use_aws else None)
        wait(list(jobs.values()) + [id_job], timeout=max(remaining, 0.05))        # the local checks are required
        if aws_job is not None and not aws_job.done():
            # Rekognition is only a second opinion: never let a slow network hold the decision hostage.
            grace = float(self.cfg.get("aws", {}).get("grace_s", 0.35))
            left = self.cfg["deadline_s"] - (time.perf_counter() - t0)
            wait([aws_job], timeout=max(0.0, min(grace, left)))

        signals: dict[str, Signal] = {}
        for name, j in jobs.items():
            if j.done() and not j.exception():
                signals[name] = j.result()
                timings[name + "_ms"] = signals[name].ms
            else:
                signals[name] = Signal(name, None, detail={"error": "timeout" if not j.done() else str(j.exception())})
        ident = None
        if id_job.done() and not id_job.exception():
            embs = [e for e in id_job.result() if e is not None]
            if embs:
                ident = self.gallery.match(embs, claimed_id)
        if ident is not None and aws_job is not None:
            ident["aws"] = aws_job.result() if aws_job.done() and not aws_job.exception() else {"error": "timeout"}
            ident["aws"]["person_indexed"] = ident.get("best_id") in self.aws.indexed
        out = fusion.decide(signals, ident, True, [], self.effective_cfg())
        out.update(
            signals={n: dict(score=s.score, hard=s.hard_spoof, **s.detail) for n, s in signals.items()},
            identity=None if ident is None else {k: v for k, v in ident.items()},
            good_frames=len(good), decision_ms=(time.perf_counter() - t0) * 1000, timings=timings,
        )
        return out
