# Local ComplaintIQ assistant

The optional `POST /v1/assistant/query` accepts `{"question":"How did complaints change between June and July?"}`. The response includes an answer status, cited text, numeric tool results, the verified dataset window, selected tools and the provider and model identifiers. Enable the endpoint with `COMPLAINTIQ_ASSISTANT_ENABLED=1`. Without the optional dependencies or an available local model, it reports `503` and the existing FastAPI routes remain available.

## Workflow and evidence

The typed LangGraph workflow interprets the request, asks Ollama for native function calls, validates the entire plan, runs allowlisted analytics methods, retrieves documentation where requested, and asks the model to choose the answer layout and evidence order. The renderer uses verified tool values and curated passages. The model's free-form text does not enter the response. Invalid selections, missing evidence and out-of-scope requests receive controlled statuses.

| Tool | Arguments and behavior |
| --- | --- |
| `executive_kpis` | Shared snapshot scope. Counts, timely rate, and known and unknown statuses. |
| `complaint_trends` | Scope plus `grain=daily\|monthly`. Full adjacent calendar months can include change amount and percentage. Longer daily answers show the first and last six periods plus the full count. |
| `distributions` | Scope plus `dimension=product\|state\|submission_channel` and `limit` from 1 to 10. Ranked volume with share in scope. |
| `response_performance` | Distribution arguments plus `order=lowest_rate\|most_untimely`. Rates exclude unknown statuses and groups without known responses are omitted from lowest-rate ranking. |
| `data_quality` | Shared scope. Missingness, coverage, and verified complaint ID counts. |
| `search_knowledge` | No arguments. Retrieves passages using the original question. |
| `clarify` / `unsupported` | No arguments. Terminal outcomes. |

Scope uses `start_date` inclusive and `end_date` exclusive inside `[2026-05-01, 2026-08-01)`, plus optional `product`, `state` and `submission_channel` warehouse codes. `MISSING` selects null states or channels. Counts are snapshot volumes. Timely response rates use known statuses as the denominator. The assistant makes no population adjustment or inference about individual complaint resolution.

Five curated chunks cite the [Phase 8 metric dictionary](analytics.md), the [frozen model benchmark](final-ml-benchmark.md), and the [CFPB Consumer Complaint Database documentation](https://www.consumerfinance.gov/data-research/consumer-complaints/). The index uses deterministic word unigram and bigram TF-IDF with cosine similarity, a minimum score of 0.09, and up to two chunks. It indexes neither raw complaint rows nor narratives. Retrieval covers the documented topics and can miss paraphrases outside this small corpus.

Requests are stateless. The limits are 1,000 question characters, a 65,536-byte request body, four tool selections, two native model calls, a nine-step graph recursion limit, a 45-second default deadline and a 5,000-character answer. Raw questions stay in memory, and the graph disables hosted tracing. The service exposes no SQL, shell, file, network, or write tool. The HTTP client accepts loopback IPs only, bypasses proxies, follows no redirects, and verifies an installed local model that advertises tools. Ollama cloud features must also be disabled on the server. Keep the API bound to loopback. Tests use a controlled mock and do not establish a real model’s routing accuracy, context fit or latency.

## Windows setup after approval

Install Ollama from PowerShell. These commands install the local program and later retrieve public model weights without setting up a cloud account. They were not executed in this checkpoint. [Ollama Windows guide](https://docs.ollama.com/windows) · [Windows package manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/Ollama/Ollama)

```powershell
winget install --exact --id Ollama.Ollama --source winget
```

Quit the Ollama tray app if the installer started it. Open a fresh PowerShell terminal and run the local daemon there. Confirm the server log reports `Ollama cloud disabled: true`. [Ollama local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)

```powershell
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_HOST = '127.0.0.1:11434'
ollama serve
```

In a second terminal, pull and verify the tool-capable model. The `qwen3:4b-instruct` tag is about 2.5 GB. Start at a 4,096-token context on an approximately 8 GiB GPU and measure actual utilization during live verification. [Qwen3 model tag](https://ollama.com/library/qwen3:4b-instruct)

```powershell
ollama pull qwen3:4b-instruct
ollama list
```

For a clean serving environment, run from the workspace root with Python 3.12. The pinned agent requirements extend the serving requirements. The optional graph dependencies remain separate from the ML environment.

```powershell
py -3.12 -m venv .venv-assistant
& .\.venv-assistant\Scripts\python.exe -m pip install -r requirements-agent.txt
$env:COMPLAINTIQ_ASSISTANT_ENABLED = '1'
$env:COMPLAINTIQ_OLLAMA_URL = 'http://127.0.0.1:11434'
$env:COMPLAINTIQ_OLLAMA_MODEL = 'qwen3:4b-instruct'
$env:LANGSMITH_TRACING = 'false'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
& .\.venv-assistant\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Optional knobs are `COMPLAINTIQ_OLLAMA_CONTEXT` and `COMPLAINTIQ_ASSISTANT_TIMEOUT`. The API reads the existing snapshot and model bundle from the defaults documented in the [API guide](api.md). The assistant never calls the complaint classifier.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/v1/assistant/query' -Method Post `
  -ContentType 'application/json' `
  -Body (@{question='How did complaint volumes change between June and July?'} | ConvertTo-Json)
```
