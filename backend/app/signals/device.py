"""B. Phone / screen / paper-sheet finder: YOLOv8n box that contains the face."""
import time
import numpy as np
from ..config import MODELS_DIR
from ..types import Signal

# COCO ids: 62 tv, 63 laptop, 67 cell phone, 73 book (stand-in for paper/booklets)
DEVICE_CLASSES = {62: "tv", 63: "laptop", 67: "phone", 73: "book"}


class DeviceFinder:
    def __init__(self):
        self.model = None
        self.dev = "cpu"
        try:
            import torch
            self.dev = 0 if torch.cuda.is_available() else "cpu"   # GPU when present: ~10 ms instead of ~250 ms/frame
        except Exception:  # noqa: BLE001
            pass
        try:
            from ultralytics import YOLO
            p = MODELS_DIR / "yolov8n.pt"
            self.model = YOLO(str(p) if p.exists() else "yolov8n.pt")
            if not p.exists():
                import shutil, pathlib
                src = pathlib.Path("yolov8n.pt")
                if src.exists():
                    shutil.move(str(src), str(p))
        except Exception as e:  # model optional: missing => signal None => capped decision
            self.error = str(e)

    @property
    def available(self):
        return self.model is not None

    def run(self, frames, max_frames=2) -> Signal:
        t0 = time.perf_counter()
        if not self.available:
            return Signal("device", None, detail={"error": "model_missing"})
        good = [f for f in frames if f.bbox is not None]
        if not good:
            return Signal("device", None, detail={"error": "no_face"})
        idx = np.linspace(0, len(good) - 1, min(max_frames, len(good))).round().astype(int)
        best, best_cls = 0.0, None
        for i in idx:
            f = good[i]
            r = self.model.predict(f.image, imgsz=320, conf=0.25, classes=list(DEVICE_CLASSES), verbose=False, device=self.dev)[0]
            fx1, fy1, fx2, fy2 = f.bbox
            farea = max((fx2 - fx1) * (fy2 - fy1), 1.0)
            for box, cls, conf in zip(r.boxes.xyxy.cpu().numpy(), r.boxes.cls.cpu().numpy(), r.boxes.conf.cpu().numpy()):
                ix1, iy1, ix2, iy2 = max(fx1, box[0]), max(fy1, box[1]), min(fx2, box[2]), min(fy2, box[3])
                contain = max(ix2 - ix1, 0) * max(iy2 - iy1, 0) / farea   # share of face inside the box
                if contain > 0.6:
                    s = float(conf) * min(contain, 1.0)
                    if s > best:
                        best, best_cls = s, DEVICE_CLASSES[int(cls)]
        return Signal("device", float(1.0 - min(best * 1.5, 1.0)), hard_spoof=float(min(best * 1.5, 1.0)),
                      detail={"class": best_cls, "conf": best}, ms=(time.perf_counter() - t0) * 1000)
