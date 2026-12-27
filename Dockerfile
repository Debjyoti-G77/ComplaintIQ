FROM python:3.12.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    COMPLAINTIQ_ASSISTANT_ENABLED=0 COMPLAINTIQ_DIAGNOSTICS=0
WORKDIR /app
COPY complaintiq/ ./complaintiq/
COPY sql/analytics/ ./sql/analytics/
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "complaintiq.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-proxy-headers", "--no-access-log"]

FROM base AS local
COPY requirements-public.txt requirements-serve.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-serve.txt
ENV COMPLAINTIQ_PROFILE=local COMPLAINTIQ_MODEL_BUNDLE=/artifacts/model \
    COMPLAINTIQ_SNAPSHOT_MANIFEST=/artifacts/snapshot/manifest.json
USER 10001:10001

FROM base AS public
COPY requirements-public.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-public.txt
ENV COMPLAINTIQ_PROFILE=public COMPLAINTIQ_AGGREGATE_MANIFEST=/artifacts/manifest.json
USER 10001:10001
