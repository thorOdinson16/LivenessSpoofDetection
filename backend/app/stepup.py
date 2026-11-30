"""Step-up verification: random active challenge + OTP fallback + attempt lockout."""
import hashlib
import secrets
import threading
import time
import numpy as np

from .signals.motion import count_blinks, eye_ratio

ACTIONS = ["turn_left", "turn_right", "blink_twice"]
# raw (unmirrored) camera: the user's LEFT => nose moves to image-RIGHT => yaw > 0


def mask_email(email: str) -> str:
    name, _, dom = email.partition("@")
    return f"{name[:1]}{'*' * max(len(name) - 1, 2)}@{dom}"


def new_challenge(n=2) -> list[str]:
    pool = ACTIONS[:]
    secrets.SystemRandom().shuffle(pool)
    return pool[:n]


def _yaws(frames):
    out = []
    for f in frames:
        if f.kps is not None:
            le, re, nose = f.kps[0], f.kps[1], f.kps[2]
            out.append(float((nose[0] - (le[0] + re[0]) / 2) / (np.linalg.norm(re - le) + 1e-9)))
    return out


def check_challenge(frames, challenge: list[str]) -> dict:
    """Actions must be performed IN ORDER: split the burst into len(challenge) segments."""
    frames = [f for f in frames if f.lm106 is not None]
    if len(frames) < 6:
        return {"passed": False, "reason": "too_few_frames"}
    segs = np.array_split(np.arange(len(frames)), len(challenge))
    detail = []
    ok = True
    for action, idx in zip(challenge, segs):
        seg = [frames[i] for i in idx]
        if action in ("turn_left", "turn_right"):
            y = _yaws(seg)
            base = _yaws(frames[:2]) or [0.0]
            peak = (max(y) - np.mean(base)) if action == "turn_left" else (np.mean(base) - min(y))
            done = peak > 0.20
            detail.append((action, round(float(peak), 3), done))
        else:
            n = count_blinks([eye_ratio(f.lm106) for f in seg])
            done = n >= 2
            detail.append((action, n, done))
        ok &= done
    return {"passed": bool(ok), "detail": detail}


class OtpProvider:
    """Local OTP provider (prints/returns the code). Swap for SES/SNS on AWS."""

    def __init__(self):
        self.codes: dict[str, tuple[str, float, int]] = {}

    def issue(self, key: str) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        self.codes[key] = (hashlib.sha256(code.encode()).hexdigest(), time.time() + 300, 0)
        return code

    def verify(self, key: str, code: str) -> bool:
        h, exp, tries = self.codes.get(key, ("", 0, 0))
        if not h or time.time() > exp or tries >= 3:
            return False
        ok = secrets.compare_digest(h, hashlib.sha256(code.encode()).hexdigest())
        self.codes[key] = (h, exp, tries + 1)
        if ok:
            self.codes.pop(key, None)
        return ok


class AttemptGuard:
    """Counts failures per key and locks a key out for `lockout_s` after `max_attempts`. Thread-safe."""

    def __init__(self, max_attempts=3, lockout_s=60):
        self.max, self.lockout = max_attempts, lockout_s
        self.fails: dict[str, int] = {}
        self.locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def locked(self, key: str) -> float:
        with self._lock:
            return max(0.0, self.locked_until.get(key, 0) - time.time())

    def fail(self, key: str) -> bool:
        with self._lock:
            now = time.time()
            for k in [k for k, t in self.locked_until.items() if t < now]:     # keep memory bounded
                self.locked_until.pop(k, None)
            self.fails[key] = self.fails.get(key, 0) + 1
            if self.fails[key] >= self.max:
                self.locked_until[key] = now + self.lockout
                self.fails[key] = 0
                return True
            return False

    def reset(self, key: str):
        with self._lock:
            self.fails.pop(key, None)
