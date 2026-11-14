# Model weights

Weights are not committed (third-party licences). Place these files in this folder:

| File | Source |
|---|---|
| `MiniFASNetV2.onnx` | https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/MiniFASNetV2.onnx |
| `MiniFASNetV1SE.onnx` | https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/MiniFASNetV1SE.onnx |
| `yolov8n.pt` | Ultralytics YOLOv8n (AGPL-3.0); downloaded automatically on first run if missing |

InsightFace `buffalo_l` (detection + 106 landmarks) and `buffalo_s` (MobileFaceNet embeddings) are
downloaded automatically to `~/.insightface/models` on first start.

A missing anti-spoof or phone-finder model is reported as "unavailable" and the decision is capped at
REQUEST_VERIFICATION, so the system never allows access without all checks.
