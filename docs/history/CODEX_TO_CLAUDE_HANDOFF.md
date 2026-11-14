# Handoff to Claude — custom liveness fusion

## User goal and constraints

Continue the HID hackathon project in `C:\Users\AbhiDS\Documents\HIDHack`.
User wants an original trained liveness model to complement the existing pretrained models.
Agreed first step: train a fusion classifier over the existing signal features, measure against
the manually weighted baseline, and activate only if evidence supports it. Deadline: **15:00 IST,
14 November 2026**. User explicitly requested documenting all work in Markdown.

Read `docs/TRAINING_WORKLOG.md` and `eval/README.md` for implementation history and commands.
Do not restart recording or rebuild the workflow. Collection and initial training are complete.
User has now explicitly handed continuation back to Claude.

## Exact stopping point

1. All active recordings extracted and quality-reviewed.
2. Dataset frozen at **`eval/data/frozen-v1/features.jsonl`** with `manifest.json` beside it.
3. **130 total records**, including original quality failures; preserve those in evaluation.
4. Trained **`eval/artifacts/fusion_candidate.json`** successfully.
5. **Held-out TEST evaluation has NOT run.** `eval/artifacts/report.json` does not exist.
6. **No trained model activated or deployed.** Existing kiosk uses baseline unless an environment
   override was set independently; this session never set one in the backend's environment.
7. No commits/pushes or AWS resource mutations made during this implementation.

### Immediate next command

From the project root, using the existing Python environment:

```powershell
python eval/evaluate.py --features eval/data/frozen-v1/features.jsonl
```

This compares the frozen candidate and baseline on p03, writes `eval/artifacts/report.json` and
`eval/artifacts/report.md`. Read both, summarize honestly, append findings to the worklog.
**Do not tune thresholds or retrain based on this TEST result.** Further model selection needs
validation-only work and fresh held-out data before another claimed test result.

## Training result already measured

- Schema: `hid-fusion-v1`.
- StandardScaler + balanced logistic regression, C=0.1, seed=42, max_iter=2000.
- Fit time: **2.90 ms**, CPU (excludes collection and feature extraction).
- TRAIN: **34 usable clips**, **23 excluded** because unusable/frozen/missing checks.
- Validation-only selected ALLOW threshold: **0.5**.
- DENY threshold retained from provisional baseline: **0.35**.
- Validation: **4/10 live clips ALLOW**, **0/25 recorded attack clips ALLOW**.
- These are validation observations, not independent test accuracy or probability calibration.
- Artifact status: `candidate_not_activated`.
- Dataset SHA256: `9619ef40e9a9837239e5589ad179f9efe46c9838d137956063f6d18468b7a427`.
- Extractor fingerprint: `c0fb87a203c02877f9148b77d3e45ec9e8f62faa63274a7dd4b205477a4a4e38`.

The classifier replaces only the liveness score. Existing quality, hard-spoof, identity,
motion-evidence, missing-check, schedule and offline guards still apply. Validation's low live
ALLOW count may be caused partly by existing guards; inspect validation only if investigating.
Never promise improvement before the test comparison.

## Collection and split assignment

| Person | Split | Recorded live / photo / video | Usable live / photo / video |
|---|---|---|---|
| p01 | TRAIN | 10 / 19 / 28 | 10 / 14 / 10 |
| p02 | VALIDATION | 10 / 10 / 15 | 10 / 10 / 12 |
| p03 | TEST | 14 / 12 / 12 | 10 / 10 / 10 |

Recorded totals: TRAIN 57, VALIDATION 35, TEST 38 = **130**.
Usable means at least four good frames, not frozen and all five checks available.
Some usable clips contain rejected frames; do not claim every usable clip has 16 good frames.

- Each clip: 16 JPEG frames at about 66 ms intervals, captured through actual laptop webcam.
- Raw recordings: `eval/data/clips/<clip_id>/metadata.json` + JPEGs.
- Feature cache: `eval/data/features.jsonl`; **use frozen-v1 for the experiment**, not this mutable cache.
- People, sessions and exact content are checked for cross-split leakage.
- No printer: printed-photo and mask performance unmeasured.
- Three people only: preliminary experiment, no generalization/fairness/certification claim.
- Operator confirmed consent; clips remain local and gitignored. Event-end cleanup required.
- Preserve quality-failure records; they represent recapture/friction. Do not filter them out of TEST.
- Quality/availability checks were inspected during collection. No candidate/baseline TEST decisions
  have been inspected so far.

### User-requested exclusions/corrections already handled

- Initial two recordings archived under `eval/data/restart-backup-*` when user restarted.
- Middle trial clip `39da1a22f50041d79f73135a6c6e3165` excluded under
  `eval/data/excluded-by-user/`; absent from active features.
- Four p01 clips corrected from photo to video, per explicit user instruction:
  `8ac0cd7096b5479fb64aaae6adf14978`, `b15bfbf2463d465a8882d10270f48bd2`,
  `238c283d243f4b4597908473c9a5de35`, `9c1488340c6d43538a2099d56ef79a52`.
- p03 clip `f4fdd5833bca42cd858c61cc81be9c73` corrected from photo to video.
- Original metadata and correction histories retained locally. Raw JPEGs unchanged.
- Do not infer additional relabeling from motion; use operator labels.

## Files implemented/changed

- `eval/record.py`, `eval/recorder.html`: separate loopback-only capture UI, consent, scenarios,
  per-person/session split enforcement, countdown, framing guide and saved counts.
- `eval/extract.py`: local model features; no enrolled-gallery access, identity enrolment or AWS clients.
  Normalizes numpy scalar values to JSON primitives (a detected YOLO confidence exposed float32).
- `eval/common.py`: paths, JSON helpers, signal replay, schema/consent/split/content validation.
- `eval/train.py`: train-only fitting/scaling, validation-only threshold selection, JSON export parity.
- `eval/evaluate.py`: frozen snapshot checks, conditional-liveness comparison, JSON/Markdown reports.
- `eval/requirements.txt`: sklearn 1.7.2, already installed.
- `backend/app/learned_fusion.py`: versioned 19-feature extraction and JSON logistic inference,
  feature/weights/config/runtime fingerprint and artifact validation. No pickle runtime dependency.
- `backend/app/config.py`: opt-in `HID_FUSION_MODEL` loading; incompatible/corrupt requested model
  disables automatic ALLOW. It does not silently fall back to baseline ALLOW.
- `backend/app/fusion.py`: opt-in learned score; existing decision guards retained.
- `backend/app/main.py`: `/health` adds baseline/trained/invalid fusion status.
- `.gitignore`: ignores eval data/artifacts and optional trained backend artifact.
- `README.md`: links to workflow/worklog.
- `backend/tests/test_training_workflow.py`: synthetic workflow/safety/regression tests.
- `TRAINING_WORKLOG.md`: implementation, tests, all recording reviews and label corrections.

## Verification already done

- Full targeted workflow + existing policy/offline suite: **42 passed** before the final scalar fix.
- After scalar fix: **22 training-workflow tests passed** (one new regression test).
- To verify the combined current suite if needed:

```powershell
python -m pytest backend/tests/test_training_workflow.py backend/tests/test_policy_offline.py -q
```

- HTTP recorder, token/origin protection, served JS syntax, train/evaluate CLIs on synthetic fixtures,
  export parity, absent TEST influence, leakage rejection, malformed artifacts, quality/missing/spoof
  guard retention tested. Synthetic results are not biometric accuracy.
- Actual local models were exercised on real recordings for extraction and on synthetic noise for no-face wiring.
- Browser tool host unavailable; page was not visually verified by agent. User successfully recorded through it.
- Feature extraction is sequential offline processing. **Not end-to-end kiosk latency.** Reports explicitly
  exclude capture/network/rendering/identity from fusion timing; two-second requirement still unproven.

## Running processes / environment

- Recorder: **http://localhost:8078**, hidden Python process originally PID **11200**.
  Logs: `eval/data/recorder.stdout.log`, `recorder.stderr.log`.
- Existing backend was observed as Python `run.py`, PID **34068**; not restarted or modified in memory
  by this session. Check actual state before relying on IDs.
- Laptop: Intel Core Ultra 9 285H, RTX 5070 Laptop GPU (~8 GB); torch 2.10.0+cu128, CUDA available.
- sklearn 1.7.2 installed. Fusion training uses CPU; no installation needed.
- `.env` contents were never displayed. Do not expose credentials.
- No training/extraction process should be running now: last training command completed successfully
  before the user requested this handoff. Verify processes if necessary; do not stop unrelated processes.

## Important interpretation / promotion limits

Evaluation replays liveness assuming perfect identity matching. It does not measure identity FAR/FRR,
full access-system security, schedule/step-up correctness or demographic fairness. Report ALLOW,
VERIFY and DENY separately; VERIFY is not an accepted spoof. Report raw counts and small-sample limits.
Approximate Wilson bounds assume independent clips, which these repeated captures are not.

Do not activate/deploy just because training succeeded. If results are inconclusive/worse, keep baseline.
If supporting a local trial, follow activation/rollback instructions in `eval/README.md`, preserve the
frozen model/data and measure real browser-to-result latency. Explicitly log any activation/deployment.

Existing pre-training issues remain outside this change: OTP can grant access without being bound to
a prior biometric attempt; full request deadline not enforced; administrative/demo endpoints lack auth;
gallery sync can interpret failed fetches as empty results. Do not claim trained fusion fixes these.

## Git / project context

Branch `main`, original HEAD `35fae47` (no new commits made). Worktree contains all implementation
changes above, untracked `eval/`, worklog and learned module/tests. `AdditionalChallenges.jpeg` was
already untracked; do not remove it. Data/artifacts are intentionally gitignored.

Original project: local MiniFASNet V2 + V1SE, YOLOv8n, InsightFace detector/landmarks and MobileFaceNet
ArcFace; heuristic flatness/moire/motion; AWS Rekognition identity cross-check and Face Liveness
step-up, DynamoDB, SES; React/Vite kiosk, EC2 + CloudFront deployment. Review original docs and
Claude's transcript for older context, but treat historic claims as unverified current state.
