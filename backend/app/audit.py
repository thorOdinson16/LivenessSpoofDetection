"""Audit trail: tamper-evident local journal + durable central copy with an offline outbox.

Records hold decision METADATA only (outcome, reasons, scores, timings): never images or face templates.
Each record commits to the previous one (SHA-256 hash chain), so an edited record fails its hash and a removed
one leaves a gap. While central is unreachable, records are queued in `outbox.jsonl` and pushed automatically on
reconnect; each record has a unique id used as the central write key, so retries never create duplicates.
(The hash-chain idea is adapted from a teammate's kiosk implementation.)

Cutting records off the END leaves no gap, so the latest seq/hash is also kept in `audit.head`: a log that does not
end at its head is reported as truncated. Both files live on the same disk, so someone who can rewrite both (and
recompute the chain) is not detected locally; the central copy in DynamoDB is the independent record for that case.
"""
import hashlib
import json
import threading
import time
import uuid

from .config import DATA_DIR

KEEP = ("outcome", "reasons", "live", "decision_ms", "server_total_ms", "signals", "identity", "challenge",
        "timings", "schedule", "mode")
GENESIS = "0" * 64


def record_hash(rec: dict) -> str:
    body = json.dumps({k: v for k, v in rec.items() if k != "hash"}, sort_keys=True, separators=(",", ":"), default=float)
    return hashlib.sha256(body.encode()).hexdigest()


class AuditLog:
    def __init__(self, store=None, is_offline=lambda: False, directory=None):
        self.store = store
        self.is_offline = is_offline
        base = directory or DATA_DIR
        self.path = base / "audit.jsonl"
        self.outbox_path = base / "outbox.jsonl"
        self.head_path = base / "audit.head"
        self._lock = threading.Lock()
        self.outbox: list[dict] = []
        self.last_flush: float | None = None
        self.last_flush_count = 0
        self.seq, self.last_hash = self._recover()
        if self.outbox_path.exists():
            for line in self.outbox_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.outbox.append(json.loads(line))

    def _recover(self):
        """Continue the existing chain after a restart."""
        seq, last = 0, GENESIS
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if "hash" in r:
                        seq, last = int(r.get("seq", seq + 1)), r["hash"]
        return seq, last

    @property
    def pending(self) -> int:
        """Records waiting for the central copy. Without one nothing is waiting; any left over from an earlier central
        setup stay on disk and are sent if it is switched on again."""
        return len(self.outbox) if self.store else 0

    def write(self, kind: str, subject: str, payload: dict):
        offline = bool(self.is_offline())
        rec = {"id": uuid.uuid4().hex, "ts": time.time(), "kind": kind, "subject": subject, "offline": offline,
               **{k: payload.get(k) for k in KEEP}}
        with self._lock:
            self.seq += 1
            rec["seq"], rec["prev_hash"] = self.seq, self.last_hash
            rec["hash"] = record_hash(rec)
            self.last_hash = rec["hash"]
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=float) + "\n")
            tmp = self.head_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": self.seq, "hash": self.last_hash}), encoding="utf-8")
            tmp.replace(self.head_path)
        if not self.store:
            return
        if offline:
            self._enqueue(rec)
        else:
            threading.Thread(target=self._push_or_queue, args=(rec,), daemon=True).start()

    def verify_chain(self) -> dict:
        """Recompute the whole chain. Edited record => hash mismatch; removed record => gap."""
        with self._lock:
            lines = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
            try:
                head = json.loads(self.head_path.read_text(encoding="utf-8")) if self.head_path.exists() else None
            except ValueError:
                head = {"seq": -1, "hash": "unreadable"}
        prev, n, legacy, bad, gaps, last_seq = GENESIS, 0, 0, 0, 0, 0
        for line in lines:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if "hash" not in r:
                legacy += 1                      # written before the chain existed
                continue
            n += 1
            if r["hash"] != record_hash(r):
                bad += 1
            if r.get("prev_hash") != prev:
                gaps += 1
            prev, last_seq = r["hash"], int(r.get("seq", last_seq + 1))
        # head file written with every record: a log that no longer ends there lost its newest records
        truncated = head is not None and (head.get("seq") != last_seq or head.get("hash") != prev)
        return {"records": n, "legacy_unchained": legacy, "tampered": bad, "gaps": gaps, "truncated": truncated,
                "intact": bad == 0 and gaps == 0 and not truncated, "head": prev[:12]}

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
