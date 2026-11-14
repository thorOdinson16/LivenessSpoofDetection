# Custom liveness fusion: implementation and experiment log

## Scope agreed on 14 November 2026

- Deadline: 15:00 IST; initially three consenting participants, no printer.
- Train a small classifier over existing liveness signals. Keep face detection and identity pretrained.
- Record live, phone-photo and phone-video attacks through the kiosk camera.
- Store recordings locally, temporarily, with each participant's explicit consent. Do not upload clips to AWS or commit them.
- Hold people out between train, validation and test. With three people this is a preliminary experiment, not evidence of broad generalization.
- Existing kiosk remains the default. No deployment or model activation until measured evidence supports it.

## Hardware verified

- Intel Core Ultra 9 285H.
- NVIDIA RTX 5070 Laptop GPU, approximately 8 GB VRAM.
- Python environment: torch 2.10.0+cu128, CUDA available; scikit-learn 1.7.2.
- Fusion fitting uses CPU. GPU image-model fine-tuning is optional later work, not part of the initial implementation.

## Initial findings

- `eval/` was empty. Existing fusion uses manually selected weights and provisional thresholds.
- Model weights exist locally. No recorded training dataset has been collected for this experiment.
- Prior transcript claims are historical; no current accuracy or cloud deployment status has been independently established.
- Known existing gaps outside this training change include OTP not bound to a biometric session, incomplete end-to-end deadline enforcement, unauthenticated administrative endpoints, and gallery sync error handling. Training does not fix these.

## Implementation progress

- Added `eval/record.py` and `eval/recorder.html`: loopback-only recorder at localhost:8078,
  explicit camera activation, consent confirmation, 3-second countdown, 16-frame bursts, scenario/condition
  metadata, per-person/session split enforcement, saved counts and camera stop control.
- Recording format: JPEG frames plus atomic metadata commit in `eval/data/clips/<random-id>/`.
  The recorder stores capture timestamps before JPEG encoding and rejects oversized, invalid or slow captures.
  Writes require a local Origin and a per-process token; raw recordings are not served by HTTP routes.
- Changed the initially discussed 3–5-second clip proposal to a 3-second preparation countdown plus roughly
  1-second recording, matching the ordinary kiosk's 16-frame/66-ms burst.
- Added `eval/extract.py`: runs the existing detector/landmarks and five signal checks directly,
  without opening the gallery, enrolling people, computing identity matches or constructing AWS clients.
  Sequential extraction deliberately avoids deadline truncation and is NOT a kiosk latency benchmark.
- Added `backend/app/learned_fusion.py`: shared 19-feature schema and portable JSON logistic inference.
  Missing scores have neutral values plus missing indicators. Non-finite inputs/predictions are rejected.
  Artifacts are bound to source/weights/configuration and numerical-runtime versions via a fingerprint.
- Added `eval/train.py`: train-only scaling and regularized balanced logistic regression; validation-only
  selection of the ALLOW threshold. TEST inputs do not affect coefficients or threshold.
  At least five usable clips per class are required for fitting; no claim that this is sufficient for reliability.
  JSON export is numerically checked against sklearn before saving. No pickle-based runtime loading.
- Added `eval/evaluate.py`: frozen-dataset held-out comparison, per-scenario outcomes, attack acceptance,
  live denial and non-ALLOW rates, verification rate, approximate Wilson upper bounds, explicitly untested
  scenarios, JSON + Markdown reports, and timing scope labels. Identity is assumed correct in this replay:
  this is conditional liveness evaluation, not end-to-end access-system validation.
- Added optional `HID_FUSION_MODEL` startup loading. Unset means the existing baseline is used.
  Explicitly requested invalid/incompatible models cap decisions instead of silently falling back to ALLOW.
  Existing quality/spoof/identity/motion/missing-signal guards and policy/offline gates remain in place.
  No artifact has been enabled. `/health` now reports baseline/trained/invalid fusion status.
- Added `eval/README.md`: recording protocol, commands, evaluation limitations, optional activation/rollback,
  and event-end data-retention instructions. Added links from the project README.
- Ignored `eval/data/`, `eval/artifacts/` and the optional backend trained artifact in git.
- Added `eval/requirements.txt` pinning the already-installed scikit-learn 1.7.2 for training only.
  No package installation was needed; production inference does not require sklearn.

## Verification completed

- `python -m pytest backend/tests/test_training_workflow.py backend/tests/test_policy_offline.py -q`:
  **42 passed**, final measured run 8.17 seconds. The new fixtures are synthetic software inputs only.
- Tests cover person/session/content leakage, consent enforcement, corrupt features, no TEST influence on
  fitting/thresholds, JSON export/load, malformed artifacts, feature-fingerprint mismatch, missing checks,
  quality failure, hard-spoof flags, non-finite predictions, record validation, HTTP Origin/token protection,
  train/evaluate CLI round-trip, immutable feature snapshot checks, and separate VERIFY/DENY accounting.
- Existing policy/offline tests pass. Existing face-photo smoke tests and live-cloud E2E scripts were not run:
  this verification uses no existing person's biometric image, enrolment, email or cloud mutation.
- All four CLI `--help` commands run successfully. `git diff --check` passes (only the existing Windows
  line-ending policy emits a conversion notice).
- Recorder HTTP GET returns 200, template token is substituted, initial counts are empty.
  `node --check` passes for the actual served recorder JavaScript.
- Actual installed InsightFace/MiniFASNet/YOLO extraction was exercised on 16 generated noise JPEGs in
  a temporary directory. Result: 19 features, zero good face frames, no signal exceptions, approximately
  727 ms extraction after initialization. This proves wiring/no-face behavior ONLY, not face accuracy or
  end-to-end latency. Temporary synthetic inputs were removed by the test context.
- Attempted browser visual inspection using the computer-use tool. Its browser access host is unavailable.
  No visual browser/camera flow has been verified; this limitation is explicit. HTTP and JS checks are complete.

## Local process and operator handoff

- Started the recorder hidden with Python, PID **11200**, listening on loopback port **8078**.
- URL: **http://localhost:8078**. Nothing records until the operator enables the camera and clicks Record.
- Final readiness check: HTTP 200, zero saved participant clips, no candidate artifact yet.
- Logs: `eval/data/recorder.stdout.log` and `eval/data/recorder.stderr.log` (gitignored).
- Assign p01/train, p02/validation, p03/test before recording. Target 10 live, 10 phone-photo and 10
  phone-video clips per participant. Ask each participant for consent, then confirm it in the page.
- User was informed they can start collection while final software checks complete.
- No changes were deployed, no git commits/pushes were made, no enrolled people were changed, no AWS
  resources were queried or modified, and `.env` contents/credentials were not displayed.

## Remaining work requiring recordings

1. Collect consented participant bursts using the recorder.
2. Run extraction; inspect quality/check availability and collect replacements where needed.
3. Fit candidate on TRAIN, select threshold on VALIDATION, evaluate frozen TEST once.
4. Report descriptive improvement/regression and error examples. Keep baseline if evidence is inconclusive.
5. If local activation is justified, run a real camera check and measure full browser-to-result latency.
6. Broader people/devices, printed attacks, masks, calibration and real outage validation remain future work.

The current tools do not automatically retrain, watch private recordings or enable/deploy a candidate.
Recordings and derived artifacts require event-end cleanup; no scheduled deletion job was installed.

## References checked

- [LogisticRegression 1.7](https://scikit-learn.org/1.7/modules/generated/sklearn.linear_model.LogisticRegression.html): binary coefficient export, class ordering, balanced class weights.
- [StandardScaler 1.7](https://scikit-learn.org/1.7/modules/generated/sklearn.preprocessing.StandardScaler.html): train-only scaling and portable inference formula.

## Experiment status

**No participant-trained production model, accuracy results or promotion decision yet.** Synthetic software tests must never be presented as biometric performance. Collection is the next dependency.

## User-requested recording restart
Moved the two initial clips into a local gitignored restart backup under eval/data/. They are excluded from extraction/training. No clips were permanently deleted. Recorder counts were checked after the move. Backup recordings remain subject to event-end cleanup.

## First participant capture review
Checked 30 consent-confirmed p01/train clips: 10 live, 10 phone-photo, 10 phone-video; 16 frames each, unique contents, capture spans 990-1005 ms. Ran real feature extraction locally on all 30; per-clip signal runtime is offline extraction, not end-to-end latency.
- live: 10 saved, 10 quality-usable, 10 eligible for fitting; frame-level quality reasons {}.
- phone_photo: 10 saved, 5 quality-usable, 5 eligible for fitting; frame-level quality reasons {'too_close': 83, 'face_cut_off': 15}.
- phone_video: 10 saved, 0 quality-usable, 0 eligible for fitting; frame-level quality reasons {'too_close': 144, 'face_cut_off': 96, 'no_face': 16}.
No clips removed or thresholds relaxed. Added a dashed oval/framing hint to recorder; verified updated HTML served and JavaScript syntax passed. Reports saved in gitignored eval/artifacts/collection_quality.md and .json. Need properly framed additional phone attacks, then separate validation/test participants. No model trained or activated.

## User-excluded middle trial clip
Of the three new p01 phone-video clips captured at 12:34:15, 12:34:23 and 12:34:37 IST, moved the middle clip (39da1a22f50041d79f73135a6c6e3165) into gitignored eval/data/excluded-by-user/. It is excluded from extraction/training; not permanently deleted. Checking only the first and third trial clips.
Trial results: first and third new phone-video clips each have 16/16 good frames, no quality reasons and all five checks available. Both are usable for fitting. Merged their features with the original 30 records; current active dataset contains 32 clips. Middle clip is absent from active clips and feature rows. Need 8 further well-framed phone-video clips for 10 usable video examples.

## Additional p01 recordings checked
Extracted 9 newly saved clips and merged features after split/schema validation. Current usable counts: [{"scenario": "live", "recorded": 10, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_photo", "recorded": 10, "usable": 5, "remaining_to_10": 5}, {"scenario": "phone_video", "recorded": 21, "usable": 3, "remaining_to_10": 7}]. Middle clip previously excluded remains outside active dataset. No trained model or activation.

## Additional phone-photo quality review
Checked 5 newly recorded phone-photo clips with local models and merged validated feature rows. Current p01 counts: [{"scenario": "live", "recorded": 10, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_photo", "recorded": 15, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_video", "recorded": 21, "usable": 3, "remaining_to_10": 7}]. Existing clips retained; no model trained or activated.

## Operator-corrected scenario labels
User confirmed the newest four clips are phone-video replays mistakenly recorded under phone-photo. Relabeled only 238c283d243f4b4597908473c9a5de35, 8ac0cd7096b5479fb64aaae6adf14978, 9c1488340c6d43538a2099d56ef79a52, b15bfbf2463d465a8882d10270f48bd2 from phone_photo to phone_video; binary spoof label remains 0. Raw JPEGs, participant and split unchanged. Original metadata and correction reason preserved in gitignored eval/data/last_four_video_relabel.json and metadata correction histories. Any cached feature labels were updated. Earlier four new phone-photo-labelled clips were left as entered.

## Relabeled phone-video quality review
Checked all four operator-relabeled clips using local models. Results: [{"clip_id": "8ac0cd7096b5479fb64aaae6adf14978", "good_frames": 16, "quality_ok": true, "reasons": {}}, {"clip_id": "b15bfbf2463d465a8882d10270f48bd2", "good_frames": 16, "quality_ok": true, "reasons": {}}, {"clip_id": "238c283d243f4b4597908473c9a5de35", "good_frames": 16, "quality_ok": true, "reasons": {}}, {"clip_id": "9c1488340c6d43538a2099d56ef79a52", "good_frames": 16, "quality_ok": true, "reasons": {}}]. Merged validated feature rows. Current checked p01 counts: [{"scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_photo", "checked": 15, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_video", "checked": 25, "usable": 7, "remaining_to_10": 3}]. Four other recent phone-photo-labelled clips remain unprocessed; no model trained or activated.

## Latest three phone-video clips
Checked newest three p01/train phone-video clips: [{"clip_id": "de5c3bbf043145b187c51f61342d32ea", "good_frames": 16, "quality_ok": true, "reasons": {}}, {"clip_id": "3e562e1008a34d15950a7e9d1d5f2b7b", "good_frames": 16, "quality_ok": true, "reasons": {}}, {"clip_id": "9e71ab7457e34effbc52c1165b6dbb9e", "good_frames": 16, "quality_ok": true, "reasons": {}}]. Merged validated features. Current usable counts: [{"scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_photo", "checked": 15, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_video", "checked": 28, "usable": 10, "remaining_to_10": 0}]. Validation and test participants are still required before model fitting/evaluation.

## Validation/test live and photo quality review
Checked 44 previously unprocessed active clips, including four outstanding training photo clips. Labels/consent and participant splits were checked. Merged all extracted features after schema and leakage validation. Quality and availability only: no held-out model predictions/outcomes inspected and no classifier fitted. Counts: [{"participant": "p01", "split": "train", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0, "failed_frame_reasons": {}}, {"participant": "p01", "split": "train", "scenario": "phone_photo", "checked": 19, "usable": 14, "remaining_to_10": 0, "failed_frame_reasons": {"too_close": 77, "face_cut_off": 15}}, {"participant": "p01", "split": "train", "scenario": "phone_video", "checked": 28, "usable": 10, "remaining_to_10": 0, "failed_frame_reasons": {"too_close": 144, "face_cut_off": 96, "no_face": 16, "multiple_faces": 128}}, {"participant": "p02", "split": "validation", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0, "failed_frame_reasons": {}}, {"participant": "p02", "split": "validation", "scenario": "phone_photo", "checked": 10, "usable": 10, "remaining_to_10": 0, "failed_frame_reasons": {}}, {"participant": "p02", "split": "validation", "scenario": "phone_video", "checked": 0, "usable": 0, "remaining_to_10": 10, "failed_frame_reasons": {}}, {"participant": "p03", "split": "test", "scenario": "live", "checked": 10, "usable": 6, "remaining_to_10": 4, "failed_frame_reasons": {"blurry": 58}}, {"participant": "p03", "split": "test", "scenario": "phone_photo", "checked": 10, "usable": 8, "remaining_to_10": 2, "failed_frame_reasons": {"multiple_faces": 32, "too_dark": 2}}, {"participant": "p03", "split": "test", "scenario": "phone_video", "checked": 0, "usable": 0, "remaining_to_10": 10, "failed_frame_reasons": {}}]. Updated eval/artifacts/collection_quality.json and .md.

## p02 validation phone-video review
Checked 8 new p02 validation video clips. Quality/feature availability only; no classifier scores or decisions inspected. {"participant": "p02", "scenario": "phone_video", "checked": 8, "usable": 5, "remaining_to_10": 5}. Results saved to eval/artifacts/p02_video_quality.json; merged features validated for schema/consent/split consistency.

## Further p02 video review and scalar serialization fix
All seven newest p02 videos passed framing. First feature-save attempt exposed a numpy float32 in YOLO device-confidence details; original feature file remained intact. Added scalar normalization in extract.py (preserving bool/int types) and a regression test; 22 training-workflow tests passed. Re-extracted with incremental checkpointing and merged validated features. Final counts: {"participant": "p02", "scenario": "phone_video", "new_checked": 7, "new_usable": 7, "checked": 15, "usable": 12, "remaining_to_10": 0}. No classifier trained/activated.

## Additional p03 live quality review
Checked 4 new test-live clips for quality/feature availability only. {"participant": "p03", "scenario": "live", "new_checked": 4, "new_usable": 4, "checked": 14, "usable": 10, "remaining_to_10": 0}. Prior quality failures retained. No held-out classifier decisions inspected. Merged features and updated eval/artifacts/p03_live_quality.json.

## Additional p03 phone-photo quality review
Checked 2 new test photo clips for capture quality and feature availability only. {"participant": "p03", "scenario": "phone_photo", "new_checked": 2, "new_usable": 2, "checked": 12, "usable": 10, "remaining_to_10": 0}. Prior quality failures retained; no classifier decisions inspected. Merged validated features and updated p03_photo_quality.json.

## p03 photo/video correction and quality review
The interrupted prior photo check completed and saved both new photo feature rows. Both were verified from cached extraction. User clarified the newest clip f4fdd5833bca42cd858c61cc81be9c73 is a video mistakenly labelled photo; corrected only this metadata and retained original in eval/data/p03_video_relabel_backup.json. Extracted video features and merged validated rows. Updated p03 counts: [{"scenario": "live", "checked": 14, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_photo", "checked": 12, "usable": 10, "remaining_to_10": 0}, {"scenario": "phone_video", "checked": 1, "usable": 1, "remaining_to_10": 9}]. No classifier outcomes inspected; no model trained/activated.

## Collection status refresh
Checked 7 newly saved clips for capture quality/feature availability and merged validated features. Current counts: [{"participant": "p01", "split": "train", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_photo", "checked": 19, "usable": 14, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_video", "checked": 28, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_photo", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_video", "checked": 15, "usable": 12, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "live", "checked": 14, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_photo", "checked": 12, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_video", "checked": 8, "usable": 8, "remaining_to_10": 2}]. No held-out classifier outcomes inspected; no trained model activated. Updated collection_quality.json/.md.

## Final collection check
Checked 3 newest clips and merged features. All active metadata now has a validated feature row; consent, schema, content and person/session split consistency checked. Counts: [{"participant": "p01", "split": "train", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_photo", "checked": 19, "usable": 14, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_video", "checked": 28, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_photo", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_video", "checked": 15, "usable": 12, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "live", "checked": 14, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_photo", "checked": 12, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_video", "checked": 11, "usable": 9, "remaining_to_10": 1}]. Original quality-failure clips retained. No held-out classifier outcomes inspected at this point.

## Last p03 video check and dataset readiness
Newest clip results: [{"clip_id": "c015a3d461864fa6972eb338bca3354b", "quality_ok": true, "good_frames": 16, "reasons": {}}]. All active clips now have validated features. Counts: [{"participant": "p01", "split": "train", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_photo", "checked": 19, "usable": 14, "remaining_to_10": 0}, {"participant": "p01", "split": "train", "scenario": "phone_video", "checked": 28, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "live", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_photo", "checked": 10, "usable": 10, "remaining_to_10": 0}, {"participant": "p02", "split": "validation", "scenario": "phone_video", "checked": 15, "usable": 12, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "live", "checked": 14, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_photo", "checked": 12, "usable": 10, "remaining_to_10": 0}, {"participant": "p03", "split": "test", "scenario": "phone_video", "checked": 12, "usable": 10, "remaining_to_10": 0}]. No model decisions on TEST have been inspected.

## Frozen dataset, initial training and Claude handoff
Froze 130 records (including original quality failures) at eval/data/frozen-v1/features.jsonl with manifest. Trained eval/artifacts/fusion_candidate.json on 34 usable TRAIN clips; 23 training clips excluded. Fit 2.90 ms. Validation-only ALLOW threshold 0.5, existing DENY threshold 0.35. Validation live ALLOW 4/10 and attack ALLOW 0/25. No TEST evaluation run yet; no report.json exists and no model activated/deployed. User interrupted after completed training to request Claude handoff. Full continuation instructions are in CLAUDE_HANDOFF.md; next command is python eval/evaluate.py --features eval/data/frozen-v1/features.jsonl. Do not tune against TEST results.
