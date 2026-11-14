"""Authenticator-app codes (RFC 6238 TOTP, HMAC-SHA1, 6 digits, 30 s step), standard library only.

Works with no network: the code is computed from a shared secret and the clock. Approach (authenticator step-up that
still works offline) adapted from a teammate's kiosk implementation; the implementation is independent.
"""
import base64
import hmac
import secrets
import struct
import time
import urllib.parse
from hashlib import sha1

STEP = 30
DIGITS = 6


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, counter: int, digits: int = DIGITS) -> str:
    mac = hmac.new(_key(secret), struct.pack(">Q", counter), sha1).digest()
    off = mac[-1] & 0x0F
    n = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(n).zfill(digits)


def verify(secret: str, code: str, now: float | None = None, window: int = 1, last_step: int | None = None):
    """Return the matched time step, or None. Accepts +/- `window` steps of clock skew and refuses any step that is
    not newer than `last_step` (so a code cannot be used twice, even if someone watched it being typed)."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = int((time.time() if now is None else now) // STEP)
    for s in range(step - window, step + window + 1):
        if last_step is not None and s <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, s), code):
            return s
    return None


def provisioning_uri(secret: str, account: str, issuer: str = "HID Liveness Kiosk") -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    q = urllib.parse.urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": STEP})
    return f"otpauth://totp/{label}?{q}"
