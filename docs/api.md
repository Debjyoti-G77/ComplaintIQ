# ComplaintIQ local API

Run from the workspace root with Python 3.12. Install the pinned dependencies from your available package cache for an offline setup. The server binds to loopback and uses one worker.

```powershell
py -3.12 -m venv .venv-serve
& .\.venv-serve\Scripts\python.exe -m pip install --no-index --find-links 'C:\path\to\local-wheels' -r requirements-serve.txt
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
& .\.venv-serve\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

For the existing workspace environment, set `$env:PYTHONPATH = Join-Path (Get-Location) '.venv-analytics-packages'` and substitute `.\.venv-ml\Scripts\python.exe` in the Uvicorn command.

| Variable | Default or behavior |
| --- | --- |
| `COMPLAINTIQ_MODEL_BUNDLE` | `output/final-benchmark-v2`. Use the trusted Phase 6 bundle with `frozen.json`, `policy.json`, `policy.sha256`, and `models/logistic.joblib`. Only the selected model is loaded. |
| `COMPLAINTIQ_SNAPSHOT_MANIFEST` | `data/sandbox/cfpb-2026-05-to-07-v1/manifest.json`. The adjacent `snapshot.parquet` must match the verified snapshot SHA-256. |
| `COMPLAINTIQ_SWAGGER_DIR` | Optional directory containing trusted local `swagger-ui-bundle.js` and `swagger-ui.css`. `/docs` serves Swagger UI from these files without a CDN or online validator. Without these files, `/docs` links to the local `/openapi.json`. |

Readiness requires both the artifact checksum chain and snapshot reconciliation to pass. A failed component produces a 503 for its routes and for `/ready`. `/health` remains available. The analytics service materializes only the validated daily aggregates at startup and uses the Phase 8 reporting SQL with bound parameters. Quality fields that depend on record-level uniqueness use the verified invariant of this exact snapshot. No raw SQL input is accepted.

| Endpoint | Use |
| --- | --- |
| `GET /health` | Process liveness |
| `GET /ready` | Model and analytics readiness |
| `POST /v1/classify` | Frozen calibrated prediction and human-review flag |
| `GET /v1/analytics/kpis` | Complaint and response counts and timely response rate |
| `GET /v1/analytics/trends` | Daily or monthly additive counts |
| `GET /v1/analytics/distributions` | Volume and share by product, state, or submission channel |
| `GET /v1/analytics/quality` | Source counts, required-field checks, missing values, and coverage |

```powershell
$api = 'http://127.0.0.1:8000'
Invoke-RestMethod "$api/ready"
Invoke-RestMethod "$api/v1/classify" -Method Post -ContentType 'application/json' `
  -Body (@{narrative='Synthetic example. My credit card issuer charged me twice.'} | ConvertTo-Json)
Invoke-RestMethod "$api/v1/analytics/kpis?start_date=2026-06-01&end_date=2026-07-01&product=CREDIT_REPORTING"
Invoke-RestMethod "$api/v1/analytics/trends?grain=monthly"
Invoke-RestMethod "$api/v1/analytics/distributions?dimension=state&submission_channel=WEB"
Invoke-RestMethod "$api/v1/analytics/quality?state=MISSING"
```

Analytics date bounds are inclusive at the start and exclusive at the end. The default and maximum window is May 1 through August 1, 2026, with August 1 excluded. `MISSING` selects null states or channels. A null distribution category represents missing data and contributes to the distribution denominator. Timely response rates use known statuses only and are null when the denominator is zero. Unknown statuses are counted separately. Complaint counts are unadjusted for population.

Classification accepts strings up to 12,000 characters and JSON bodies up to 65,536 bytes. Blank text retains the frozen review outcome with a null category and confidence. Invalid requests return sanitized errors. The local startup command disables access logs. Requests and predictions are not persisted.

## Local checkpoint measurements

One Windows Uvicorn worker reached readiness in 4.27 seconds. After five warmups, 40 sequential loopback requests per endpoint measured classification at 7.22 ms p50 and 32.32 ms p95, and KPIs at 8.08 ms p50 and 29.38 ms p95. The peak worker working set was 206.6 MB (197.0 MiB). These measurements include HTTP handling and reflect a single local run. Linux, concurrent load and the Render runtime remain unverified.
