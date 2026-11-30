"""ArcFace identity: enrolment gallery + 1:1 / 1:N matching. Face templates are encrypted at rest (see vault.py)."""
import json
import logging
import threading
import time
from pathlib import Path
import numpy as np
from . import vault
from .config import DATA_DIR

log = logging.getLogger("liveness.gallery")


def _norm(v):
    return v / (np.linalg.norm(v) + 1e-9)


def _templates(d: dict) -> list:
    """Encrypted payload (new) or plaintext list (written before encryption existed)."""
    raw = json.loads(vault.dec_str(d["templates_enc"])) if "templates_enc" in d else d["templates"]
    return [np.array(t, np.float32) for t in raw]


def _person(d: dict) -> dict:
    secret = vault.dec_str(d["totp_enc"]) if d.get("totp_enc") else d.get("totp")
    return {"name": d["name"], "email": d.get("email"), "role": d.get("role"), "policy": d.get("policy"),
            "totp": secret, "templates": _templates(d)}


class Gallery:
    """Enrolled people. The local JSON file is the offline cache; DynamoDB is the durable central copy.

    Every local change (enrol, policy, authenticator, delete) is written to central synchronously. A change central has
    not confirmed is kept in `<gallery>.pending.json` and retried on every sync; until it is confirmed, central can
    neither overwrite it nor undo it (so a failed delete or revocation can never be silently reversed).
    """

    def __init__(self, path: Path | None = None, store=None):
        self.store = store
        self.path = path or (DATA_DIR / "gallery.json")
        self.pending_path = self.path.with_name(self.path.stem + ".pending.json")
        self._lock = threading.RLock()
        self.people: dict[str, dict] = {}
        self.last_sync: float | None = None          # when the cache last matched central
        self.pending: dict[str, str] = {}            # person_id -> "put" | "delete" not yet confirmed by central
        if self.pending_path.exists():
            try:
                self.pending = json.loads(self.pending_path.read_text(encoding="utf-8"))
            except ValueError:
                log.error("unreadable %s: ignoring", self.pending_path.name)
        raw = {}
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for pid, d in raw.items():
                try:
                    self.people[pid] = _person(d)
                except Exception as e:  # noqa: BLE001  wrong key: that person cannot be recognised (fails safe)
                    log.error("cannot read templates for %s: %s", pid, e)
            self.last_sync = self.path.stat().st_mtime
        legacy = any("templates" in d for d in raw.values())
        if store is not None and store.available:
            self.sync_from_store(first=True, local_count=len(raw))
        if legacy and self.people:
            self.save()                  # re-write the local cache encrypted
            log.info("migrated %d local template set(s) to encrypted storage", len(self.people))

    @property
    def standalone(self) -> bool:
        """No central copy (AWS is off): this gallery is the master, not a cache."""
        return self.store is None

    # ---- central writes ----
    def _send(self, pid: str, op: str) -> bool:
        if op == "delete":
            return bool(self.store.delete_person(pid))
        d = self.people.get(pid)
        if d is None:
            return True
        return bool(self.store.save_person(pid, d["name"], d["templates"], d.get("email"), d.get("role"),
                                           d.get("policy"), d.get("totp")))

    def _commit(self, pid: str, op: str) -> bool:
        """Record a local change and write it to central; keep it pending if central did not confirm. Returns synced."""
        self.pending[pid] = op
        if self.store is None:
            # Standalone: nothing to confirm now. The change is still journalled, so that a central copy switched on
            # (again) later receives it instead of undoing it: a delete or revocation made without AWS must stick.
            self._save_pending()
            return True
        if self._send(pid, op):
            self.pending.pop(pid, None)
        else:
            log.warning("central did not confirm %s of %s: will retry", op, pid)
        self._save_pending()
        return pid not in self.pending

    def _retry_pending(self):
        if not self.pending:
            return
        for pid, op in list(self.pending.items()):
            if self._send(pid, op):
                self.pending.pop(pid, None)
        self._save_pending()

    def _save_pending(self):
        tmp = self.pending_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.pending), encoding="utf-8")
        tmp.replace(self.pending_path)

    def sync_from_store(self, first: bool = False, local_count: int = -1) -> bool:
        """Push unconfirmed local changes, then merge the central copy. Central wins, except over a local change it
        has not confirmed yet; someone missing centrally is revoked here (unless central is brand new and empty)."""
        if self.store is None or not self.store.available:
            return False
        with self._lock:
            self._retry_pending()
        try:
            remote = self.store.load_people()
        except Exception:  # noqa: BLE001
            return False
        if remote is None:           # fetch failed or incomplete: keep the cache untouched (never treat as "empty")
            return False
        with self._lock:
            before = set(self.people)
            for pid, d in remote.items():
                if pid in self.pending:
                    continue                             # our change is newer than central's copy
                try:
                    self.people[pid] = _person(d)
                except Exception as e:  # noqa: BLE001
                    log.error("cannot read central templates for %s: %s", pid, e)
            for pid in getattr(self.store, "plain_remote", []):    # central copy was plaintext: re-push encrypted
                if pid in self.people:
                    self._commit(pid, "put")
            local_only = [p for p in self.people if p not in remote and p not in self.pending]
            if first and not remote:
                for pid in local_only:                   # brand-new central: seed it from this node
                    self._commit(pid, "put")
            elif local_only:                             # central is authoritative: deleted there => revoked here
                for pid in local_only:
                    self.people.pop(pid, None)
                log.info("revoked %d person(s) no longer in the central gallery: %s", len(local_only), local_only)
            if set(self.people) != before or len(self.people) != local_count or not first:
                self.save()
            self.last_sync = time.time()
        return True

    def save(self):
        raw = {pid: {"name": d["name"], "email": d.get("email"), "role": d.get("role"), "policy": d.get("policy"),
                     "templates_enc": vault.enc_str(json.dumps([t.tolist() for t in d["templates"]])),
                     **({"totp_enc": vault.enc_str(d["totp"])} if d.get("totp") else {})}
               for pid, d in self.people.items()}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        tmp.replace(self.path)       # atomic

    def enroll(self, pid: str, name: str, embeddings: list[np.ndarray], email: str | None = None,
               role: str | None = None, policy: dict | None = None) -> bool:
        """Returns True once central has it too (False = saved locally, central write pending)."""
        embs = [_norm(e) for e in embeddings]
        if len(embs) < 3:
            raise ValueError("need at least 3 face embeddings to enrol")
        mean = _norm(np.mean(embs, axis=0))
        with self._lock:
            self.people[pid] = {"name": name, "email": email, "role": role, "policy": policy, "totp": None,
                                "templates": [mean] + embs[:7]}
            self.save()
            return self._commit(pid, "put")

    def set_policy(self, pid: str, role: str | None, policy: dict | None) -> bool:
        with self._lock:
            p = self.people[pid]
            p["role"], p["policy"] = role, policy
            self.save()
            return self._commit(pid, "put")

    def set_totp(self, pid: str, secret: str | None) -> bool:
        with self._lock:
            self.people[pid]["totp"] = secret
            self.save()
            return self._commit(pid, "put")

    def delete(self, pid) -> bool:
        with self._lock:
            self.people.pop(pid, None)
            self.save()
            return self._commit(pid, "delete")

    def snapshot(self) -> dict[str, dict]:
        """A consistent copy of the people map, safe to iterate while a sync runs in another thread."""
        with self._lock:
            return dict(self.people)

    @staticmethod
    def _score(probe_embs, person: dict) -> float:
        probe = _norm(np.mean(probe_embs, axis=0))
        return float(np.dot(probe, person["templates"][0]))

    def match(self, probe_embs: list[np.ndarray], claimed_id: str | None = None) -> dict:
        probe_embs = [_norm(e) for e in probe_embs]
        people = self.snapshot()                 # a sync may add/remove people concurrently
        # same face in every frame?
        mean = _norm(np.mean(probe_embs, axis=0))
        consistency = float(min(np.dot(e, mean) for e in probe_embs))
        out = {"consistency": consistency, "best_id": None, "best": 0.0, "second": 0.0, "mode": "1:1" if claimed_id else "1:N"}
        if not people:
            out["error"] = "empty_gallery"
            return out
        if claimed_id:
            if claimed_id not in people:
                out["error"] = "unknown_claim"
                return out
            out.update(best_id=claimed_id, best=self._score(probe_embs, people[claimed_id]))
            # best other person: fusion requires the claimed person to beat everyone else by the margin
            others = [self._score(probe_embs, d) for p, d in people.items() if p != claimed_id]
            out["second"] = max(others) if others else 0.0
            return out
        scores = sorted(((self._score(probe_embs, d), p) for p, d in people.items()), reverse=True)
        out.update(best_id=scores[0][1], best=scores[0][0], second=scores[1][0] if len(scores) > 1 else 0.0)
        return out
