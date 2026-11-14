"""Quality gate: is this frame usable at all? (Failure => recapture, never a false DENY.)"""
import cv2
import numpy as np
from .types import Frame


def assess(fr: Frame, cfg: dict) -> Frame:
    q = cfg["quality"]
    h, w = fr.image.shape[:2]
    reasons = []
    if fr.n_faces == 0:
        reasons.append("no_face")
    elif fr.n_faces > 1:
        # allow a second, clearly smaller face (background person) but flag it
        reasons.append("multiple_faces")
    if fr.bbox is not None:
        x1, y1, x2, y2 = [int(v) for v in fr.bbox]
        x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, w), min(y2, h)
        frac = (y2 - y1) / h
        fr.quality["face_frac"] = float(frac)
        if frac < q["min_face_frac"]:
            reasons.append("too_far")
        if frac > q["max_face_frac"]:
            reasons.append("too_close")
        crop = fr.image[y1:y2, x1:x2]
        if crop.size:
            g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            blur = float(cv2.Laplacian(cv2.resize(g, (128, 128)), cv2.CV_64F).var())
            br = float(g.mean())
            fr.quality.update(blur=blur, brightness=br)
            if blur < q["min_blur"]:
                reasons.append("blurry")
            if br < q["min_brightness"]:
                reasons.append("too_dark")
            if br > q["max_brightness"]:
                reasons.append("too_bright")
        # inside frame?
        if fr.bbox[0] < -0.05 * w or fr.bbox[2] > 1.05 * w or fr.bbox[1] < -0.05 * h or fr.bbox[3] > 1.05 * h:
            reasons.append("face_cut_off")
        if fr.kps is not None:
            le, re, nose = fr.kps[0], fr.kps[1], fr.kps[2]
            iod = np.linalg.norm(re - le) + 1e-9
            yaw = float((nose[0] - (le[0] + re[0]) / 2) / iod)
            fr.quality["yaw"] = yaw
            if abs(yaw) > q["max_yaw"]:
                reasons.append("head_turned")
    fr.quality["reasons"] = reasons
    fr.good = len(reasons) == 0
    return fr
