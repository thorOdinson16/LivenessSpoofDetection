# Local recording and trained liveness fusion

Run all commands from the project root in PowerShell, using the existing Python environment.

## 1. Record (participants needed)

```powershell
python eval/record.py
```

Open **http://localhost:8078**. Click **Enable camera** and allow webcam permission.
If another application holds the camera, close its camera view first.

Use these assignments BEFORE collecting:

| Person depicted | Session | Split | Clips |
|---|---|---|---|
| p01 | p01-session1 | train | 10 live, 10 phone-photo, 10 phone-video |
| p02 | p02-session1 | validation | 10 live, 10 phone-photo, 10 phone-video |
| p03 | p03-session1 | test | 10 live, 10 phone-photo, 10 phone-video |

Get explicit consent from EACH participant, including consent to use their photo/video for replay attacks.
The checkbox records the operator's confirmation; it is not a replacement for asking them.
Use pseudonyms. The participant ID is the face depicted, not whoever is holding the phone.

Each click has a 3-second countdown and records 16 JPEG frames at approximately 15 fps,
matching the ordinary kiosk burst. We previously discussed 3–5-second clips; the recorder
instead uses a 3-second preparation period plus a roughly 1-second burst to match inference.
The stored timestamps are taken at image capture, before JPEG encoding.

- Live: face camera, blink naturally, vary distance/lighting/head movement.
- Phone-photo: show that person's photo to the webcam, vary phone angle, brightness and distance.
- Phone-video: play a video of that person blinking/turning, and film the SCREEN with the webcam.
- Vary recording conditions within every class. Avoid recording all live clips in one background and all attacks in another.
- Separate clicks are separate clips, but remain correlated when collected together. More independent people/devices/sessions are better than many almost-identical clips.
- Friends' submitted videos are replay source material; they do not substitute for a live kiosk recording.
- No printer: printed-photo and mask performance stay unmeasured.
- Keep a person/session in one split. The server enforces this. Do not change IDs to bypass it.
- Do not use test results to tune the model. A new development cycle needs fresh test data.

The page shows counts. Data is saved under `eval/data/clips/<random-id>/` and ignored by git.
It never enrolls anyone, reads AWS keys or sends email. It listens only on loopback, not the LAN.
It cannot record from a separate phone browser; the phone is the attack display for the laptop webcam.

## 2. Extract

```powershell
python eval/extract.py
```

This loads the local detector/landmarks and all five signal checks. It does not open the enrolled
gallery, compute identity matches or construct AWS clients. Weights must already be installed;
the upstream detector/YOLO loaders may try to download missing weights.
One feature row per whole clip goes to `eval/data/features.jsonl`. No frame-level random splitting.
Quality failures and frozen frames are retained for evaluation. They are excluded from fitting.
Failed/missing checks are recorded and cannot produce an ALLOW in the replay or trained runtime.
Extraction is sequential and unbounded by the kiosk deadline so its duration is NOT an end-to-end latency benchmark.

Features: five signal scores, five missing indicators, anti-spoof minimum real score,
device confidence, planar residual/conclusiveness, moire peakiness, blink count, eye-ratio range,
nose movement and head rotation. Identity, participant IDs, scenario labels and splits are not model inputs.

## 3. Train and freeze

```powershell
# Already installed on this laptop. For another environment:
# python -m pip install -r eval/requirements.txt
python eval/train.py
```

Fits a regularized, balanced binary logistic classifier (C=0.1, seed=42).
Scaling and coefficients are fitted on TRAIN only. At least five usable clips per class are required.
The ALLOW threshold is selected on VALIDATION only: zero observed attacks allowed, then maximum
live acceptance, with the higher threshold chosen on ties. Zero observed errors does not prove zero risk.
The provisional baseline DENY threshold is retained; the score is not independently probability-calibrated.
TEST signal values do not participate in fitting or threshold selection.

Exports portable coefficients to `eval/artifacts/fusion_candidate.json`, without pickle or sklearn
as a production dependency. Exported probabilities are checked against sklearn before saving.
The artifact records feature schema, extraction fingerprint, participants, dataset hash and fit time.

## 4. Evaluate once on held-out people

```powershell
python eval/evaluate.py
```

Produces `eval/artifacts/report.json` and `eval/artifacts/report.md` comparing baseline and candidate.
Reports all outcomes per scenario, attack acceptance, live rejection/friction and verification rate.
Untested scenarios are explicitly marked. Confidence bounds are approximate because clips are correlated.
This is **conditional liveness evaluation**, assuming identity matches and ignoring access schedules
and step-up. It is NOT identity FAR/FRR, full access-system security testing or ISO certification.
Small numbers of people cannot establish demographic fairness or unseen-device generalization.
Fusion-only replay timing is labelled separately. Browser capture-to-result p50/p95 must be measured
on the real kiosk before making a two-second claim; that measurement is still outstanding.

## 5. Review before activation

The tools do not enable the candidate or deploy anything. Inspect held-out errors and compare
spoof acceptance and live friction. Keep the baseline if results are inconclusive or worse.
With only one held-out person, any improvement is preliminary.

If evidence supports a local trial, explicitly set an absolute artifact path and restart the backend:

```powershell
$env:LIVENESS_FUSION_MODEL = (Resolve-Path eval/artifacts/fusion_candidate.json).Path
python backend/run.py
```

Stop the existing backend before starting another on port 8077. The startup configuration verifies
the feature code/weights/runtime/threshold fingerprint; a mismatch or corrupt model disables automatic
ALLOW rather than silently falling back. Do not combine a trained artifact with `calibrated.yaml`.
The model replaces only the liveness score; existing quality, spoof flags, identity, motion evidence,
missing checks, schedule rules and offline bonuses still apply. Existing step-up/OTP weaknesses
listed in the worklog are not fixed by training. Runtime activation is not proof of full-system safety.

Rollback in the shell used to start the backend, then restart:

```powershell
Remove-Item Env:LIVENESS_FUSION_MODEL -ErrorAction SilentlyContinue
```

## Retention

Keep data local and access limited. When finished, delete `eval/data/` (JPEGs, metadata and derived
features), `eval/artifacts/` (trained model and participant-labelled reports), and any copies/exports.
These tools do not implement scheduled deletion. Retaining an artifact instead requires separate
agreement. No cleanup is performed automatically during this task.


## ISO-style results table

`python eval/iso_report.py` replays the baseline decision over the frozen clips and writes
`eval/artifacts/iso_report.md`: APCER per attack type, BPCER, ACER, live friction, and a per-check AUC, with
95% Wilson intervals. It changes no threshold and is descriptive only.


## Signal experiments

`python eval/candidate_signals.py` (with `PYTHONPATH=backend`) compares candidate liveness checks on the **train and validation people only**; the held-out person is excluded unless `--include-test` is passed after the decision rule is frozen. Its result for the teammate's flatness, screen-pattern and glare checks is in docs/SYSTEM_DESIGN.md section 11.6.


## Identity error rates

`python eval/identity_report.py` (with `PYTHONPATH=backend`) enrols each recorded person in memory from their first usable live clip,
then tests every other live clip as a genuine attempt and as an impostor attempt against each other person. It writes
`eval/artifacts/identity_report.md/.json` (false accept, false reject, 1:N rank-1, score ranges, 95% intervals). Nothing touches the
real gallery or AWS. Single-clip enrolment makes false rejects pessimistic.

## Importing clips recorded elsewhere

More people and more cameras are the most useful next data. A zip in the recorder's format (`clips/<id>/00.jpg..15.jpg` +
`metadata.json`) from another machine can be merged with `python eval/import_clips.py clips.zip` (add `--dry-run` to only validate).
Every clip is checked for consent, safe names, size limits, JPEG validity, timestamps, content hash and the rule that one person or
session never appears in two splits; a bad clip is rejected whole. Use a unique participant id per real person across machines, then
re-run `python eval/extract.py` so all rows come from one extractor version.
