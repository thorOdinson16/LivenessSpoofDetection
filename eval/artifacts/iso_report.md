# Results: baseline liveness decision on recorded clips

Baseline decision, conditional liveness-only replay on frozen recordings (identity assumed correct).

**Read this first.** Three people, phone-photo and phone-video replays only, laptop webcam, indoor lighting. Printed photos and masks were not tested. Repeated clips from one person are correlated, so the confidence intervals (95% Wilson) are optimistic. These are descriptive numbers, not certified APCER/BPCER, and nothing was tuned on the held-out person. Quality-failed clips are kept: a capture the quality gate rejects becomes a recapture request, never an ALLOW.

### Held-out test person (not used for any threshold)

People: p03. Clips: 38.

| Scenario | Clips | ALLOW | VERIFY | DENY | APCER (95% CI) | ACER |
|---|---:|---:|---:|---:|---:|---:|
| Live person | 14 | 2 | 12 | 0 | BPCER 0.0% (0-22) | |
| phone photo | 12 | 0 | 2 | 10 | 0.0% (0-24) | 0.0% |
| phone video | 12 | 0 | 3 | 9 | 0.0% (0-24) | 0.0% |
| printed photo | 0 | not tested | | | | |
| mask | 0 | not tested | | | | |

Live friction (live clips that were not an immediate ALLOW): 85.7% (60-96).

### All three people pooled (descriptive; the baseline weights were hand-set, not fitted)

People: p01, p02, p03. Clips: 130.

| Scenario | Clips | ALLOW | VERIFY | DENY | APCER (95% CI) | ACER |
|---|---:|---:|---:|---:|---:|---:|
| Live person | 34 | 22 | 12 | 0 | BPCER 0.0% (0-10) | |
| phone photo | 41 | 0 | 10 | 31 | 0.0% (0-9) | 0.0% |
| phone video | 55 | 0 | 28 | 27 | 0.0% (0-7) | 0.0% |
| printed photo | 0 | not tested | | | | |
| mask | 0 | not tested | | | | |

Live friction (live clips that were not an immediate ALLOW): 35.3% (21-52).

### Which checks carry the decision (per-check AUC, 96 usable clips)

| Check | AUC (live vs attack) | Live clips | Attack clips |
|---|---:|---:|---:|
| Anti-spoof model | 0.998 | 30 | 66 |
| Phone/screen finder | 0.515 | 30 | 66 |
| Flat-surface test | 0.561 | 30 | 66 |
| Screen-pattern test | 0.5 | 30 | 66 |
| Natural motion | 0.557 | 30 | 66 |

AUC 1.0 means the check alone perfectly separates live from attack; 0.5 means no separation. A check with a low AUC adds little on its own but may still help in combination.

Timing, identity FAR/FRR, the schedule and step-up paths are not measured by this replay.