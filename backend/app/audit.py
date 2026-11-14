"""Append-only JSONL audit log (swap for DynamoDB on AWS). Stores scores and outcomes, not images."""
import json
import threading
import time

from .config import DATA_DIR


class AuditLog:
    def __init__(self, store=None):
        self.store = store
        self.path = DATA_DIR / "audit.jsonl"
        self._lock = threading.Lock()

    def write(self, kind: str, subject: str, payload: dict):
        keep = {k: payload.get(k) for k in ("outcome", "reasons", "live", "decision_ms", "server_total_ms",
                                            "signals", "identity", "challenge", "timings")}
        rec = {"ts": time.time(), "kind": kind, "subject": subject, **keep}
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=float) + "\n")
        if self.store:
            self.store.audit(rec)
