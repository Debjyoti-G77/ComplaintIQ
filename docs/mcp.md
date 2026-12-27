# ComplaintIQ local MCP

The standalone server uses the official MCP Python SDK `2.4.1`. It serves JSON-RPC over STDIO, leaves stdout for protocol messages, and emits sanitized startup failures on stderr. The built-in server tracing middleware is removed. The adapter asks the SDK to start just the ComplaintIQ module, verifies the discovered names, descriptions, schemas and annotations, and opens one subprocess session for each valid assistant plan. Every call validates arguments and its structured result. The original backend remains the default, and the MCP backend has no fallback to native execution. [MCP SDK release](https://pypi.org/project/mcp/2.4.1/) · [Official STDIO client documentation](https://py.sdk.modelcontextprotocol.io/client/transports/#stdio)

```text
Ollama → LangGraph → MCP Client → STDIO subprocess → verified local snapshot / curated TF-IDF index
                   ← validated results ←─────────┘
```

The server shares the Phase 10 aggregate services and the Phase 11A tool registry and retrieval corpus. LangGraph uses the same renderer for both backends. The MCP client checks knowledge citations and passage text against the local curated corpus before they can enter the assistant response.

| Tool | Input and structured `data` result |
| --- | --- |
| `executive_kpis` | Snapshot scope → complaint and response totals and known-status timely rate |
| `complaint_trends` | Scope plus `grain` → up to 92 daily or monthly aggregate rows |
| `distributions` | Scope plus `dimension` and `limit` → up to 10 volume/share rows |
| `response_performance` | Scope plus `dimension`, `limit`, and `order` → up to 10 response groups |
| `data_quality` | Scope → verified required-field, duplicate ID, date and missingness counts |
| `search_knowledge` | `question` from 3–1,000 characters → up to two cited documentation passages and relevance scores |

`tools/list` returns JSON Schema generated from the existing Pydantic models. Scope supports ISO start and end dates and optional product, state and submission channel codes. Snapshot dates run from May 1, 2026 inclusive to August 1 exclusive. All tools are annotated read-only, idempotent, closed-world and non-destructive. The server caps the structured payload at 32 KiB. It exposes no resources or prompts, including no manifests, filesystem paths, raw complaint narratives or credentials. The client budgets at most 15 seconds for a process session and 5 seconds per tool, subject to the assistant’s existing end-to-end deadline. The SDK closes stdin and cleans up the subprocess when the session ends.

## Run locally

From the workspace root in PowerShell with Python 3.12:

```powershell
py -3.12 -m venv .venv-mcp
& .\.venv-mcp\Scripts\python.exe -m pip install -r requirements-mcp.txt
& .\.venv-mcp\Scripts\python.exe -m complaintiq.mcp_server
```

The last command waits for STDIO requests. For a desktop MCP host, see [the portable client example](mcp-client.example.json). Configure the host to launch with the ComplaintIQ workspace as its working directory and resolve `python` to the environment where the requirements are installed. Hosts vary in how they set working directories and interpreters. The example contains no credentials or deployment URL. The server defaults to the verified local snapshot. A trusted operator can set `COMPLAINTIQ_SNAPSHOT_MANIFEST` to another local copy of the same verified snapshot and manifest.

To opt into MCP execution in the existing FastAPI assistant, keep Ollama on loopback with cloud features disabled as described in the [assistant guide](assistant.md), then run:

```powershell
& .\.venv-mcp\Scripts\python.exe -m pip install -r requirements-agent.txt -r requirements-mcp.txt
$env:COMPLAINTIQ_ASSISTANT_ENABLED = '1'
$env:COMPLAINTIQ_TOOL_BACKEND = 'mcp'
$env:LANGSMITH_TRACING = 'false'
$env:OTEL_SDK_DISABLED = 'true'
& .\.venv-mcp\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

`POST /v1/assistant/query` reports the configured `tool_backend`. Classification and analytics routes do not require the MCP or assistant packages.

```powershell
& .\.venv-mcp\Scripts\python.exe -m unittest discover -s tests -p test_mcp.py
```

The focused suite launches real SDK subprocesses for discovery, structured tool calls, malformed arguments, unknown tools, unauthorized resource requests, timeout and process cleanup. The local paired benchmark under `output/mcp-live/` records actual round-trip and LangGraph latencies. Per-question subprocess startup is included in the MCP end-to-end time. This phase does not certify interoperability with a specific desktop host, sustained concurrent load, or remotely hosted transports.

With the same verified local-only Ollama daemon and its startup log at `output/assistant-live/ollama-local.log`, run the paired benchmark from the workspace root. Preserve any existing `output/mcp-live/report.json` under a new filename before a rerun.

```powershell
& .\.venv-mcp\Scripts\python.exe -c "import runpy; runpy.run_path('output/mcp-live/benchmark.py', run_name='__main__')"
```
