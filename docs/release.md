# Phase 14B release audit

## Data disclosure

The public profile serves one fixed release for May 1 through July 31, 2026. The downloadable candidate and the API expose the same aggregates.

| Output | Public grouping |
| --- | --- |
| Executive KPIs and quality | Full-period totals, including missing states and known-response denominator |
| Trends | Calendar month, with total, timely, untimely and unknown counts |
| Products and submission channels | Separate one-dimensional distributions over the full period |
| Geography | Four U.S. Census regions, all other jurisdictions pooled, and missing states aligned with the quality KPI |

The API retains the `dimension=state` parameter for compatibility and labels the results as regions in the dashboard. Daily trends, partial windows, category filters, cross-tabulations and response-status breakdowns by category are unavailable in public mode. Unsupported queries receive HTTP 422. The UI hides those controls. Local mode retains its original analytics and optional private services.

Every published count comes from the verified snapshot. The exporter reconciles the monthly numbers and each geographic, product and channel distribution against the exact headline totals. It rejects sparse positive published counts rather than dropping, rounding or substituting counts. Each distribution is exhaustive and the geography buckets are disjoint. Fixed cuts reduce what can be recovered by subtracting overlapping queries. Totals still reveal complementary counts, including unknown statuses and missing states, so those counts are treated as disclosed. This is an assessment of one release. Reassess any future release over overlapping dates and any proposed combination with external data.

The Phase 14A candidate remains unchanged and private. It holds 36,412 date-product-state-channel cells, including 24,742 under five. No row-level data, narratives, company names, model bundles, learned vocabulary, caches, Power BI project, credentials, screenshots or generated report outputs belong in the source release. The frozen vocabulary was trained on narratives and remains excluded; a prior local audit found 240 of 75,000 features contained runs of at least five digits.

## Provenance

The CFPB archive lists May, June and July 2026 under Full Records. The three local ZIP SHA-256 checksums match the snapshot manifest. The [CFPB Consumer Complaint Database](https://www.consumerfinance.gov/data-research/consumer-complaints/) says its published complaint data is freely available for use, analysis and building on. The [CFPB archive](https://www.consumerfinance.gov/foia-requests/foia-electronic-reading-room/cfpb-consumer-complaint-database-narratives-archive/) documents previously published records. The public candidate derives only from the structured metadata used by the verified snapshot. It is an independently produced summary of complaint records, not a population-adjusted rate, a representative sample or a finding of misconduct. Regional groupings follow [U.S. Census Bureau regions](https://www2.census.gov/geo/pdfs/maps-data/maps/reference/us_regdiv.pdf).

The project code retains its Apache 2.0 license and upstream attribution. Treat the data provenance and its release approval separately from the source release.

## Reproduce locally

Use the existing public serving environment or create a Python 3.12 environment with `requirements-public.txt`. Export into a new directory. The full snapshot remains local.

```powershell
& .\.venv-public\Scripts\python.exe -m complaintiq.fixed_release `
  --snapshot data/sandbox/cfpb-2026-05-to-07-v1/manifest.json --output output/public-fixed
$env:COMPLAINTIQ_PROFILE = 'public'
$env:COMPLAINTIQ_AGGREGATE_MANIFEST = 'output/public-fixed/manifest.json'
& .\.venv-public\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers --no-access-log
```

The candidate is `output/public-fixed/aggregate.json` with `manifest.json` in the same directory. The original export and its manifest remain ignored. The exact approved aggregate is now committed under public-data/aggregate.json and the Docker build derives its manifest. SHA-256 checks detect changes relative to the supplied manifest. `/health` reports liveness. `/ready` succeeds only when the fixed public release validates. Classification, assistant and diagnostics are disabled in public mode. See the [API guide](api.md) for native usage. The old aggregate exporter remains available for private reconciliation, but public serving requires the fixed release format.

## Source-only verification

Use one normal Python 3.12 virtual environment so Windows processes the SDK's PyWin32 startup files in both the test process and its STDIO subprocess. A pip target directory on PYTHONPATH can make the SDK importable without processing its initialization files.

```powershell
py -3.12 -m venv .venv-check
& .\.venv-check\Scripts\python.exe -m pip install -r requirements-agent.txt -r requirements-mcp.txt -r requirements-parquet.txt
& .\.venv-check\Scripts\python.exe -m pip check
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:LANGSMITH_TRACING = 'false'
$env:OTEL_SDK_DISABLED = 'true'
& .\.venv-check\Scripts\python.exe -m unittest discover -s tests
```

The source-only suite exercises startup, filter reconciliation, a real ComplaintIQ STDIO subprocess with an invented fixture, and disabled endpoints without reading the body. Tests specific to the real frozen bundle, verified historical snapshot and optional Transformer environment are expected to skip in this environment. See the README for the artifact-free HTTP walkthrough.

## Docker and CI

The default image uses the public dependencies, one worker and UID 10001. Its allowlisted build context excludes snapshots and private artifacts. The local target also includes the classifier dependencies and requires trusted, read-only model and snapshot mounts. Docker is unavailable on the audit workstation, so container startup, resources and image size remain pending.

```powershell
docker build --target public --tag complaintiq:public .
$aggregate = (Resolve-Path output/public-fixed).Path
docker run --rm --name complaintiq-public --memory 512m --memory-swap 512m `
  --cap-drop ALL --security-opt no-new-privileges `
  --mount "type=bind,src=$aggregate,dst=/artifacts,readonly" -p 127.0.0.1:8000:8000 complaintiq:public
```

In a second terminal, use `Invoke-RestMethod http://127.0.0.1:8000/ready` and query `/v1/analytics/kpis`. The [workflow](../.github/workflows/ci.yml) is configured for a standard Ubuntu runner in public repositories only, with synthetic fixtures, a staged inventory scan, and smoke checks with the embedded aggregate under a 512 MiB limit. A separate negative check overrides the manifest path and expects HTTP 503 readiness. See the [Render handoff](render.md) for the current configuration. [GitHub Actions billing](https://docs.github.com/en/actions/concepts/billing-and-usage)

## Publish only after explicit approval

On Windows, if Git reports dubious ownership for the locally initialized checkout, scope the trust exception to this terminal and this checkout. Run these commands from the reviewed workspace root.

```powershell
$env:GIT_CONFIG_COUNT = '1'
$env:GIT_CONFIG_KEY_0 = 'safe.directory'
$env:GIT_CONFIG_VALUE_0 = (Get-Location).Path.Replace('\', '/')
```

1. Review the exact [source allowlist](../.github/release-files.txt) and the staged changes. Run `python scripts/release_audit.py --tracked`, `git diff --cached --check` and `git diff --cached --name-status`. The audit scans Git index blobs and checks ignored paths. It supplements manual review.
2. After approval, commit the reviewed index with `git commit -m "Prepare initial ComplaintIQ source release"`. Create an empty public GitHub repository only with authorization. Leave billing settings and paid features untouched.
3. On the existing `main` branch, add the approved URL with `git remote add origin <approved-repository-url>`, then run `git push -u origin main`. Verify the first standard-runner CI result. No dataset, screenshots or trained weights are included in the staged source.
4. Obtain separate approval before deploying the demo. Confirm the proposed host needs no payment or trial. Validate startup, memory, rate and concurrency limits, and slow-request deadlines within the 512 MB budget before serving traffic. Keep the full local service on loopback.
