"""AWS Rekognition identity provider: face collection index + search.

Runs alongside the local ArcFace matcher as an independent second opinion. Any AWS failure is
reported as unavailable (never raised), so the local provider keeps working.
"""
import logging
import os
import time

import boto3
import cv2
from botocore.config import Config

log = logging.getLogger("liveness.aws")

COLLECTION = os.environ.get("LIVENESS_COLLECTION", "liveness-faces")


def _jpeg(img) -> bytes:
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()


class AwsIdentity:
    def __init__(self, region: str | None = None):
        region = region or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        # short timeouts and no retries: a slow AWS call must never eat the 2 s budget
        self.rk = boto3.client("rekognition", region_name=region,
                               config=Config(connect_timeout=1.0, read_timeout=1.2, retries={"max_attempts": 1}))
        self.available = False
        self.indexed: set[str] = set()
        self.connect()

    def connect(self) -> bool:
        """(Re)connect to the collection. Called at start and again on reconnect if boot happened offline."""
        try:
            self.rk.describe_collection(CollectionId=COLLECTION)
            self.available = True
            self.refresh_index()
        except Exception as e:  # noqa: BLE001
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__)
            if code == "ResourceNotFoundException":
                try:
                    self.rk.create_collection(CollectionId=COLLECTION)
                    self.available = True
                except Exception as e2:  # noqa: BLE001
                    log.warning("rekognition unavailable: %s", type(e2).__name__)
            else:
                log.warning("rekognition unavailable: %s", code)
        return self.available

    def refresh_index(self):
        """Which people have at least one face in the collection (used to scope the cross-check)."""
        ids, token = set(), None
        try:
            while True:
                kw = {"CollectionId": COLLECTION, "MaxResults": 100}
                if token:
                    kw["NextToken"] = token
                r = self.rk.list_faces(**kw)
                ids |= {f["ExternalImageId"] for f in r["Faces"] if f.get("ExternalImageId")}
                token = r.get("NextToken")
                if not token:
                    break
            self.indexed = ids
        except Exception as e:  # noqa: BLE001
            log.warning("list_faces failed: %s", type(e).__name__)

    def enroll(self, person_id: str, images: list) -> int:
        """Index up to 3 images. Returns number of faces indexed (0 on failure)."""
        if not self.available:
            return 0
        self.delete(person_id)
        n = 0
        for img in images[:3]:
            try:
                r = self.rk.index_faces(CollectionId=COLLECTION, Image={"Bytes": _jpeg(img)},
                                        ExternalImageId=person_id, MaxFaces=1, QualityFilter="AUTO")
                n += len(r.get("FaceRecords", []))
                if n:
                    self.indexed.add(person_id)
            except Exception as e:  # noqa: BLE001
                log.warning("index_faces failed: %s", type(e).__name__)
        return n

    def delete(self, person_id: str):
        if not self.available:
            return
        try:
            ids, token = [], None
            while True:
                kw = {"CollectionId": COLLECTION, "MaxResults": 100}
                if token:
                    kw["NextToken"] = token
                r = self.rk.list_faces(**kw)
                ids += [f["FaceId"] for f in r["Faces"] if f.get("ExternalImageId") == person_id]
                token = r.get("NextToken")
                if not token:
                    break
            if ids:
                self.rk.delete_faces(CollectionId=COLLECTION, FaceIds=ids)
            self.indexed.discard(person_id)
        except Exception as e:  # noqa: BLE001
            log.warning("delete faces failed: %s", type(e).__name__)

    def search(self, img) -> dict:
        """Search the collection with one frame. Returns {person_id, similarity} or an error/no-match."""
        t0 = time.perf_counter()
        if not self.available:
            return {"error": "unavailable"}
        try:
            r = self.rk.search_faces_by_image(CollectionId=COLLECTION, Image={"Bytes": _jpeg(img)},
                                              MaxFaces=3, FaceMatchThreshold=60, QualityFilter="AUTO")
            matches = r.get("FaceMatches", [])
            best: dict[str, float] = {}
            for m in matches:
                pid = m["Face"].get("ExternalImageId")
                best[pid] = max(best.get(pid, 0.0), m["Similarity"] / 100.0)
            top = max(best.items(), key=lambda kv: kv[1]) if best else (None, 0.0)
            return {"person_id": top[0], "similarity": top[1], "ms": (time.perf_counter() - t0) * 1000}
        except Exception as e:  # noqa: BLE001
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__)
            if code == "InvalidParameterException":      # no face found in the image
                return {"person_id": None, "similarity": 0.0, "note": "no_face"}
            return {"error": code, "ms": (time.perf_counter() - t0) * 1000}
