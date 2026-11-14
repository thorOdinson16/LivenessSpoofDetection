# Identity error rates (recorded live clips)

Face-match error rates on recorded live clips; in-memory gallery, single-clip enrolment, no AWS.

People: p01, p02, p03. Genuine attempts: 27. Impostor attempts: 54. Capture failures excluded (recapture requested): 4.

| Measure | Result |
|---|---|
| False reject at the ALLOW threshold (0.45): real person not immediately matched | 0.0% (0/27, 95% CI 0-12%) |
| Hard reject below 0.4: real person denied outright | 0.0% (0/27, 95% CI 0-12%) |
| **False accept at the ALLOW threshold (0.45): impostor matched** | **0.0% (0/54, 95% CI 0-7%)** |
| Impostor above the deny line (0.4) | 0.0% (0/54, 95% CI 0-7%) |
| Face-only (1:N) correct person ranked first | 100.0% (27/27, 95% CI 88-100%) |

Genuine scores: {'min': 0.691, 'median': 0.912, 'max': 0.966, 'n': 27}. Impostor scores: {'min': 0.036, 'median': 0.235, 'max': 0.326, 'n': 54}.

Caveats: 3 people, one webcam; enrolment from one short clip (kiosk enrolment is multi-pose: real false rejects should be lower); repeated clips of a person are correlated, intervals are optimistic.
