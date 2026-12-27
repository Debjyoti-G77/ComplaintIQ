# ComplaintIQ

An end-to-end consumer complaint intelligence platform for analytics, calibrated NLP routing, and local agentic AI.

**[Live public demo](https://complaintiq-ro57.onrender.com/) · [Technical Evidence](https://complaintiq-ro57.onrender.com/#evidence) · [Visual walkthrough](docs/visual-walkthrough.md) · [Run locally](#try-it-from-source)**

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB) ![FastAPI](https://img.shields.io/badge/API-FastAPI-007F73) ![LangGraph](https://img.shields.io/badge/Agent-LangGraph-20333D) ![Docker](https://img.shields.io/badge/Container-Docker-1465A9)

| CFPB analytics snapshot | July routing holdout | Public image in Linux CI |
| --- | --- | --- |
| **1,912,770** complaints | **72.04%** macro-F1 and **81.02%** accuracy on 9,250 eligible narratives | **101 tests passed**, 15 skipped · **56.14 MiB** peak |

**Render Free cold start.** After inactivity, the first request can take approximately 50 seconds or more. The hosted demo serves approved aggregates. Classification and the Qwen3 assistant run only in the full local profile. [Render Free limits](https://render.com/docs/free)

![Live ComplaintIQ overview showing complaint count, response timeliness, missing states, monthly volume and product distribution](docs/images/public-analytics.png)

## Business problem

Complaint operations teams need to distinguish changes in reported volume, response timeliness and data quality before deciding where to investigate. ComplaintIQ makes those measures explorable, benchmarks complaint routing with a human-review policy, and provides a local assistant that maps supported questions to read-only analytical tools.

The May–July 2026 CFPB snapshot reconciles to **1,912,770 complaints**. Volume grew from **620,794 in June** to **672,036 in July**, an increase of **8.25%**. That gives an analyst a reason to examine the product and channel mix. The count alone cannot establish whether consumer harm rose. The CFPB publication process and reporting behavior affect what appears in the database. [Source and metric definitions](docs/analytics.md)

The live dashboard shows **99.56% timely responses among known statuses**, **8,446 untimely responses** and **2,339 records missing a state**. The separate local routing benchmark reached **72.04% macro-F1 on 9,250 eligible July narratives**.

## Try it from source

The walkthrough starts with invented metadata and needs no downloads beyond Python packages. It exposes the real analytics API, filters, charts and metric evidence page. The classifier and assistant are disabled in this mode. The Evidence page describes the separate historical experiments.

```powershell
py -3.12 -m venv .venv-demo
& .\.venv-demo\Scripts\python.exe -m pip install -r requirements-public.txt
$env:COMPLAINTIQ_PROFILE = 'demo'
& .\.venv-demo\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

Open `http://127.0.0.1:8000/`. Filter to California to see the demonstration total change from 112 to 74. Expand a trend’s data table or open the API documentation to inspect the definitions. [Full local setup](docs/api.md) · [Verification and Windows notes](docs/release.md)

## Architecture and verification

```mermaid
flowchart LR
    CFPB[CFPB archives and API] --> ETL[Validated extraction]
    ETL --> META[Metadata-only snapshot]
    META --> BQ[Manual BigQuery Sandbox load and Power BI]
    META --> METRICS[DuckDB typed analytics]
    META --> DISCLOSURE[Approved fixed aggregate]
    DISCLOSURE --> PUBLIC[Render Free analytics dashboard]
    ETL --> NLP[Eligible historical narratives]
    NLP --> FROZEN[Chronological benchmark and frozen routing policy]
    FROZEN --> API[FastAPI and interactive workspace]
    METRICS --> API
    QWEN[Local Qwen and LangGraph] --> PLAN[Deterministic scope checks]
    PLAN --> METRICS
    PLAN --> MCP[Optional read-only MCP STDIO]
    PLAN --> RAG[Cited documentation]
```

| Component | Evidence and boundary |
| --- | --- |
| BigQuery Sandbox and Power BI | Manually verified metadata-only Sandbox snapshot. Power BI definitions validated and native report rendering observed locally. |
| Production GCP ingestion | GCS staging, generation-checked checkpoints and partitioned BigQuery MERGE tested with local mocks. This path was never executed in GCP and requires features outside Sandbox. |
| Models and assistant | Local frozen artifact checks, native inference, local Qwen runs and genuine MCP STDIO calls. General reliability and hosted performance remain unverified. |
| Docker and CI | The public Linux image built successfully in CI. It reached readiness in 1.43 s and peaked at 56.14 MiB, including the smoke probe, under a 512 MiB cap. [Deployment CI](https://github.com/Debjyoti-G77/ComplaintIQ/actions/runs/52107708212) |
| Render Free | Verified public health, readiness, KPIs, trends and supported distributions. The hosted service rejected unsupported filters and returned HTTP 503 for classifier and assistant requests. Headless Edge rendered the Overview and Technical Evidence pages. Hosted cold-start time and peak memory were not measured. [Hosted smoke results](docs/render.md#hosted-verification) |

| Profile | Analytics | Model and assistant |
| --- | --- | --- |
| Source walkthrough | Invented fixture with real queries and filters | Disabled |
| Full local | Verified private snapshot with date and category filters | Frozen classifier and optional loopback Ollama or MCP |
| Public analytics | Fixed full-period KPIs and distributions with monthly trends and regional geography | Disabled. The public image includes the approved aggregate. |

## Frozen routing benchmark

May was used for model fitting, June for selection and calibration, and July for the final holdout. July contained **9,250 eligible narratives**. Before cleaning, published narratives appeared in only **2.32%** of the May–July metadata records. Global conflicting-label filtering used all three months, so future labels could affect which earlier examples were eligible. These results describe the curated historical task.

| Model | July macro-F1 | July overall accuracy | CPU p50 / p95 | Artifact |
| --- | ---: | ---: | ---: | ---: |
| Balanced TF-IDF logistic regression | 72.04% | 81.02% | 3.39 / 4.73 ms | 7.25 MB |
| Balanced TF-IDF Linear SVM | 71.82% | 81.09% | 0.73 / 1.27 ms | 6.81 MB |
| DistilBERT | 71.62% | 80.11% | 353.33 / 687.85 ms | 268.82 MB |

Paired July macro-F1 intervals included zero for both differences versus logistic regression. The selected logistic model combined calibrated probabilities with lower CPU latency and a smaller artifact than DistilBERT. The SVM was faster and used an uncalibrated margin. The June-frozen routing policy accepted **7,452 of 9,250** July cases (**80.56% coverage**) and was **87.86% accurate among accepted cases**. July recall was **17.58%** for debt or credit management (91 cases) and **36.57%** for prepaid cards (134). These are reasons to keep human review in the workflow. Latencies are batch-one local measurements. [Calibration, uncertainty and model cards](docs/final-ml-benchmark.md)

## Assistant evaluation

The assistant derives dates, filters, ranking direction and denominators before allowing a tool call. It labels supported scope separately from numerical tool evidence and can respond with partial evidence, a clarification, or an unsupported status. The initial 13-case local run passed 7 cases. Plan checks improved the earlier frozen and independent runs to 13/13 and 10/10. A later audit still found incorrect partial-month, before-date, and bottom-rank interpretations. During remediation, the local model passed 8/8 new semantic cases and 22/23 frozen cases. The one failure was a status mismatch on an unrelated question. It passed an isolated retest after a scope-gating correction. These small suites exercise a limited query grammar. [Evaluation methods and reproduction](docs/monitoring.md)

## Project references

- [Data lineage and historical archives](docs/data-sources.md), [warehouse design](docs/gcp-warehouse.md), and [SQL and Power BI](docs/analytics.md).
- [Dataset preparation](docs/ml-dataset.md), [classical benchmark](docs/classical-benchmark.md), and [DistilBERT experiment](docs/transformer-benchmark.md).
- [Local assistant](docs/assistant.md), [MCP](docs/mcp.md), and [release review](docs/release.md), and [Render free-tier handoff](docs/render.md).

Source code is Apache 2.0. Complaint data comes from the [CFPB Consumer Complaint Database and historical archives](docs/data-sources.md). Of the underlying data, this repository distributes only the approved [fixed aggregate](public-data/aggregate.json). The CFPB client adapts part of [consumer_complaint_pipeline](https://github.com/MarkPhamm/consumer_complaint_pipeline) at [commit cda7c2d](https://github.com/MarkPhamm/consumer_complaint_pipeline/commit/cda7c2dce43f2c201c6d415c091c1d6abbda05eb). See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
