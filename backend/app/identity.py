"""ArcFace identity: enrolment gallery + 1:1 / 1:N matching. Face templates are encrypted at rest (see vault.py)."""
import json
import logging
import threading
import time
from pathlib import Path
import numpy as np
from . import vault
from .config import DATA_DIR

log = logging.getLogger("hid.gallery")


def _norm(v):
    return v / (np.linalg.norm(v) + 1e-9)


def _templates(d: dict) -> list:
    """Encrypted payload (new) or plaintext list (written before encryption existed)."""
    raw = json.loads(vault.dec_str(d["templates_enc"])) if "templates_enc" in d else d["templates"]
    return [np.array(t, np.float32) for t in raw]


def _person(d: dict) -> dict:
    return {"name": d["name"], "email": d.get("email"), "role": d.get("role"), "policy": d.get("policy"),
            "templates": _templates(d)}


class Gallery:
    """Enrolled people. The local JSON file is the offline cache; DynamoDB is the durable central copy."""

    def __init__(self, path: Path | None = None, store=None):
        self.store = store
        self.path = path or (DATA_DIR / "gallery.json")
        self._lock = threading.Lock()
        self.people: dict[str, dict] = {}
        self.last_sync: float | None = None          # when the cache last matched central
        self._written: dict[str, float] = {}         # recent local writes (not yet visible centrally)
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

    def sync_from_store(self, first: bool = False, local_count: int = -1) -> bool:
        """Merge the central copy into the cache. Central wins for people it has; local-only people are pushed up."""
        if self.store is None or not self.store.available:
            return False
        try:
            remote = self.store.load_people()
        except Exception:  # noqa: BLE001
            return False
        if remote is None:           # fetch failed or incomplete: keep the cache untouched (never treat as "empty")
            return False
        with self._lock:
            for pid, d in remote.items():
                if pid not in self.people or not first:
                    try:
                        self.people[pid] = _person(d)
                    except Exception as e:  # noqa: BLE001
                        log.error("cannot read central templates for %s: %s", pid, e)
            for pid in getattr(self.store, "plain_remote", []):    # central copy was plaintext: re-push encrypted
                if pid in self.people:
                    d = self.people[pid]
                    self.store.save_person(pid, d["name"], d["templates"], d.get("email"), d.get("role"), d.get("policy"))
            if not first:       # revocation: someone deleted centrally must disappear from the offline cache too
                now = time.time()
                for pid in [p for p in self.people if p not in remote and now - self._written.get(p, 0) > 120]:
                    self.people.pop(pid, None)
            for pid, d in list(self.people.items()):
                if pid not in remote:
                    self.store.save_person(pid, d["name"], d["templates"], d.get("email"), d.get("role"), d.get("policy"))
            if len(self.people) != local_count or not first:
                self.save()
            self.last_sync = time.time()
        return True

    def save(self):
        raw = {pid: {"name": d["name"], "email": d.get("email"), "role": d.get("role"), "policy": d.get("policy"),
                     "templates_enc": vault.enc_str(json.dumps([t.tolist() for t in d["templates"]]))}
               for pid, d in self.people.items()}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        tmp.replace(self.path)       # atomic

    def enroll(self, pid: str, name: str, embeddings: list[np.ndarray], email: str | None = None,
               role: str | None = None, policy: dict | None = None):
        embs = [_norm(e) for e in embeddings]
        if len(embs) < 3:
            raise ValueError("need at least 3 face embeddings to enrol")
        mean = _norm(np.mean(embs, axis=0))
        with self._lock:
            self.people[pid] = {"name": name, "email": email, "role": role, "policy": policy,
                                "templates": [mean] + embs[:7]}
            self._written[pid] = time.time()
            self.save()
            if self.store:
                self.store.save_person(pid, name, self.people[pid]["templates"], email, role, policy)

    def set_policy(self, pid: str, role: str | None, policy: dict | None):
        with self._lock:
            p = self.people[pid]
            p["role"], p["policy"] = role, policy
            self._written[pid] = time.time()
            self.save()
            if self.store:
                self.store.save_person(pid, p["name"], p["templates"], p.get("email"), role, policy)

    def delete(self, pid):
        with self._lock:
            self.people.pop(pid, None)
            self.save()
            if self.store:
                self.store.delete_person(pid)

    def _score(self, probe_embs, pid) -> float:
        tmpl = self.people[pid]["templates"]
        mean_t = tmpl[0]
        probe = _norm(np.mean(probe_embs, axis=0))
        return float(np.dot(probe, mean_t))

    def match(self, probe_embs: list[np.ndarray], claimed_id: str | None = None) -> dict:
        probe_embs = [_norm(e) for e in probe_embs]
        # same face in every frame?
        mean = _norm(np.mean(probe_embs, axis=0))
        consistency = float(min(np.dot(e, mean) for e in probe_embs))
        out = {"consistency": consistency, "best_id": None, "best": 0.0, "second": 0.0, "mode": "1:1" if claimed_id else "1:N"}
        if not self.people:
            out["error"] = "empty_gallery"
            return out
        if claimed_id:
            if claimed_id not in self.people:
                out["error"] = "unknown_claim"
                return out
            out.update(best_id=claimed_id, best=self._score(probe_embs, claimed_id))
            # 1:1 sanity: claimed person must also be the best match overall
            others = [self._score(probe_embs, p) for p in self.people if p != claimed_id]
            out["second"] = max(others) if others else 0.0
            return out
        scores = sorted(((self._score(probe_embs, p), p) for p in self.people), reverse=True)
        out.update(best_id=scores[0][1], best=scores[0][0], second=scores[1][0] if len(scores) > 1 else 0.0)
        return out
