import importlib.util
import os
import unittest
from unittest.mock import patch

from complaintiq.observability import ACTIVE, Observer, observe_tool

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
HAS_SERVICE = all(importlib.util.find_spec(name) for name in ("duckdb", "scipy", "fastapi", "langgraph"))
if HAS_NUMPY:
    from complaintiq.monitoring import distribution, operational_alerts, rate_shift
if HAS_SERVICE:
    from complaintiq.assistant_eval import Case, expected_evidence, score
    from complaintiq.assistant_tools import ANALYTICS_SOURCE
    from complaintiq.assistant_types import AssistantAnswer
    from complaintiq.operations_check import SyntheticAnalytics, asgi_call, synthetic_app


@unittest.skipUnless(HAS_NUMPY, "NumPy is required for monitoring calculations")
class DriftTests(unittest.TestCase):
    def test_divergence_bounds_smoothing_and_thresholds(self):
        same = distribution({"a": 400, "b": 200}, {"a": 400, "b": 200})
        self.assertEqual((same["js_divergence_bits"], same["psi"], same["status"]), (0, 0, "ok"))
        shifted = distribution({"a": 600}, {"b": 600})
        self.assertEqual(shifted["status"], "warning")
        self.assertTrue(.95 < shifted["js_divergence_bits"] <= 1 and shifted["psi"] > .25)
        self.assertEqual(distribution({"a": 499}, {"a": 500})["status"], "insufficient")
        with self.assertRaises(ValueError):
            distribution({"a": -1}, {"b": 10})

    def test_rate_threshold_requires_adequate_blocks_and_effect(self):
        before, after = [(20, 100)] * 8, [(50, 100)] * 8
        report = rate_shift(before, after, effect=.03, increase_only=True)
        self.assertEqual(report["status"], "warning")
        self.assertAlmostEqual(report["interval_95"][0], .3)
        self.assertEqual(rate_shift(after, before, effect=.03, increase_only=True)["status"], "ok")
        self.assertEqual(rate_shift(before[:6], after, effect=.03)["status"], "insufficient")

    def test_operational_alert_thresholds_and_low_support(self):
        observer = Observer()
        observer.request("/v1/assistant/query", 502, 10)
        observer.tool_outcome("mcp", "search_knowledge", "timeout")
        self.assertEqual(operational_alerts(observer.snapshot())["tool_failures"]["status"], "insufficient")
        for _ in range(29):
            observer.request("/v1/assistant/query", 503, 25)
            observer.tool_outcome("mcp", "search_knowledge", "failed")
        self.assertEqual({key: item["status"] for key, item in operational_alerts(observer.snapshot()).items()},
                         {"api_5xx": "warning", "tool_failures": "warning"})


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_status_and_bounded_labels(self):
        observer = Observer()
        token = ACTIVE.set(observer)
        try:
            with self.assertRaises(TimeoutError), observe_tool("mcp", "executive_kpis"):
                raise TimeoutError("must not leak")
            with observe_tool("native", "search_knowledge"):
                pass
        finally:
            ACTIVE.reset(token)
        for index in range(100):
            observer.request(f"/private-{index}", 404, index)
        result = observer.snapshot()
        self.assertEqual(result["tools"], {"mcp:executive_kpis": {"timeout": 1}, "native:search_knowledge": {"ok": 1}})
        self.assertEqual(list(result["requests"]), ["other"])
        self.assertNotIn("must not leak", repr(result))


@unittest.skipUnless(HAS_SERVICE, "install agent and serving dependencies")
class MonitoringIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_privacy_and_diagnostics_access(self):
        observer = Observer(log_events=True)
        with patch.dict(os.environ, {"COMPLAINTIQ_DIAGNOSTICS": "1"}):
            app = synthetic_app(observer)
        async with app.router.lifespan_context(app):
            with self.assertLogs("complaintiq.observability", level="INFO") as logs:
                await asgi_call(app, "/v1/classify", method="POST", body={"narrative": "PRIVATE-NARRATIVE"})
                await asgi_call(app, "/v1/assistant/query", method="POST", body={"question": "Give complaint KPIs. PRIVATE-PROMPT"})
                await asgi_call(app, "/credential-private-path", query="password=SECRET-VALUE")
            self.assertEqual((await asgi_call(app, "/_local/metrics", host="10.0.0.10"))[0], 404)
            status, snapshot = await asgi_call(app, "/_local/metrics")
            self.assertEqual(status, 200)
            self.assertIn("native:executive_kpis", snapshot["tools"])
            output = repr(snapshot) + repr(logs.output)
            for word in ("PRIVATE-NARRATIVE", "PRIVATE-PROMPT", "credential-private-path", "SECRET-VALUE"):
                self.assertNotIn(word, output)

    async def test_observer_errors_and_disabled_endpoint(self):
        class BrokenObserver(Observer):
            def request(self, *args):
                raise RuntimeError("simulated sink failure")

            def prediction(self, *args):
                raise RuntimeError("simulated sink failure")

        app = synthetic_app(BrokenObserver())
        async with app.router.lifespan_context(app):
            self.assertEqual((await asgi_call(app, "/health"))[0], 200)
            self.assertEqual((await asgi_call(app, "/v1/classify", method="POST", body={"narrative": ""}))[0], 200)
            self.assertEqual((await asgi_call(app, "/_local/metrics"))[0], 404)

    def test_evaluation_discriminates_correct_values_from_wrong_scope_or_attempts(self):
        case = Case("fixture", "numerical", "Give complaint KPIs", operations=(("executive_kpis", {}),))
        expected = expected_evidence(case, SyntheticAnalytics())
        metric, text = expected[0]
        answer = AssistantAnswer(status="answered", response=text, metrics=[metric], sources=[ANALYTICS_SOURCE],
                                 tools_used=["executive_kpis"], provider="synthetic", model="synthetic")
        tools = {"native:executive_kpis": {"ok": 1}}
        self.assertTrue(all(score(case, answer, expected, tools).values()))
        wrong = metric.model_copy(update={"scope": metric.scope | {"state": "CA"}})
        result = score(case, answer.model_copy(update={"metrics": [wrong]}), expected, {"native:executive_kpis": {"ok": 2}})
        self.assertFalse(result["numeric_evidence_and_scope"])
        self.assertFalse(result["tools"])
