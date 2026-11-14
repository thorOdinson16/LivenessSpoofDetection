"""Audit trail: local append-only journal + durable central copy with an offline outbox.

Records hold decision METADATA only (outcome, reasons, scores, timings): never images or face templates.
While central is unreachable, records are queued in `outbox.jsonl` and pushed automatically on reconnect.
Each record has a unique id, and the central write is keyed by it, so retries never create duplicates.
"""
import json
import threading
import time
import uuid

from .config import DATA_DIR

KEEP = ("outcome", "reasons", "live", "decision_ms", "server_total_ms", "signals", "identity", "challenge",
        "timings", "schedule", "mode")


class AuditLog:
    def __init__(self, store=None, is_offline=lambda: False, directory=None):
        self.store = store
        self.is_offline = is_offline
        base = directory or DATA_DIR
        self.path = base / "audit.jsonl"
        self.outbox_path = base / "outbox.jsonl"
        self._lock = threading.Lock()
        self.outbox: list[dict] = []
        self.last_flush: float | None = None
        self.last_flush_count = 0
        if self.outbox_path.exists():
            for line in self.outbox_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.outbox.append(json.loads(line))

    @property
    def pending(self) -> int:
        return len(self.outbox)

    def write(self, kind: str, subject: str, payload: dict):
        offline = bool(self.is_offline())
        rec = {"id": uuid.uuid4().hex, "ts": time.time(), "kind": kind, "subject": subject, "offline": offline,
               **{k: payload.get(k) for k in KEEP}}
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=float) + "\n")
        if not self.store:
            return
        if offline:
            self._enqueue(rec)
        else:
            threading.Thread(target=self._push_or_queue, args=(rec,), daemon=True).start()

    def _push_or_queue(self, rec):
        if not self.store.put_audit(rec):
            self._enqueue(rec)

    def _enqueue(self, rec):
        with self._lock:
            self.outbox.append(rec)
            self._persist()

    def _persist(self):
        tmp = self.outbox_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, default=float) + "\n" for r in self.outbox), encoding="utf-8")
        tmp.replace(self.outbox_path)

    def flush(self) -> int:
        """Push queued records to central. Returns how many were synced."""
        if not self.store or self.is_offline():
            return 0
        with self._lock:
            batch = list(self.outbox)
        done = []
        for rec in batch:
            if self.store.put_audit(rec):
                done.append(rec["id"])
            else:
                break                                   # still unreachable: keep order, retry later
        if done:
            with self._lock:
                self.outbox = [r for r in self.outbox if r["id"] not in set(done)]
                self._persist()
            self.last_flush, self.last_flush_count = time.time(), len(done)
        return len(done)
