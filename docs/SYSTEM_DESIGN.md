# System Design: Face Liveness & Access Kiosk

**Challenge:** "Can You Spot a Spoof?": tell a live person from a presentation attack (printed photo, screen replay, video replay, mask), verify identity, and decide ALLOW / REQUEST VERIFICATION / DENY within 2 seconds.

> **Read this first.** Sections 0-9 are the original design written before anything was built. Later sections record what was
> actually built and measured, and **where they disagree the later section wins**:
> - Section 2's claim that every spoof type is caught by at least two independent checks is **not supported** by the data (see 11.1);
>   only the anti-spoof model separates live from attack, and ALLOW now gates on it (11.6).
> - Section 3's timing budget is replaced by measured latency (11.4): the 2 s target is met by the local kiosk, not the cloud copy.
> - Section 4's fusion is now gate-first (11.6); sections 10 and 12 describe the schedule, offline mode and step-up as built.
> - AWS is now **optional and off by default** (12.6). Wherever a later section describes DynamoDB, Rekognition, SES, Face
>   Liveness or the cloud deployment, it applies only with AWS on.

## 0. What "rock solid" means here

No liveness system is perfectly error-proof, so this design aims for four things:

1. **Fail-safe.** An error, timeout or missing check can never produce ALLOW.
2. **Independent checks.** Each spoof type is caught by at least two unrelated checks, so beating one isn't enough.
3. **Always on time.** A hard server cutoff guarantees a decision in under 2 s.
4. **Measured.** Error rates are measured on our own data and reported per spoof type.

AWS services are swappable providers behind fixed interfaces. Everything else can be built locally before AWS access arrives.

---

## 1. Architecture

```
┌──────────────── KIOSK (browser, React) ────────────────┐
│ Webcam → face-in-oval guide → stream frames (WebSocket)│
│ Shows ALLOW / VERIFY / DENY + decision time + reasons  │
└───────────────┬────────────────────────────────────────┘
                │ session_id + one-time nonce, timestamped frames
┌───────────────▼──────────── DECISION SERVICE (FastAPI) ────────────────────┐
│ 0. Session guard   nonce single-use, frame timestamps go up, 2 s deadline  │
│ 1. Quality gate    1 face only, size, blur, brightness, head angle         │
│ 2. Liveness checks (run in parallel, per frame + over the whole burst)     │
│    A. Anti-spoof model   MiniFASNet ×2 (ONNX)  → print / screen / mask     │
│    B. Phone/paper finder YOLOv8n "cell phone" + rectangular edges round face│
│    C. Flatness check     landmark motion fits a flat plane? → photo/screen │
│    D. Screen-pattern     frequency analysis for moiré/pixel grid → screen  │
│    E. Natural motion     blink + small natural face movement               │
│ 3. Identity        ArcFace (InsightFace) vs enrolled gallery (1:1 / 1:N)    │
│ 4. Fusion          calibrated scores → ALLOW / REQUEST_VERIFICATION / DENY │
│ 5. Step-up         random challenge (turn head / blink ×2) or OTP, 3 tries │
│ 6. Audit + metrics scores, timings, outcome (no raw images by default)     │
└───────────────┬────────────────────────────────────────────────────────────┘
                │ swappable providers (same interface)
        Local models (now)  ⇄  AWS Rekognition (when the sandbox opens)
```

### Components

| Component | Tech | Responsibility |
|---|---|---|
| Kiosk UI | React + Vite, `getUserMedia`, WebSocket | Guide the user into position, stream a ~0.8 s burst of frames, show the result, run the step-up flow |
| Decision service | Python 3.10+, FastAPI, ONNX Runtime, worker pool | Session guard, checks, fusion, decision, step-up |
| Face detection / landmarks | InsightFace SCRFD, MediaPipe FaceMesh | Face box, quality, landmarks for flatness and blink checks |
| Anti-spoof model | MiniFASNet V2 + V1SE (Silent-Face-Anti-Spoofing), ONNX | Score each frame for spoof texture |
| Phone/paper finder | YOLOv8n (COCO "cell phone") + edge detection | Find a phone or paper border around the face |
| Identity | InsightFace ArcFace (`buffalo_l`) | 512-d embeddings, matched against enrolled templates |
| Storage (local → AWS) | SQLite/JSON → DynamoDB + S3 | Enrolled people, face templates, audit log |
| Evaluation | `eval.py` | Run the pipeline on the recorded dataset and output the metrics tables |

---

## 2. Spoof coverage: each spoof type is caught by at least two checks

| Spoof | A. Model | B. Phone/paper | C. Flatness | D. Moiré | E. Motion | Step-up |
|---|---|---|---|---|---|---|
| Printed photo | ✅ | ✅ paper edges | ✅ | – | ✅ no blink | ✅ |
| Screen replay (photo) | ✅ | ✅ phone | ✅ | ✅ | ✅ | ✅ |
| Video replay | ✅ | ✅ phone | ✅ | ✅ | ❌ (video has blinks) | ✅ random challenge |
| Printed paper mask | ✅ | partial | ✅ | – | partial | ✅ |
| 3D mask | partial | ❌ | ❌ (it's 3D) | – | partial (eyes) | ✅ |

### The flatness check (C)
A photo or screen is flat. When it moves, its face landmarks shift in a way a single flat-plane transform (a homography) predicts almost exactly. A real face is 3D: the nose, cheeks and ears shift relative to each other as the head turns, so the same transform leaves a large error.

- Track about 20 stable landmarks (nose tip, eye corners, mouth corners, jaw points) across the burst.
- For each pair of frames, fit a homography with RANSAC and measure the error it leaves.
- Low error together with real movement means **flat, so spoof**. Too little movement means **inconclusive**, so the check contributes nothing rather than a false pass.

This catches a hand-held printout, which moves but moves *flat*. That's the attack that beats the KYC repo's simple motion check.

### Known weak spot: 3D masks
3D masks aren't flat and can look like skin. They're handled by the anti-spoof model, the eye-region and blink checks, and above all the **random step-up challenge** in the uncertain middle zone. We'll say this openly in the demo rather than claim it's solved.

---

## 3. The 2-second budget

Frames are processed as they arrive, overlapping capture.

| Stage | Budget |
|---|---|
| Capture burst (12 frames @ 15 fps) | 800 ms |
| Per-frame processing during capture (face detection ~15 ms, MiniFASNet ×2 ~20 ms, landmarks) | 0 ms extra |
| After capture: flatness check, YOLO on 3 frames, ArcFace on the 3 sharpest frames, fusion | ~250 ms |
| Network + rendering | ~150 ms |
| **Target** | **p50 ≈ 1.2 s, p95 < 1.6 s, hard server cutoff 1.8 s** |

- **Decision time** is measured from the first frame captured to the decision shown, and logged for every request.
- The **step-up verification** happens after the first decision and is a separate step, as the challenge brief describes it ("ask for an additional step").
- **AWS Rekognition Face Liveness** uses its own oval-plus-colour-flash flow that usually takes **longer than 2 s**. It therefore fits best as a step-up provider or a cross-check, not the main 2-second path. We'll time it once we have access.

---

## 4. Decision logic (fail-safe)

```
if session invalid / nonce reused / frames out of order      → DENY
if quality gate fails (blur, dark, no/multiple faces, angle) → REQUEST_VERIFICATION (recapture)
if hard spoof flag (phone found around face, flatness test
   strongly says flat, or model spoof score > T_deny)        → DENY
L = calibrated fusion of the A–E scores (logistic regression)
I = identity similarity (best match, plus gap between 1st and
    2nd best match in 1:N, plus same identity in every frame)
if L ≥ T_live_hi and I ≥ T_id_hi                             → ALLOW
if L ≤ T_live_lo or I < T_id_lo                              → DENY
else                                                         → REQUEST_VERIFICATION
any exception / timeout / missing check                      → never ALLOW; at most REQUEST_VERIFICATION
step-up failed 3×                                            → DENY + 60 s lockout
```

### Thresholds
- All thresholds live in a single config file (`config/thresholds.yaml`).
- They're **set from our evaluation data**, at a target where at most 1% of spoofs are wrongly accepted. They are never guessed.
- The gap between the high and low thresholds is the REQUEST_VERIFICATION zone. Its width trades user friction against security.

### Step-up verification
- **Random challenge:** a random sequence from {turn left, turn right, blink twice, smile}, shown on screen. A pre-recorded video can't predict it.
- **Recapture:** when the quality gate fails, with a hint on screen ("move closer", "more light").
- **OTP:** sent to the enrolled person's email, as a fallback when the face is consistently unclear.
- Every step-up attempt is itself checked by the liveness checks.

---

## 5. Robustness and error-proofing

| Risk | Mitigation |
|---|---|
| Slow first request (cold start) | Models load and warm up at startup; `/health` reports not-ready until warm-up is done |
| Corrupted or wrong model file | Check each model file's SHA-256 hash at startup and refuse to start on a mismatch |
| A check hangs | Per-stage timeouts; CPU-heavy work runs in a worker pool; a stage that runs over is dropped and its result counts as missing |
| A check is missing or errors | ALLOW becomes impossible; the result is capped at REQUEST_VERIFICATION |
| AWS outage or throttling | Fall back to the local provider; record which provider was used in the audit log |
| Replayed request | One-time nonce per session, timestamp window, timestamps must increase |
| Face swapped mid-capture | The identity embedding must stay consistent across every frame |
| Multiple people in front of the camera | Quality gate requires exactly one dominant face |
| Bad lighting or blur | Quality gate sends to REQUEST_VERIFICATION (recapture), never to a false DENY |
| Too many attempts | 3 tries, then a 60 s lockout |
| Builds that can't be reproduced | Pinned dependency versions and a fixed list of model files with hashes |
| Privacy | Store embeddings, not raw images; raw frames are kept only in eval mode |

### Tests
- **Unit tests** for each check, using known inputs.
- **Golden-set regression:** a fixed set of clips whose expected outcomes must not change.
- **Latency test:** 100 runs, failing if p95 exceeds 2 s.
- **Failure tests:** kill a model, inject a timeout or corrupt a frame, then assert the result is never ALLOW.

---

## 6. Evaluation: the "Show Performance" numbers

### Dataset
- **Live:** 4–5 team members × 3 lighting conditions (bright, dim, backlit) × several clips each.
- **Spoofs:** for each person, a printed photo, a photo on a phone screen, a video replay on a phone or laptop, and a printed paper mask with eye holes.
- **Optional:** CelebA-Spoof samples for extra variety.
- **Split by person:** the people used to calibrate thresholds are never in the test set.

### Metrics (following ISO/IEC 30107-3)

| Metric | Meaning |
|---|---|
| APCER (per spoof type) | Share of spoofs wrongly accepted as live |
| BPCER | Share of real people wrongly rejected as spoofs |
| ACER | The average of APCER and BPCER |
| FAR / FRR (identity) | Wrong person accepted / right person rejected |
| Verification rate | How often REQUEST_VERIFICATION is triggered |
| Decision time | p50, p95 and max |

### Output
`eval.py` runs the whole pipeline on the dataset and produces:
- a table of results per scenario (counts of ALLOW / VERIFY / DENY for each spoof type and for live users);
- the metrics table above;
- a decision-time histogram.

These go straight into the demo slides.

---

## 7. AWS plan (once sandbox access arrives)

| Need | AWS service |
|---|---|
| Second identity provider | Rekognition face collections + `SearchFacesByImage` / `CompareFaces` |
| Liveness cross-check / step-up | Rekognition Face Liveness (Amplify `FaceLivenessDetector`) |
| Backend hosting | EC2 (CPU, e.g. c6i/c7i) or ECS Fargate |
| Frontend hosting | S3 + CloudFront, or Amplify Hosting |
| Enrolled people + audit log | DynamoDB |
| Face templates / eval artifacts | S3 |
| OTP | SES email (SMS via SNS is often blocked in sandbox accounts) |

Each one plugs in behind an existing provider interface (`IdentityProvider`, `LivenessProvider`, `OtpProvider`), so the local pipeline keeps working if AWS is unavailable.

---

## 8. Project layout

```
liveness-kiosk/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, WebSocket /session, /health, /enroll
│   │   ├── config.py            # settings + thresholds.yaml loader
│   │   ├── session.py           # nonce, deadline, frame validation
│   │   ├── quality.py           # quality gate
│   │   ├── signals/
│   │   │   ├── antispoof.py     # MiniFASNet (A)
│   │   │   ├── device.py        # YOLOv8n phone/paper finder (B)
│   │   │   ├── planarity.py     # flatness check (C)
│   │   │   ├── moire.py         # screen-pattern check (D)
│   │   │   └── motion.py        # blink + natural motion (E)
│   │   ├── identity.py          # ArcFace + gallery
│   │   ├── fusion.py            # calibrated fusion + decision logic
│   │   ├── stepup.py            # challenge / OTP
│   │   ├── providers/           # local + aws implementations
│   │   └── audit.py
│   ├── models/                  # ONNX files + hashes.json
│   ├── config/thresholds.yaml
│   └── tests/
├── frontend/                    # React kiosk
├── eval/
│   ├── record.py                # dataset recording tool
│   ├── eval.py                  # metrics + report
│   └── calibrate.py             # fit fusion model + thresholds
└── docs/SYSTEM_DESIGN.md
```

---

## 9. Build plan

| Phase | Work | AWS needed? |
|---|---|---|
| 1 | Set up the project: FastAPI + WebSocket, React kiosk, config, provider interfaces | No |
| 2 | Quality gate, InsightFace detection + ArcFace, enrolment | No |
| 3 | Liveness checks A–E (reusing the blink code from the KYC repo) | No |
| 4 | Fusion, decision logic, step-up flow | No |
| 5 | Recording tool, record the dataset, `calibrate.py`, `eval.py` | No |
| 6 | Rekognition providers, deploy to EC2/S3, DynamoDB, SES | Yes |
| 7 | Failure tests, latency test, demo rehearsal, slides with the metrics | – |

### Reused from `thorOdinson16/kyc_automation`
- The blink measure that adapts to each person's eye shape (`liveness_service.py`), used in check E.
- The face-matching pattern (`face_service.py`), upgraded from FaceNet to ArcFace.
- The webcam burst capture pattern (`CameraCapture.jsx`).

### Open question
Does the kiosk use a **badge or ID number** (1:1 match), **face only** (1:N lookup), or both? The design supports both. Knowing the scenario sets the identity thresholds.

---

## 10. Surprise challenge: secure access beyond liveness

### 10.1 Context-aware access control
A live, verified person is not automatically admitted: the match is cross-referenced with the **campus access
schedule** (`backend/app/policy.py`, rules in `config/thresholds.yaml`). The server's own clock is used (never the
kiosk's), in a fixed UTC offset.

| Schedule status | Meaning | Outcome |
|---|---|---|
| `permit` | Inside an allowed window, door allowed for the role | ALLOW |
| `grace` | Just outside a window (within `grace_minutes`) | STEP-UP VERIFICATION |
| `exception` | Role that always needs extra proof (visitor) | STEP-UP VERIFICATION |
| `unknown` | Person record or policy unreadable | STEP-UP (never ALLOW on its own) |
| `outside` | Outside hours, campus closed, or access expired | DENY |
| `zone_denied` | Role may not use this door | DENY |

- Rules per role (hours, doors), with per-person overrides (doors, validity dates) and a campus closed-dates calendar.
- The gate applies to **every** route to ALLOW: the biometric decision, a passed random challenge, an emailed code
  and AWS Face Liveness. An OTP therefore cannot bypass the schedule.
- Step-up verification resolves `grace` / `exception` cases; it can never override `outside` or `zone_denied`.
- Spoof, identity and quality failures are decided first and are never softened by the schedule.

### 10.2 Offline fail-safe mode
"Central" = the AWS services (DynamoDB gallery and audit log, Rekognition, SES). The kiosk runs its own copy of the
service (same code), so it keeps deciding when central is unreachable.

- **Detection:** a monitor probes central every few seconds; consecutive failures trip OFFLINE, the first success
  restores ONLINE and triggers a resync. A "simulate lost connection" switch exists for demos.
- **Never fails open:** any error, timeout or missing check still caps at REQUEST_VERIFICATION. If the browser loses
  contact with the kiosk service, the UI locks.
- **Safe local flow while offline:** local liveness and identity only, thresholds raised (`id_hi_bonus`,
  `live_hi_bonus`), and an **active challenge is required before ALLOW**. The schedule is still enforced from the
  cached policy. Cached data older than `max_cache_age_h` forces DENY. Emailed codes, AWS liveness, enrolment and
  deletion are paused.
- **Minimum cache, no raw biometrics:** no images are ever stored. The offline cache is the gallery of face
  *templates* (numeric vectors) needed for local matching, refreshed from central while online; people deleted
  centrally are removed from the cache on the next sync (revocation).
- **Audit while offline:** decision records (outcome, reasons, scores, schedule; no images, no templates) go to a local
  append-only journal and an outbox. On reconnect the outbox is pushed to DynamoDB automatically. Each record has a
  unique id used as the write key, so retries never duplicate, and the outbox survives restarts.

---

## 11. Measured findings (14 November 2026) and corrections

These come from the frozen recordings (130 clips, 3 consenting people, laptop webcam, phone-photo and phone-video
replays only; see `docs/TRAINING_WORKLOG.md`, `eval/artifacts/iso_report.md`) and from timing runs. They are preliminary
and descriptive; three people is not a basis for a generalisation, fairness or certification claim.

### 11.1 Correction to section 2 (spoof coverage)
Section 2 claims every spoof type is caught by at least two independent checks. **The recordings do not support
that.** Per-check AUC (live vs attack, 96 usable clips): anti-spoof model 0.998, phone/screen finder 0.515,
flat-surface test 0.561, screen-pattern test 0.500, natural motion 0.557. On this data the pretrained anti-spoof
model carries almost the whole liveness decision; the four heuristic checks separate live from attack barely better
than chance. They remain in the pipeline as vetoes and motion evidence, but should not be presented as independent
defences. Printed photos and masks were not tested at all.

### 11.2 Baseline accuracy (conditional liveness replay, identity assumed correct)
| | Held-out person (p03) | All three people |
|---|---|---|
| Phone photo accepted (ALLOW) | 0 of 12 | 0 of 41 |
| Phone video accepted (ALLOW) | 1 of 12 | 3 of 55 (5.5%) |
| Live person: immediate ALLOW | 5 of 14 | 25 of 34 |
| Live person: DENY | 0 of 14 | 0 of 34 |

One phone-video replay was accepted for each of the three people, so replayed video is a genuine weakness of the
passive one-second check (a replay contains real blinks and movement). Mitigations that exist: high-security doors
always require an active random challenge, which a recorded video cannot follow; the lockout; the quality gate.
Mitigation that does **not** exist: a random challenge on every entry, because it would not fit the two-second budget.

### 11.3 Trained fusion (inactive)
A logistic regression over the five signals, trained on one person and thresholded on another, was evaluated once on
the held-out person: it accepted 0 attacks but allowed 0 of 14 live clips and denied 5. The baseline therefore stays.
Likely contributing cause: four of the five inputs carry almost no signal (11.1). Nothing was tuned on the test person.

### 11.4 Latency (first frame sent to decision received)
- Local kiosk, 12-frame burst: median 1.83 s, worst 2.4 s over 10 runs, after fixing three causes:
  (a) the optional Rekognition lookup could hold every decision until the 1.8 s deadline when the network was slow; it
  now starts during capture and gets a 0.35 s grace, after which the local result stands (Rekognition can only hold an
  ALLOW back, never grant one); (b) face models and the phone finder now run on the GPU when present (4 ms vs 35 ms
  per frame); (c) the burst went from 16 back to 12 frames.
- Cloud copy through CloudFront: the server finishes about 0.24 s after the last frame, but the burst has to be
  uploaded over the venue's internet link, and measured end-to-end times were 3.4-6.2 s from this location.
  **The 2-second requirement is therefore only met by the local kiosk**, which matches the edge/central design:
  the laptop is the kiosk, AWS is the central side. The cloud URL is for HTTPS and phone demos.
- Browser encoding time on a real camera was not re-measured after the changes.

### 11.5 Additions adopted from an alternative implementation
Ideas adopted (re-implemented) from a reference implementation:
tamper-evident hash-chained audit log (`/api/audit/verify`), refusal to enrol a face already enrolled under another
ID, an admin access code on enrol/delete/policy/demo endpoints (`LIVENESS_ADMIN_CODE`), high-security doors that always
need extra verification and are closed while offline, and the APCER/BPCER/ACER result layout with per-check AUC.
Not adopted for lack of time: TOTP authenticator codes for offline step-up, occlusion detection, the separate admin
console, in-browser face tracking.

### 11.6 Anti-spoof gate (v2) and alternative liveness checks (evidence-driven consolidation)
**Alternative checks, tested before porting** (`eval/candidate_signals.py`, train and validation people only, so the held-out
person was never used to choose): their optical-flow flat-surface test was inconclusive on 53 of 66 clips (one-second bursts
contain little head motion); on the 13 clips where it could judge it scored AUC 0.80, too few to trust. Their screen-pattern
check was *inverted* on our data (AUC 0.04-0.46: live faces have more high-frequency energy than blurrier phone re-captures),
and their glare check scored 0.50-0.60. None was adopted as a decision signal; the code stays in
`backend/app/signals/flow_flatness.py` and `screen_glare.py` as inactive modules.

**Why replayed video got through (found in the same analysis):** on train and validation people the anti-spoof model scored
every live clip at 0.991 or higher and every attack at 0.782 or lower, a wide gap, yet two phone videos scoring 0.27 and 0.31
were ALLOWed. The fusion added five votes, and the other four are near-constant and lean "live" (phone finder reports 1.0
when it sees nothing, our screen-pattern check outputs 0.90 for everything, a video contains real blinks), so they outvoted
the one signal that works.

**Fix:** ALLOW now requires the anti-spoof score to be at least 0.95 (`liveness.antispoof_allow_min`), the log-odds midpoint of
that gap. The rule was fixed from p01 and p02 before p03 was evaluated. Anything between the hard-deny level and 0.95 goes to
step-up. (The earlier baseline numbers are kept in `eval/artifacts/iso_report_v1_baseline.md`.)

| Phone replays accepted (ALLOW) | v1 baseline | v2 gate |
|---|---|---|
| Held-out person p03: photo / video | 0 of 12 / 1 of 12 | 0 of 12 / 0 of 12 |
| All three people: photo / video | 0 of 41 / 3 of 55 | 0 of 41 / 0 of 55 |

**The cost is friction, and it did not transfer evenly.** Real people with an immediate ALLOW: p01 and p02 20 of 20, but p03
only 2 of 14 (v1: 5 of 14). For p03, 4 clips were quality failures (blur), 5 showed no blink or movement (the recorder gave no
blink prompt; the kiosk does), and 4 scored below the gate: only 6 of p03's 10 usable live clips reached 0.95 versus 20 of 20
for the other two people. A threshold set on two people therefore did not fully generalise to a third. It was deliberately
**not** retuned on p03; it needs data from further people before it is trusted. Printed photos and masks remain untested, and
the random-challenge step-up path has no recorded accuracy data. (Since the audit fixes the challenge path also respects
this gate: a passed challenge never turns a below-gate score into ALLOW; see 12.5.)

---

## 12. Step-up, admin view and consolidation (as built)

### 12.1 Step-up verification
A code is never enough on its own. When a face attempt matches a person but needs more proof (low liveness confidence, no
blink, a high-security door, a schedule grace period, offline mode), the server opens a short-lived (120 s) step-up for that
person **at that door**. Emailed and authenticator-app codes are accepted only inside such a step-up, the door is taken from
the face attempt (the client cannot switch doors), the step-up is consumed on success, and three wrong codes lock the person
out for a minute. This closes the earlier gap where an emailed code could grant access without any face attempt. A code
still passes through the schedule gate, so it cannot open a door outside the person's hours.

- **Authenticator app (TOTP, RFC 6238)**: standard library only, checked against the RFC reference vectors, +/-30 s clock skew,
  single use per time step. It needs no network, so it is the offline second factor. The secret is encrypted at rest like the
  face templates and is shown once as a QR code when an admin sets it up.
- **Random challenge**: two random actions from {turn left, turn right, blink twice}, with a 3-2-1 countdown cue and 3 s to act
  (cue pattern adapted from a reference kiosk). Its accuracy has not been measured; no active-challenge recordings exist.
- **Emailed code (SES)** and **AWS Rekognition Face Liveness** remain, and are paused while offline.
- Face-only (1:N) lookups work too: codes are tied to the person the face check identified, not to a dropdown choice.
- **Liveness before codes**: a code proves who someone is, not that they are live. If the face attempt failed the anti-spoof
  gate or a veto, codes are refused until the random challenge (or AWS Face Liveness) has passed for that person, so a
  photo plus a stolen code cannot open a door. Challenge and authenticator both work offline.
- **What a passed challenge settles**: only `liveness:no_motion_evidence` and `liveness:low_confidence`. It never overrides
  the anti-spoof gate, a veto, a missing check or an identity doubt (low confidence, ambiguous, Rekognition disagreeing).

### 12.2 Admin view
Admin-only (admin code, lockout): the **People** tab lists enrolled people with role, door overrides, access validity dates and
authenticator status; an admin can change role, doors and dates, set up or reset an authenticator (QR shown once) or delete a
person everywhere. The **Audit** tab shows recent decisions (metadata only) and verifies the hash chain. Secrets and templates
are never returned by any admin endpoint. Edits that need the central server are paused while offline.

### 12.3 Consolidation
Documents moved under `docs/`; the two checks that did not help (flatness by optical flow, screen pattern/glare) moved to
`backend/app/signals/experimental/` as inactive reference code; one README describes the system as built; `.env.example`
lists every setting; `python deploy/deploy_aws.py update` ships new code to a running server.

### 12.5 Audit fixes
- Boot without a connection starts in OFFLINE fail-safe mode (it used to run as "standalone", i.e. permissive, until
  restart); DynamoDB and Rekognition reconnect on their own.
- Gallery writes to DynamoDB are synchronous; an unconfirmed change is kept in `gallery.pending.json` and retried on every
  sync, and the central copy can neither overwrite nor undo it (a failed delete used to come back within a minute).
- Access validity dates are validated as dates (an unreadable one denies); they used to be compared as text.
- Admin: no code = this machine only; per-caller lockout (a single shared lockout let anyone lock the admin out); the
  list of enrolled people is admin-only. Face-attempt lockouts key on the claimed ID, the device and the identified person,
  not on the client-chosen `client_id`.
- Enrolment socket: admin code checked before any frame; frame size/count limits; JPEG decoding off the event loop.
- Frozen-input rule: a burst where fewer than half the frame pairs change is a still (live clips: at least 93%); the old
  "every pair identical" rule was beaten by a single jittered frame.
- 1:1 claims must beat every other enrolled person by the identity margin. Plaintext central templates are refused.
  Authenticator replay history survives restarts. The audit log detects a cut-off tail.
- Deployment: secrets in SSM Parameter Store (not user data or the unit file), refused without strong secrets, narrower
  DynamoDB permissions, `update` stages the bundle and fails loudly; runtime dependencies pinned to the tested versions.

### 12.6 AWS made optional
- Opt-in with `LIVENESS_AWS=1` (a cloud deployment is on automatically). Credentials alone no longer switch it on, which
  replaces the "central configured = credentials exist" rule of 12.5. With AWS on, an unreachable central service still
  means OFFLINE fail-safe mode.
- Off: no `boto3` import or install, local gallery as master (never "stale"), no emailed codes, Face Liveness or
  Rekognition cross-check, and the UI does not offer them. There is no independent copy of the audit log.
- Gallery changes made while off are journalled in `gallery.pending.json` and applied to the central copy if AWS is
  switched on again, so a delete or revocation still sticks. Not yet verified against live AWS.

### 12.4 Still open
More people are needed to re-check the 0.95 anti-spoof gate; printed photos and masks are untested; the step-up challenge and
a genuine network cut have no measurements; the UI was built and compiled but not visually checked on a real camera in this
round; local AWS credentials are temporary and expire. Injected recordings (script or virtual camera) cannot be told from
a camera by the frames alone; only the random challenge defends against them, and it is not required on every entry.

---

## 13. Identity error rates, clip importer and results tab (after reviewing a reference implementation)

The reference implementation imported our recorder's clips into its evaluation and recalibrated its thresholds on the
train and validation people. Two things carried over to us: they too found that a heuristic fused score leaks phone replays (they
raised their allow threshold from 0.65 to 0.90 because replays reached 0.87), which matches our anti-spoof gate (11.6); and they
loosened their blur cutoff because sharp 640-px webcam faces measured below the old limit. Our own blur cutoff (40) produced 4 of
the held-out person's 14 live clips as unusable, but our evidence for relaxing it is only on that held-out person, so it is **not
changed**; it should be re-checked when more people are recorded. Their occlusion thresholds are not relevant (no occlusion check here).

### 13.1 Identity error rates (new: `eval/identity_report.py`)
Evaluation gallery approach adapted from the reference implementation: each person is enrolled in memory from their first usable live clip and every
other live clip is a genuine attempt and, against each other person's template, an impostor attempt.

| Measure (3 people, 27 genuine, 54 impostor attempts) | Result |
|---|---|
| Impostor accepted at the ALLOW threshold (0.45) | 0 of 54 (95% CI 0-7%) |
| Real person not immediately matched | 0 of 27 (0-12%) |
| Face-only lookup ranks the right person first | 27 of 27 |
| Score ranges | real 0.69-0.97, impostors 0.04-0.33 |

This was the first identity measurement we had, and it exposed a flaw in a provisional value: the floor below which a face is
denied (`identity.id_lo`, 0.30) sat inside the impostor range, so 4 of 54 impostors (7.4%) would have opened a step-up for the person
they resembled (which could be used to spam that person with emailed codes or trigger lockouts). It is now 0.40 (0 of 54), still
far below the lowest real score. Caveats: identity thresholds were set using all three recorded people (the held-out protocol applied
to liveness only), enrolment from one short clip is harsher than the kiosk's multi-pose enrolment, and 3 people is a small sample.

### 13.2 Clip importer (new: `eval/import_clips.py`)
Merges zips of clips recorded on other machines, cameras or people with the recorder's validation plus archive safety checks
(consent, safe names, size limits, JPEG validity, timestamps, content hash, no person or session in two splits; a bad clip is
rejected whole; re-import changes nothing). This is how the 0.95 gate gets tested on more people and other cameras.

### 13.3 Results tab
Admin-only tab showing the liveness table (held-out person and pooled, with 95% intervals), the per-check AUC and the identity
numbers, always next to their caveats. The data comes from the two report files; a deployment bundles those aggregate files
(no images, no face data).
