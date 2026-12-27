import importlib.util
import json
import unittest
from pathlib import Path

AVAILABLE = all(importlib.util.find_spec(name) for name in ("fastapi", "duckdb", "scipy"))
if AVAILABLE:
    import duckdb
    from complaintiq.api import MAX_TEXT, create_app, open_model
    from complaintiq.serving_analytics import Analytics, Scope

BUNDLE = Path("output/final-benchmark-v2")
EXAMPLE = "A synthetic example: my credit card was charged twice for the same purchase."


class SyntheticAnalytics(Analytics if AVAILABLE else object):
    def __init__(self):
        connection = duckdb.connect(config={"threads": "1"})
        connection.execute("""CREATE TABLE fact_complaints_daily AS SELECT * FROM (VALUES
        (DATE '2026-05-01', 'CREDIT_CARD', 'CA', 'WEB', 3, 1, 1, 1),
        (DATE '2026-05-02', 'MORTGAGE', NULL, NULL, 2, 2, 0, 0),
        (DATE '2026-06-01', 'CREDIT_CARD', 'TX', 'PHONE', 4, 4, 0, 0))
        t(date_received, product, state, submission_channel, complaint_count, timely_response_count,
          untimely_response_count, unknown_response_count)""")
        super().__init__(connection)


async def request(app, path, *, method="GET", query="", body=b""):
    events = []
    chunks = iter([body[:len(body)//2], body[len(body)//2:]])
    more = iter([True, False])

    async def receive():
        return {"type": "http.request", "body": next(chunks), "more_body": next(more)}

    async def emit(message):
        events.append(message)

    await app({"type": "http", "method": method, "path": path, "root_path": "", "scheme": "http",
               "query_string": query.encode(), "headers": [(b"content-type", b"application/json")]}, receive, emit)
    return events[0]["status"], json.loads(events[-1]["body"])


@unittest.skipUnless(AVAILABLE, "install requirements-serve.txt")
class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_metric_definitions_and_approved_filters(self):
        app = create_app(model_loader=lambda: object(), analytics_loader=SyntheticAnalytics)
        async with app.router.lifespan_context(app):
            self.assertEqual((await request(app, "/ready"))[0], 200)
            status, kpis = await request(app, "/v1/analytics/kpis", query="product=CREDIT_CARD&state=CA")
            self.assertEqual(status, 200)
            self.assertEqual((kpis["complaint_count"], kpis["timely_response_rate"], kpis["unknown_response_count"]),
                             (3, 0.5, 1))
            _, quality = await request(app, "/v1/analytics/quality", query="state=MISSING&submission_channel=MISSING")
            self.assertEqual((quality["source_row_count"], quality["missing_state_count"]), (2, 2))
            _, rows = await request(app, "/v1/analytics/distributions", query="dimension=state")
            self.assertEqual(sum(row["complaint_count"] for row in rows), 9)
            self.assertTrue(any(row["category"] is None for row in rows))
            _, trends = await request(app, "/v1/analytics/trends", query="grain=monthly&product=CREDIT_CARD")
            self.assertEqual([row["complaint_count"] for row in trends], [3, 4])
            _, empty = await request(app, "/v1/analytics/kpis", query="product=MORTGAGE&state=CA")
            self.assertIsNone(empty["timely_response_rate"])

    async def test_validation_does_not_echo_sensitive_inputs(self):
        app = create_app()
        for query in ("state=CA%27%20OR%201%3D1", "sql=SELECT", "start_date=2026-04-30", "end_date=2026-05-01"):
            status, payload = await request(app, "/v1/analytics/kpis", query=query)
            self.assertEqual((status, payload["code"]), (422, "invalid_request"))
        for body, expected in ((b"{", 422), (b'{"narrative":27}', 422),
                               (json.dumps({"narrative": "x" * (MAX_TEXT + 1)}).encode(), 422),
                               (b"x" * 65_537, 413)):
            status, payload = await request(app, "/v1/classify", method="POST", body=body)
            self.assertEqual(status, expected)
            self.assertNotIn("input", payload)

    async def test_readiness_is_independent_of_liveness(self):
        def missing():
            raise FileNotFoundError("internal filename")

        app = create_app(model_loader=missing, analytics_loader=missing)
        with self.assertLogs("complaintiq.api", level="ERROR") as logs:
            async with app.router.lifespan_context(app):
                self.assertEqual((await request(app, "/health"))[0], 200)
                self.assertEqual(await request(app, "/ready"), (503, {"status": "not_ready", "inference": False, "analytics": False}))
                self.assertEqual((await request(app, "/v1/analytics/kpis"))[0], 503)
        self.assertNotIn("internal filename", str(logs.output))

    @unittest.skipUnless((BUNDLE / "policy.json").is_file(), "local frozen bundle required")
    async def test_inference_uses_exact_frozen_policy_once(self):
        model = open_model(BUNDLE)
        calls = []

        def load():
            calls.append(True)
            return model

        app = create_app(model_loader=load, analytics_loader=SyntheticAnalytics)
        async with app.router.lifespan_context(app):
            self.assertTrue(model.predict("weather")['human_review'])
            for text in (EXAMPLE, "weather", " \t"):
                status, payload = await request(app, "/v1/classify", method="POST",
                                                body=json.dumps({"narrative": text}).encode())
                self.assertEqual((status, payload), (200, model.predict(text)))
            self.assertIsNone(model.predict("")["calibrated_confidence"])
        self.assertEqual(calls, [True])
