# Liveness Spoof Detection Kiosk

A face-access kiosk that decides **ALLOW / REQUEST VERIFICATION / DENY** in about two seconds. It checks that a live
person is present (not a photo or a replayed video), that they are who they claim to be, and that they are allowed
through *this* door *now*. It runs entirely on one machine, with no cloud account.

AWS is an [optional add-on](#optional-aws): a central gallery and audit copy, a second identity opinion, Face Liveness
and emailed codes; with it on, the kiosk keeps working, safely, when the network drops. The full design and every measured result is in [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).

## Honest status

| | |
|---|---|
| **Replayed phone photo/video** | 0 of 96 accepted across 3 recorded people (including 1 held-out), after the anti-spoof gate. Before it, 3 of 55 videos got in. |
| **The cost** | Real people get an immediate ALLOW for 20 of 20 clips for two people but only 2 of 14 for the third; the rest are asked for one more step. The 0.95 gate needs more people before it is trusted. |
| **Identity (is it the right person?)** | 0 of 54 impostor attempts accepted and 0 of 27 real attempts rejected; real-person scores 0.69-0.97 vs impostors 0.04-0.33. Single-clip enrolment, 3 people, so a small and optimistic sample. |
| **Not tested** | Printed photos, masks, more than 3 people, other cameras, the random-challenge step-up's accuracy, a real network cut. |
| **Speed** | Local kiosk: median 1.83 s first frame to decision (worst 2.4 s over 10 runs). The cloud copy is slower from this location because of upload time, so the 2 s target is met by the local kiosk. |

These are small, descriptive numbers, not certified error rates. See SYSTEM_DESIGN section 11.

## How a decision is made

1. **Capture**: a ~0.8 s, 12-frame burst streamed over a WebSocket and analysed while it is still being captured.
2. **Quality gate**: one face, size, blur, light, pose. Failure means "recapture", never a false DENY.
3. **Liveness**: the pretrained MiniFASNet anti-spoof model is a **gate** (needs 0.95 to ALLOW; on our recordings it is the
   only check that separates live from attack). Phone/screen finder, flat-surface test, screen-pattern test and
   blink/head-motion act as vetoes and motion evidence. A frozen still (most frames identical) is denied. A *recorded
   video injected* by a script or virtual camera is not detectable from the frames alone (the browser cannot attest its
   camera); the random challenge, which a recording cannot follow, is the defence there.
4. **Identity**: ArcFace against the enrolled gallery (1:1 with a chosen ID, or 1:N face-only). With AWS on, cross-checked
   with Amazon Rekognition when reachable (it can hold an ALLOW back, never grant one).
5. **Fail-safe fusion**: an error, a timeout or a missing check can never produce ALLOW.
6. **Campus schedule**: every ALLOW is checked against the person's role, the door, the hours, closed dates and their
   validity dates. In schedule: ALLOW. Just outside or a visitor: STEP-UP. Outside or wrong door: DENY.
   High-security doors (lab, server room) always need extra verification.
7. **Step-up** (a code only works right after a face attempt that matched that person, for that door):
   a random head-turn/blink challenge with a 3-2-1 cue or an **authenticator-app code** (works with no network); with AWS
   on, also an emailed code (SES) or AWS Rekognition Face Liveness. Three failures lock the person (and the device) out
   for a minute. A passed challenge settles only missing motion / low liveness confidence: never the anti-spoof gate or an
   identity doubt. A code proves *who*, not *live*: if the anti-spoof gate or a veto fired, codes are accepted only after
   the challenge (or AWS liveness) has passed.

### Offline fail-safe (with AWS on)
Without AWS there is no central service to lose: the local gallery is the master and the kiosk runs normally (the demo
control **Simulate lost connection** still shows the stricter mode). With AWS on, if the central services are unreachable the kiosk never fails open: stricter local thresholds, an authenticator code
or challenge before entry, high-security doors closed, no emailed codes or enrolment, and cached data older than 24 h is
refused. A kiosk that starts without a connection starts in this mode. Decisions are queued without any images and synced to DynamoDB automatically (once each) on reconnect.
Gallery changes (enrol, delete, roles, dates) are written to DynamoDB at once; one it does not confirm is retried on every
sync and can never be undone by an older central copy, so a delete or revocation always sticks.

## Security model
- **Face templates are encrypted at rest** (Fernet) in the local gallery (and in DynamoDB with AWS on); the key comes from
  `LIVENESS_DATA_KEY` (or Windows DPAPI). No camera images are ever stored by the kiosk.
- **Audit log is hash-chained** and metadata-only; the Audit tab verifies the chain. Edits, deletions and a cut-off tail are
  detected locally; someone able to rewrite the log and its head file together is caught only by the DynamoDB copy, so
  **without AWS that case is not detected**.
- **Admin actions** (enrol, the list of enrolled people, delete, edit roles/doors, authenticator setup, demo controls) need
  `LIVENESS_ADMIN_CODE`, with a per-caller lockout. With no code set they work only from the same machine (local development).
- Enrolment refuses a face that is already enrolled under another ID. Session tokens are single-use.
- Cloud secrets (admin code, data key) live in SSM Parameter Store, not in instance user data; `deploy up` refuses to run
  without a strong admin code and a valid data key.
- S3 holds only the deployment bundle (public access blocked, AES-256). Rekognition keeps feature vectors, not photos.
- Known gaps: demo controls are open to anyone holding the admin code; recorded test clips under `eval/data/` are plain
  images (local, gitignored, delete when no longer needed); the cloud URL is not otherwise access-restricted.

## Run it

```bash
cp .env.example .env                      # fill in the secrets; leave LIVENESS_AWS=0 to run without AWS
pip install -r backend/requirements.txt   # then add model weights: see backend/models/README.md
python backend/run.py                     # kiosk API on http://localhost:8077

cd frontend && npm install && npm run dev # UI on http://localhost:5173 (proxies to the API)
```
Open the page, enter the admin code in the **Admin and audit** card, then **Enrol** yourself. At the kiosk a person types
their ID (or leaves it empty for a face-only search); the list of enrolled people appears only for an admin. The **People** tab edits
roles, doors, validity dates and authenticators; **Audit** shows recent decisions and the chain check; **Results** shows the measured
liveness and identity numbers with their caveats. A GPU is used for
face models and the phone finder when present (about 8x faster); the CPU path works everywhere.

Tests: `python -m pytest -q` from the repository root (no models or AWS needed except the smoke test, which needs a face photo at
`backend/tests/selfie.jpeg`). `python backend/tests/e2e_ws.py` runs spoof scenarios against a running server.

## Optional: AWS
Nothing above needs AWS. To switch the add-on on:

```bash
pip install -r backend/requirements-aws.txt
# in .env: LIVENESS_AWS=1, plus AWS credentials and region
python backend/run.py
```

| Without AWS (default) | Added with `LIVENESS_AWS=1` |
|---|---|
| Local encrypted gallery and hash-chained audit log | DynamoDB central gallery and audit copy, with offline fail-safe and resync |
| ArcFace identity check | Rekognition second opinion |
| Challenge and authenticator-app step-up | AWS Face Liveness (needs `backend/config/aws_resources.json`) and emailed codes (needs an SES sender) |

Credentials alone never switch AWS on. When it is off, `boto3` is not loaded and no credentials are looked up. The web
build still contains the Face Liveness widget, which is downloaded by the browser only when that button is used.

Switching AWS on again: enrolments, edits and deletes made while it was off are sent to the central gallery. Audit records
made while it was off stay local, and a person deleted while it was off keeps their Rekognition face vectors until
removed in AWS.

## Deploy to AWS (optional)
```bash
pip install -r backend/requirements-aws.txt
cd frontend && npm run build && cd ..
python deploy/deploy_aws.py up        # EC2 + CloudFront (HTTPS) + least-privilege role; prints the https URL
python deploy/deploy_aws.py update    # ship new code (and refreshed secrets) to the running server
python deploy/deploy_aws.py down      # terminate the instance and disable CloudFront
```
The instance costs roughly $0.18/hour while running. Use the cloud URL for HTTPS and phone access; the 2-second path and the
offline mode are meant to run on the local kiosk with AWS as the central side.

## CI/CD
GitHub Actions runs the tests and the frontend build on every pull request and every push to `main`. Once configured, a
passing `main` is also shipped to the running server. Setup: [deploy/CICD.md](deploy/CICD.md).

## Repository map
| Path | What |
|---|---|
| `backend/app/` | FastAPI service: `pipeline.py` (decision pipeline), `fusion.py`, `policy.py` (schedule), `stepup.py`, `totp.py`, `identity.py`, `vault.py`, `audit.py`, `connectivity.py`, `providers/` (AWS), `signals/` (liveness checks) |
| `backend/config/thresholds.yaml` | Every threshold and the campus schedule |
| `frontend/src/` | React kiosk UI: verify, enrol, People, Audit, step-up cue, AWS liveness widget |
| `eval/` | Consented-recording workflow, train/evaluate scripts, ISO-style liveness results (`iso_report.py`), identity error rates (`identity_report.py`), importer for clips recorded elsewhere (`import_clips.py`), signal experiments |
| `deploy/` | EC2 + CloudFront deployment |
| `docs/` | Design and measurements ([SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md)), the [training worklog](docs/TRAINING_WORKLOG.md) |

`eval/` also holds an optional learned fusion model (`LIVENESS_FUSION_MODEL`), which did worse than the hand-built baseline on the
held-out person and stays off. Recordings and derived data are gitignored and must be deleted when no longer needed.

## Credits and licences
- Design notes: hash-chained audit, duplicate-face refusal, admin gate, high-security doors, encryption at rest, authenticator-app step-up,
  the countdown cue and the ISO-style results layout. Screen-pattern and flatness checks were tested and not adopted.
- Local models: MiniFASNet (Apache-2.0), YOLOv8n (AGPL-3.0),
  InsightFace buffalo models (**non-commercial research use only**). Weights are not committed.
