# Liveness Spoof Detection: HID Hackathon

Face liveness detection and authentication kiosk. Tells a live person from a presentation attack
(printed photo, screen replay, video replay, mask), verifies identity, and returns
**ALLOW / REQUEST VERIFICATION / DENY** within 2 seconds. See [SYSTEM_DESIGN.md](SYSTEM_DESIGN.md).

## How it decides
1. **Quality gate:** one face, size, blur, brightness, head angle (failure means recapture, never a false DENY).
2. **Liveness checks, run in parallel:** MiniFASNet anti-spoof model, YOLO phone/screen finder,
   flat-surface (homography) test, screen-pattern (moire) test, blink and head-motion evidence.
3. **Identity:** ArcFace embeddings against the enrolled gallery (1:1 with a badge ID, or 1:N face-only),
   cross-checked with AWS Rekognition when available.
4. **Fail-safe fusion:** any error, timeout or missing check can never produce ALLOW; ALLOW needs positive
   evidence of life and no strongly negative check.
5. **Step-up:** random active challenge, email OTP (SES), or AWS Rekognition Face Liveness; three failed
   attempts trigger a lockout.
6. **Context-aware access:** every ALLOW is cross-checked with the campus access schedule (role, hours, door,
   holidays): in schedule means ALLOW, just outside or a visitor means STEP-UP, outside or wrong door means DENY.
7. **Offline fail-safe:** if central services are unreachable the kiosk never fails open. It switches to stricter
   local checks with a mandatory challenge, caches only audit metadata (no raw biometrics) and syncs queued
   decisions automatically on reconnect.

## Layout
- `backend/`: FastAPI service (WebSocket streaming, decision pipeline, AWS providers)
- `frontend/`: React kiosk UI (light/dark themes)
- `deploy/`: EC2 + CloudFront (HTTPS) deployment scripts
- `eval/`: evaluation tooling (planned)

## Run locally
```bash
cd backend
pip install -r requirements.txt        # download model weights first, see models/README.md
python run.py                          # http://localhost:8077

cd frontend
npm install
npm run dev                            # http://localhost:5173 (proxies to the backend)
```
AWS credentials and `HID_SES_SENDER` (a verified SES sender address) are read from a `.env` in the project root (never committed). Without AWS the
system runs on the local models alone.

## Tests
`pytest backend/tests` (the smoke test needs a face photo at `backend/tests/selfie.jpeg`);
`python backend/tests/e2e_ws.py` runs spoof scenarios against a running server.

## Status
Measured on 130 consented clips from 3 people (phone-photo and phone-video replays only; no printed photos or masks).
The pretrained anti-spoof model is the only check that separates live from attack well, so ALLOW now requires its score
to reach 0.95 (set from two people): no phone replay was accepted for any of the three people (0 of 96), including the
held-out one. The cost is friction: real people got an immediate ALLOW in 20 of 20 clips for two people but only 2 of 14
for the third, so that threshold does not generalise well yet and needs more people. The local kiosk decides in a median
of 1.83 s; the cloud copy is slower because of upload time. Details and caveats: [SYSTEM_DESIGN.md](SYSTEM_DESIGN.md)
section 11 and `eval/artifacts/iso_report.md` (regenerate with `python eval/iso_report.py`). Thresholds are provisional.

## Custom liveness fusion experiment
A consented-recording workflow (recorder, feature extraction, train/validate/test split, held-out evaluation) and an
optional learned fusion scorer live in `eval/`: see [eval/README.md](eval/README.md) for commands and limits and
[TRAINING_WORKLOG.md](TRAINING_WORKLOG.md) for the full implementation and experiment log. The trained model is
inactive; enable it only with `HID_FUSION_MODEL` after reading the evaluation caveats.
