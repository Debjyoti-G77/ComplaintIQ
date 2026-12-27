FROM python:3.12.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    COMPLAINTIQ_ASSISTANT_ENABLED=0 COMPLAINTIQ_DIAGNOSTICS=0
WORKDIR /app
COPY complaintiq/ ./complaintiq/
COPY sql/analytics/ ./sql/analytics/
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s \
    CMD ["python", "-c", "import os; from urllib.request import urlopen; urlopen('http://127.0.0.1:' + os.getenv('PORT', '8000') + '/health', timeout=2).close()"]
CMD ["sh", "-c", "exec python -m uvicorn complaintiq.api:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1 --no-proxy-headers --no-access-log"]

FROM base AS local
COPY requirements-public.txt requirements-serve.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-serve.txt
ENV COMPLAINTIQ_PROFILE=local COMPLAINTIQ_MODEL_BUNDLE=/artifacts/model \
    COMPLAINTIQ_SNAPSHOT_MANIFEST=/artifacts/snapshot/manifest.json
USER 10001:10001

FROM base AS public
COPY requirements-public.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-public.txt
COPY public-data/aggregate.json /app/public-data/aggregate.json
RUN python -c "import json; from pathlib import Path; from complaintiq.fixed_release import PROFILE, SNAPSHOT_SHA256, open_public; p=Path('/app/public-data/manifest.json'); p.write_text(json.dumps(dict(profile=PROFILE, snapshot_sha256=SNAPSHOT_SHA256, sha256='40078113ee06224287e73572ea3b20efac208802c891b0f037dc84e9188d5499')), encoding='utf-8'); open_public(p)"
ENV COMPLAINTIQ_PROFILE=public COMPLAINTIQ_AGGREGATE_MANIFEST=/app/public-data/manifest.json
CMD ["sh", "-c", "exec python -m uvicorn complaintiq.api:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1 --no-proxy-headers --no-access-log --http h11 --h11-max-incomplete-event-size 16384 --limit-concurrency 24 --backlog 64 --timeout-keep-alive 3 --timeout-graceful-shutdown 8"]
USER 10001:10001
