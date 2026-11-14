from dataclasses import dataclass, field
from typing import Any, Optional
import numpy as np


@dataclass
class Frame:
    image: np.ndarray            # BGR
    ts: float                    # seconds, client timestamp
    # filled by FaceEngine
    n_faces: int = 0
    bbox: Optional[np.ndarray] = None       # x1,y1,x2,y2 of the largest face
    kps: Optional[np.ndarray] = None        # 5x2
    lm106: Optional[np.ndarray] = None      # 106x2
    det_score: float = 0.0
    embedding: Optional[np.ndarray] = None
    quality: dict = field(default_factory=dict)
    good: bool = False
    face_obj: Any = None


@dataclass
class Signal:
    name: str
    score: Optional[float]       # P(live) in 0..1, None = could not be computed
    hard_spoof: float = 0.0      # 0..1 strength of a hard "this is a spoof" flag
    detail: dict = field(default_factory=dict)
    ms: float = 0.0
