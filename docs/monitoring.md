# ComplaintIQ evaluation and monitoring

Phase 12 separates historical cohort monitoring, live assistant evaluation and simulated operational incidents. Each CLI writes a new aggregate report and refuses to overwrite an earlier run. Use `output/phase12/`, which is Git-ignored.

## Historical cohorts and alerts

| Population | Reference | Compared window |
| --- | --- | --- |
| Verified metadata snapshot, all eligible complaints in the export | June 2026, 620,794 rows | July 2026, 672,036 rows |
| Deduplicated, selectively published narratives in the frozen 11-class dataset | June 16–30, 2026, 7,694 rows | July holdout, 9,250 rows |

The metadata comparison uses complete adjacent calendar months. The narrative reference matches the frozen review policy’s June assessment cohort. Its review rate reflects threshold selection. The population excludes complaints without eligible published narratives and has different selection and deduplication rules from the metadata export. Compare each population only with its own reference.

The report verifies dataset and model checksums, reads the local snapshot and scores June and July narratives with the already frozen logistic model. It saves no texts, IDs, scores or individual predictions. It compares product or reference label distributions, predicted labels, ten fixed confidence bins, metadata missingness, missing model inputs and human-review rates. A missing confidence is a separate category. The model input file only contains eligible narratives, so a zero blank rate here does not estimate how many raw complaints lack a published narrative. The report carries forward supervised metrics from the original labeled July benchmark. July data does not change the classifier, calibrator, review threshold or monitoring thresholds.

Distribution checks use Jensen–Shannon divergence in bits and PSI with natural logarithms, adding 0.5 to each category in the union before normalizing. At least 500 observations are required in each window. Watch thresholds are JS 0.02 or PSI 0.10. Warning thresholds are JS 0.05 or PSI 0.25. These are predeclared practical screening thresholds. They are not significance tests or universal risk limits, and PSI can be sensitive to changes in rare bins.

Rate comparisons require 500 observations and at least seven nonempty receipt-day blocks per window. They report percentile intervals from 2,000 independent, seeded resamples of whole receipt days in each window. This retains within-day clustering, while longer-range dependence and few observed days limit interpretation. A warning requires the minimum practical change and an interval excluding zero in that direction. A material estimate with an interval crossing zero gets a watch. Thresholds are 0.1 percentage point for metadata missingness or unknown status, a 1-point increase for blank eligible narratives and a 3-point increase for model review. These thresholds reflect data-quality sensitivity and review workload. Low-support windows return `insufficient`. No multiple-testing adjustment is made for the monitoring dashboard signals.

For a warning, check provenance, taxonomy, cohort mix, missing categories and affected dates. For a review-rate increase, examine routing demand and acquire later labeled data before deciding whether to change policy. Drift changes alone cannot establish lower accuracy. For a watch, check persistence in the next comparable window.

## Live assistant rubric

The cases and expected scopes are defined in `complaintiq/assistant_eval.py`. The harness resolves expected metrics from the verified local snapshot before asking the model. Each case must match its expected status, actual tool invocations, typed parameters, numeric evidence, evidence-rendered text and cited corpus chunks. Numeric answers with wrong scope or extra tool calls fail. Multi-tool tests cover one plan with multiple approved calls. There is no external judge. Original Phase 11A and 11B outputs are preserved, and the new reports record their checksums. Only failed Phase 12 cases were retested after the general tool-contract change.

The initial run passed 7/13 cases. The six-case targeted retest corrected three failures. A monthly comparison still omitted the second month, a mixed data-quality question returned clarification, and a multi-tool query filtered to rows already missing both fields instead of counting missingness for the full July scope. Existing grounded answers can still contain correct values for the wrong question. These failures matter for unsupervised use.

### Phase 12B plan verification

The Phase 12 traces showed correctly executed tools with the wrong request contract. The comparison plan included May alone. The missingness plan narrowed July to rows missing both fields, changing the denominator. The mixed-question trace stopped in pre-execution validation. The report did not retain the rejected payload, so it cannot identify the exact invalid argument. None of the three traces shows a SQL execution or citation-assembly error.

`complaintiq/assistant_plan.py` derives typed numeric intent from supported request language and validates it before either native or MCP execution. It records scope, named comparison periods, grouping, filters, denominator and documentation intent. Adjacent month comparisons use one month-aligned query. Rates and shares preserve the requested cohort. Missingness measures all records in scope unless the request explicitly restricts the cohort to missing values. Missingness percentages are computed from returned counts using that same denominator.

The LangGraph workflow still gets a native proposal from Qwen3. It compares the proposal with the request-derived contract, makes at most one deterministic repair, and never executes unapproved tools or keys. No extra LLM planning call is used for repair. `plan_verification` distinguishes matched and repaired plans. If a mixed request has a supported component and an unresolved component, the API can return `partial` with verified evidence and a scope question. The rubric treats partial answers as correct only when the expected status is `partial`. A request with no verified analytical intent cannot produce numeric evidence.

The grammar supports single dates, ISO or named date ranges, the first or last N days of a named month, and bounded before/after predicates. Through and between include the final date. Until and before exclude it. One-sided predicates use the snapshot boundary for the unspecified endpoint. Volume rankings support highest or lowest counts for one dimension and up to ten observed categories. Month-over-month volume comparisons use consecutive full months. Relative dates, ambiguous date formats, joint groupings, cohort exclusions and comparisons of response rates require clarification. Native and MCP use the same request-derived plan. The API distinguishes supported scope, partial interpretation and documentation-only answers from validated numerical tool results.

The original 13 questions are unchanged in `assistant_eval.py`. The ten independent Phase 12B cases are in `assistant_generalization.py`. Run them together with `--suite release`. Use `--suite semantics` for the separate remediation cases in `assistant_semantics_eval.py`. Expected scopes and statuses are declared before live execution. Use new output paths and preserve the reports under `output/phase12b/`.

```powershell
& .\.venv-ml\Scripts\python.exe -m complaintiq.assistant_eval --suite phase12 --output output/phase12b/phase12-rerun.json
& .\.venv-ml\Scripts\python.exe -m complaintiq.assistant_eval --suite generalization --output output/phase12b/generalization.json
```

## Process-local telemetry

Set `COMPLAINTIQ_OBSERVABILITY=1` to collect counters and fixed latency buckets per known endpoint. Outcome counters cover HTTP status, model confidence bins, classifier reviews and abstentions, actual tool execution outcomes and assistant status by backend. Version labels come from the application and local model/provider configuration. All state is fixed-cardinality and cumulative for the life of one worker. No storage or collector is started. Optional `COMPLAINTIQ_OBSERVABILITY_LOG=1` emits sanitized JSON request completion events to the application logger. The service does not write event files. If a host persists stderr, use the host's retention policy.

Set `COMPLAINTIQ_DIAGNOSTICS=1` as well to expose `GET /_local/metrics`. Both settings are off by default. The route requires a loopback peer. Run a diagnostics instance on loopback with proxy headers disabled, and do not expose it through a reverse proxy. Reported p50 and p95 are bucket upper bounds. Counts reset on worker restart and should not be interpreted as multi-worker totals. The synthetic workload flags 5xx or tool-failure rates of at least 10% after 30 observations. It demonstrates the alerts on fabricated incidents, separate from historical data and real Qwen inference.

## Reproduce locally

Use the existing Python environment, or install `requirements-agent.txt` into an isolated local environment. MCP remains optional and is only needed to run its existing tests or choose that backend. For live evaluation keep the verified Ollama daemon on `127.0.0.1:11434` with cloud features disabled and the existing `qwen3:4b-instruct` digest. The Windows harness checks the current listener PID against the local-only startup log. Use new output filenames when rerunning these commands.

```powershell
$env:PYTHONPATH = ((Get-Location).Path + '\.venv-analytics-packages;' + (Get-Location).Path + '\.venv-agent-packages')
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:LANGSMITH_TRACING = 'false'
& .\.venv-ml\Scripts\python.exe -m complaintiq.drift_report --output output/phase12/historical-drift.json
& .\.venv-ml\Scripts\python.exe -m complaintiq.assistant_eval --output output/phase12/assistant-evaluation.json
& .\.venv-ml\Scripts\python.exe -m complaintiq.operations_check --output output/phase12/operational-simulation.json
```

To retest only existing failed cases, add `--only texas_june may_to_june channel_rank known_rate_rank mixed_quality multi_report` to the evaluator and supply a different output path. Benchmark definitions and scoring stay the same.

```powershell
$env:COMPLAINTIQ_OBSERVABILITY = '1'
$env:COMPLAINTIQ_DIAGNOSTICS = '1'
& .\.venv-ml\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
# From another terminal in the same workspace
Invoke-RestMethod 'http://127.0.0.1:8000/_local/metrics'
```
