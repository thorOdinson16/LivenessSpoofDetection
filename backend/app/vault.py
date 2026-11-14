"""Encryption at rest for face templates (AES-128-CBC + HMAC-SHA256 via Fernet).

Idea and key-handling approach adapted from a teammate's kiosk implementation (their `vault.py`).

What is encrypted: the face template vectors, in the local gallery cache AND in the central DynamoDB item.
What is not: names, emails, roles, policy overrides and the audit log (no biometrics; the audit log has a hash chain).
The kiosk never stores camera images.

Where the key comes from (a copy of data/ or of the DynamoDB table alone is then unreadable):
  LIVENESS_DATA_KEY set    the key itself. Set the SAME value on every node that shares the central gallery
                      (your .env locally, the EC2 service environment in the cloud).
  Windows, not set    key sealed with Windows DPAPI in data/keys: only this Windows account on this machine
                      can unseal it. (Such a key is local only, so it cannot read a shared central gallery.)
  otherwise           key file in data/keys with mode 600 and a warning.

Values written before encryption existed are read as-is and re-encrypted on the next save.
"""
import logging
import os
import sys

from cryptography.fernet import Fernet, InvalidToken

from .config import DATA_DIR

log = logging.getLogger("liveness.vault")
PREFIX = "gAAAAA"                # every Fernet token starts like this
KEY_DIR = DATA_DIR / "keys"
_f: Fernet | None = None


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes):
        buf = ctypes.create_string_buffer(b, len(b))
        return Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    inp, _k1 = blob(data)
    ent, _k2 = blob(b"hid-liveness data key")
    out = Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise OSError("DPAPI failed: the key belongs to another Windows account or machine")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _load_key() -> bytes:
    env = os.environ.get("LIVENESS_DATA_KEY", "").strip()
    if env:
        return env.encode()
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        f = KEY_DIR / "data-key.dpapi"
        if f.exists():
            return _dpapi(f.read_bytes(), protect=False)
        key = Fernet.generate_key()
        f.write_bytes(_dpapi(key, protect=True))
        return key
    f = KEY_DIR / "data-key"
    if not f.exists():
        f.write_bytes(Fernet.generate_key())
        os.chmod(f, 0o600)
    log.warning("LIVENESS_DATA_KEY not set: data key kept on the same disk as the data")
    return f.read_bytes().strip()


def _fernet() -> Fernet:
    global _f
    if _f is None:
        _f = Fernet(_load_key())
    return _f


def is_token(s) -> bool:
    return isinstance(s, str) and s.startswith(PREFIX)


def enc_str(s: str) -> str:
    return _fernet().encrypt(s.encode()).decode()


def dec_str(s: str) -> str:
    """Decrypt; plaintext written before encryption was added passes through unchanged. Raises on a wrong key."""
    if not is_token(s):
        return s
    try:
        return _fernet().decrypt(s.encode()).decode()
    except InvalidToken:
        raise ValueError("data key does not match the encrypted data") from None
