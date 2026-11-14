"""InsightFace wrapper: detection + 106 landmarks per frame, ArcFace embeddings on demand."""
import threading

try:  # importing torch first lets onnxruntime-gpu find torch's bundled CUDA/cuDNN (no-op on CPU-only machines)
    import torch  # noqa: F401
except Exception:  # noqa: BLE001
    pass
import cv2
import numpy as np
from insightface.app import FaceAnalysis

from .types import Frame


class FaceEngine:
    def __init__(self, det_size=(320, 320), providers=None):
        import onnxruntime as ort
        avail = ort.get_available_providers()
        if providers is None:
            providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if "CUDAExecutionProvider" in avail else ["CPUExecutionProvider"]
        self.app = FaceAnalysis(
            name="buffalo_l",
            allowed_modules=["detection", "landmark_2d_106"],
            providers=providers,
        )
        self.app.prepare(ctx_id=-1, det_size=det_size)
        # MobileFaceNet ArcFace (buffalo_s): ~10x faster than r50 on CPU with near-equal accuracy
        rec_app = FaceAnalysis(name="buffalo_s", allowed_modules=["detection", "recognition"], providers=providers)
        rec_app.prepare(ctx_id=-1)
        self.rec = rec_app.models["recognition"]
        self.lmk = self.app.models["landmark_2d_106"]
        self._lock = threading.Lock()   # onnxruntime sessions are fine, but keep det deterministic

    def warmup(self):
        dummy = np.zeros((480, 640, 3), np.uint8)
        self.analyse(Frame(dummy, 0.0))

    def analyse(self, fr: Frame) -> Frame:
        """Fill detection + landmarks on the frame (largest face)."""
        bboxes, kpss = self.app.det_model.detect(fr.image, max_num=0, metric="default")
        fr.n_faces = 0 if bboxes is None else len(bboxes)
        if fr.n_faces == 0:
            return fr
        areas = (bboxes[:, 2] - bboxes[:, 0]) * (bboxes[:, 3] - bboxes[:, 1])
        i = int(np.argmax(areas))
        from insightface.app.common import Face
        face = Face(bbox=bboxes[i, :4], kps=kpss[i] if kpss is not None else None, det_score=float(bboxes[i, 4]))
        self.lmk.get(fr.image, face)
        fr.bbox, fr.kps, fr.det_score = face.bbox, face.kps, face.det_score
        fr.lm106 = face.landmark_2d_106
        fr.face_obj = face
        return fr

    def embed(self, fr: Frame) -> np.ndarray | None:
        if fr.face_obj is None:
            return None
        self.rec.get(fr.image, fr.face_obj)
        e = fr.face_obj.embedding
        fr.embedding = None if e is None else e / (np.linalg.norm(e) + 1e-9)
        return fr.embedding
