"""ArcFace identity: enrolment gallery + 1:1 / 1:N matching."""
import json
import threading
from pathlib import Path
import numpy as np
from .config import DATA_DIR


def _norm(v):
    return v / (np.linalg.norm(v) + 1e-9)


class Gallery:
    def __init__(self, path: Path | None = None, store=None):
        self.store = store
        self.path = path or (DATA_DIR / "gallery.json")
        self._lock = threading.Lock()
        self.people: dict[str, dict] = {}
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for pid, d in raw.items():
                self.people[pid] = {"name": d["name"], "email": d.get("email"), "templates": [np.array(t, np.float32) for t in d["templates"]]}
        if store is not None and store.available:
            # DynamoDB is the durable copy: add anyone missing locally (e.g. after a redeploy), push anyone missing there
            remote = store.load_people()
            for pid, d in remote.items():
                if pid not in self.people:
                    self.people[pid] = {"name": d["name"], "email": d.get("email"), "templates": [np.array(t, np.float32) for t in d["templates"]]}
            for pid, d in self.people.items():
                if pid not in remote:
                    store.save_person(pid, d["name"], d["templates"], d.get("email"))
            if len(self.people) != len(raw if self.path.exists() else {}):
                self.save()

    def save(self):
        raw = {pid: {"name": d["name"], "email": d.get("email"), "templates": [t.tolist() for t in d["templates"]]} for pid, d in self.people.items()}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        tmp.replace(self.path)       # atomic

    def enroll(self, pid: str, name: str, embeddings: list[np.ndarray], email: str | None = None):
        embs = [_norm(e) for e in embeddings]
        if len(embs) < 3:
            raise ValueError("need at least 3 face embeddings to enrol")
        mean = _norm(np.mean(embs, axis=0))
        with self._lock:
            self.people[pid] = {"name": name, "email": email, "templates": [mean] + embs[:7]}
            self.save()
            if self.store:
                self.store.save_person(pid, name, self.people[pid]["templates"], email)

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
