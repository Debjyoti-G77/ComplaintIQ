"""Bounded process-local counters. Never inspect or log request or response bodies."""

import asyncio
import json
import logging
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from ipaddress import ip_address
from math import ceil, isfinite
from threading import Lock
from time import perf_counter


ACTIVE = ContextVar("complaintiq_observer", default=None)
LOGGER = logging.getLogger(__name__)
API_VERSION = "1.0.0"
LATENCY_MS = (0.1, 0.5, 1, 2, 5, 10, 25, 50, 100, 250, 500, 1000, 3000, 10000, 45000)
ENDPOINTS = frozenset({"/health", "/ready", "/v1/classify", "/v1/analytics/kpis", "/v1/analytics/trends",
                       "/v1/analytics/distributions", "/v1/analytics/quality", "/v1/assistant/query"})
TOOLS = frozenset({"executive_kpis", "complaint_trends", "distributions", "response_performance", "data_quality",
                   "search_knowledge"})
ASSISTANT_STATES = frozenset({"answered", "partial", "clarification", "unsupported", "unavailable", "timeout", "failed"})
BACKENDS = frozenset({"native", "mcp"})


def safe_version(value):
    # Version labels are operator/model metadata and are never sourced from the request.
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}", value) else "unknown"


def is_loopback(host):
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class Observer:
    def __init__(self, *, log_events=False):
        self.lock = Lock()
        self.log_events = log_events
        self.requests = defaultdict(lambda: (Counter(), [0] * (len(LATENCY_MS) + 1)))
        self.classification = Counter()
        self.assistant = defaultdict(Counter)
        self.tools = defaultdict(Counter)
        self.versions = {"application": API_VERSION}

    def request(self, path, status, elapsed):
        endpoint = path if path in ENDPOINTS else "other"
        status = status if 100 <= status <= 599 else 500
        with self.lock:
            statuses, histogram = self.requests[endpoint]
            statuses[str(status)] += 1
            histogram[bisect_left(LATENCY_MS, elapsed)] += 1
        if self.log_events:
            LOGGER.info("%s", json.dumps({"event": "request_completed", "endpoint": endpoint, "status": status,
                                          "latency_ms": round(elapsed, 3), "application": API_VERSION}))

    def prediction(self, confidence, review, abstain, version):
        bucket = "missing"
        if confidence is not None and isfinite(confidence) and 0 <= confidence <= 1:
            bucket = f"{min(int(confidence * 10), 9) / 10:.1f}"
        with self.lock:
            self.classification["predictions"] += 1
            self.classification["review"] += bool(review)
            self.classification["abstentions"] += bool(abstain)
            self.classification[f"confidence_{bucket}"] += 1
            self.versions["classifier"] = safe_version(version)

    def assistant_outcome(self, backend, status, model, provider):
        with self.lock:
            self.assistant[backend if backend in BACKENDS else "other"][status if status in ASSISTANT_STATES else "other"] += 1
            self.versions["assistant_model"] = safe_version(model)
            self.versions["assistant_provider"] = safe_version(provider)

    def tool_outcome(self, backend, name, outcome):
        if backend in BACKENDS and name in TOOLS and outcome in {"ok", "timeout", "cancelled", "failed"}:
            with self.lock:
                self.tools[f"{backend}:{name}"][outcome] += 1

    def snapshot(self):
        def percentile(histogram, ratio):
            threshold = ceil(sum(histogram) * ratio)
            count = 0
            for total, bound in zip(histogram, (*LATENCY_MS, None)):
                count += total
                if threshold and count >= threshold:
                    return bound
            return None

        with self.lock:
            return {"versions": dict(self.versions), "latency_bucket_upper_ms": LATENCY_MS,
                    "requests": {key: {"statuses": dict(statuses), "latency_ms_counts": list(histogram),
                                       "p50_upper_ms": percentile(histogram, .5), "p95_upper_ms": percentile(histogram, .95)}
                                 for key, (statuses, histogram) in self.requests.items()},
                    "classification": dict(self.classification),
                    "assistant": {key: dict(value) for key, value in self.assistant.items()},
                    "tools": {key: dict(value) for key, value in self.tools.items()}}


def record(action, *args):
    observer = ACTIVE.get()
    if observer is not None:
        try:
            getattr(observer, action)(*args)
        except Exception:
            # Telemetry cannot change serving outcomes or surface payload details.
            pass


@contextmanager
def observe_tool(backend, name):
    outcome = "ok"
    try:
        yield
    except TimeoutError:
        outcome = "timeout"
        raise
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception:
        outcome = "failed"
        raise
    finally:
        record("tool_outcome", backend, name, outcome)


class ObserveRequests:
    def __init__(self, app, observer):
        self.app, self.observer = app, observer

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/_local/metrics":
            await self.app(scope, receive, send)
            return
        context = ACTIVE.set(self.observer)
        start, status = perf_counter(), 500

        async def observed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, observed_send)
        finally:
            record("request", scope["path"], status, (perf_counter() - start) * 1000)
            ACTIVE.reset(context)
