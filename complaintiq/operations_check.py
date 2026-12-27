"""Controlled local ASGI workload. All prompts, classifications and incidents are synthetic."""

import argparse
import asyncio
import json
import statistics
from collections import Counter
from pathlib import Path
from time import perf_counter

from .api import create_app
from .assistant import Assistant
from .drift_report import write_report
from .monitoring import distribution, operational_alerts, rate_shift
from .observability import Observer
from .serving_analytics import KPIs


class SyntheticAnalytics:
    def kpis(self, scope):
        if scope.product == "MORTGAGE":
            raise RuntimeError("Simulated local tool failure")
        if scope.product == "CREDIT_CARD":
            raise TimeoutError("Simulated tool timeout")
        return KPIs(complaint_count=100, timely_response_count=98, untimely_response_count=2,
                    unknown_response_count=0, known_response_count=100, timely_response_rate=.98)

    def close(self):
        pass


class SyntheticClassifier:
    def predict(self, text):
        review = text == "synthetic-review" or not text
        return {"predicted_category": None if not text else "Mortgage" if review else "Credit card",
                "calibrated_confidence": None if not text else .40 if review else .92,
                "human_review": review, "model_version": "synthetic-policy"}


class SyntheticProvider:
    name = "synthetic-local"
    model = "synthetic-provider"

    async def check(self):
        pass

    async def chat(self, messages, *, tools=None, schema=None):
        if tools:
            scenario = messages[-1]["content"]
            args = {"product": "MORTGAGE"} if "MORTGAGE" in scenario else (
                {"product": "CREDIT_CARD"} if "CREDIT_CARD" in scenario else {})
            return {"tool_calls": [{"function": {"name": "executive_kpis", "arguments": args}}]}
        return {"content": '{"layout":"summary","evidence_ids":["metric-1"]}'}


async def asgi_call(app, path, *, method="GET", body=None, query="", host="127.0.0.1"):
    messages = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode() if body is not None else b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app({"type": "http", "method": method, "path": path, "root_path": "", "scheme": "http",
               "client": (host, 12345), "query_string": query.encode(),
               "headers": [(b"content-type", b"application/json")]}, receive, send)
    return messages[0]["status"], json.loads(messages[-1]["body"])


def synthetic_app(observer=None):
    return create_app(model_loader=SyntheticClassifier, analytics_loader=SyntheticAnalytics,
                      assistant_factory=lambda analytics: Assistant(analytics, SyntheticProvider()), observer=observer)


async def cohort(incident):
    observer = Observer()
    app = synthetic_app(observer)
    blocks, categories = [], Counter()
    async with app.router.lifespan_context(app):
        for day in range(8):
            reviews = 0
            for index in range(75):
                low = (index + day) % 10 < (6 if incident else 2)
                text = "synthetic-review" if low else "synthetic-straightforward"
                status, outcome = await asgi_call(app, "/v1/classify", method="POST", body={"narrative": text})
                if status != 200:
                    raise ValueError("Simulation classifier did not respond")
                reviews += outcome["human_review"]
                categories[outcome["predicted_category"]] += 1
            blocks.append((reviews, 75))
    return observer.snapshot(), blocks, categories


async def reliability(incident, repeats=40):
    observer = Observer()
    app = synthetic_app(observer)
    async with app.router.lifespan_context(app):
        for index in range(repeats):
            fail = incident and index % 4 < 2
            question = "Give the complaint total for MORTGAGE." if index % 4 == 0 else "Give the complaint total for CREDIT_CARD."
            await asgi_call(app, "/v1/analytics/kpis", query="product=MORTGAGE" if fail else "")
            await asgi_call(app, "/v1/assistant/query", method="POST",
                            body={"question": question if fail else "Give the overall complaint total."})
    snapshot = observer.snapshot()
    return {"snapshot": snapshot, "alerts": operational_alerts(snapshot)}


async def overhead():
    apps = {"disabled": synthetic_app(), "enabled": synthetic_app(Observer())}
    samples = {key: [] for key in apps}
    async with apps["disabled"].router.lifespan_context(apps["disabled"]), apps["enabled"].router.lifespan_context(apps["enabled"]):
        for app in apps.values():
            for _ in range(20):
                assert (await asgi_call(app, "/health"))[0] == 200
        for index in range(600):
            for key in (apps if index % 2 == 0 else reversed(apps)):
                began = perf_counter()
                status, _ = await asgi_call(apps[key], "/health")
                samples[key].append((perf_counter() - began) * 1_000_000)
                assert status == 200
    medians = {key: statistics.median(values) for key, values in samples.items()}
    return {"requests_each": 600, "method": "paired alternating in-process ASGI GET /health after 20 warmups each",
            "medians_microseconds": medians, "enabled_minus_disabled_microseconds": medians["enabled"] - medians["disabled"]}


async def check():
    baseline, reference, base_categories = await cohort(False)
    incident, changed, changed_categories = await cohort(True)
    prefix = "confidence_"
    hist = [{key.removeprefix(prefix): count for key, count in row["classification"].items() if key.startswith(prefix)}
            for row in (baseline, incident)]
    return {"kind": "simulated_operational_incidents", "normal_classification": baseline, "shifted_classification": incident,
            "simulated_prediction_drift": distribution(dict(base_categories), dict(changed_categories)),
            "simulated_confidence_drift": distribution(*hist),
            "simulated_review_shift": rate_shift(reference, changed, increase_only=True, effect=.03),
            "normal_reliability": await reliability(False), "failed_reliability": await reliability(True),
            "insufficient_reliability": await reliability(True, 3),
            "insufficient_distribution": distribution({"a": 10}, {"a": 10}), "overhead": await overhead()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path to preserve earlier reports")
    result = asyncio.run(check())
    write_report(args.output, result)
    print(f"Wrote synthetic operational report to {args.output}")


if __name__ == "__main__":
    main()
