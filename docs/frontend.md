# ComplaintIQ web workspace

FastAPI serves the four-page workspace at `/` with local HTML, CSS, and ES modules. The overview uses the existing KPI, trend, distribution and quality routes. The classifier and assistant use their existing versioned POST endpoints. A small `/v1/ui/config` route supplies snapshot bounds, filter values and whether the optional assistant was configured. Static assets are served only from `complaintiq/web/assets`.

The overview has an inclusive **Through** date in the interface, converted to the exclusive API end date. Charts have expandable data tables. The product chart’s smaller-category view rescales the remaining bars and preserves each category’s original share of the selected scope. Displayed data comes from the verified local snapshot. Historical holdout evidence and simulated monitoring outcomes have separate labels. The browser renders API content as text and only activates the allowlisted CFPB citation URL. Complaint and question fields remain in the open page while in use. The app does not persist them or log request bodies.

## Start locally

From the workspace root, using the existing Python environment:

```powershell
$root = (Get-Location).Path
$env:PYTHONPATH = (@('.venv-analytics-packages','.venv-agent-packages') | ForEach-Object { Join-Path $root $_ }) -join ';'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:LANGSMITH_TRACING = 'false'
& .\.venv-ml\Scripts\python.exe -m uvicorn complaintiq.api:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

Open `http://127.0.0.1:8000/`. A clean environment can use `requirements-serve.txt`. The optional assistant uses `requirements-agent.txt`. Only enable it after starting a verified cloud-disabled loopback Ollama server with the existing `qwen3:4b-instruct` model. See [assistant setup](assistant.md). Set `COMPLAINTIQ_ASSISTANT_ENABLED=1` and `COMPLAINTIQ_OLLAMA_URL` to that loopback address before launching Uvicorn. The app stays usable when Ollama is unavailable. The UI does not expose the optional diagnostics route.

## Verification and deployment considerations

Run `python -m unittest discover -s tests -p test_frontend.py` for the shell, asset isolation and frontend configuration checks. Browser screenshots, verification results and the local Edge CDP driver are Git-ignored under `output/phase13/`. No JS build step or CDN is needed. The Phase 10 server settings and model/data prerequisites still apply. For deployment, keep the assistant and diagnostics disabled by default, package approved model and snapshot files separately and use a single worker until concurrency and memory are measured. Reassess access controls and retention before accepting real complaint text. This checkpoint uses local validation and does not publish or host the app.
