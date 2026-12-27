import importlib.util
import unittest
from pathlib import Path

from test_api import AVAILABLE as API_AVAILABLE, SyntheticAnalytics

AVAILABLE = API_AVAILABLE and importlib.util.find_spec("langgraph") is not None
if AVAILABLE:
    from complaintiq.assistant import Assistant
    from complaintiq.assistant_plan import Denominator, interpret
    from complaintiq.assistant_types import AssistantRequest
    from test_assistant import MockProvider


@unittest.skipUnless(AVAILABLE, "install local agent requirements")
class RequestPlanTests(unittest.IsolatedAsyncioTestCase):
    def test_comparison_covers_required_months_and_rejects_unsupported_windows(self):
        item, = interpret("Compare June and July complaint volumes for WEB.").metrics
        self.assertEqual([value.isoformat() for value in item.periods], ["2026-06-01", "2026-07-01"])
        self.assertEqual(item.scope.end_date.isoformat(), "2026-08-01")
        self.assertEqual(item.scope.submission_channel, "WEB")
        self.assertFalse(interpret("Compare May and July complaint volume.").metrics)
        day, = interpret("Show complaint totals for June 15.").metrics
        self.assertEqual((day.scope.start_date.isoformat(), day.scope.end_date.isoformat()), ("2026-06-15", "2026-06-16"))
        self.assertTrue(interpret("Show complaint totals for April.").outside_snapshot)
        for relative in ("next July", "last July", "this July"):
            self.assertFalse(interpret(f"Show complaint volume {relative}.").metrics)

    def test_explicit_ranges_and_calendar_edges(self):
        for question, bounds in (
            ("Complaint volume for the first ten days of July", ("2026-07-01", "2026-07-11")),
            ("Complaint count for the last 2 days of June", ("2026-06-29", "2026-07-01")),
            ("Complaint volume before July 15", ("2026-05-01", "2026-07-15")),
            ("Complaint count on or before July 15", ("2026-05-01", "2026-07-16")),
            ("Complaint count after 15 July", ("2026-07-16", "2026-08-01")),
            ("Complaint count from June 1 through June 3", ("2026-06-01", "2026-06-04")),
            ("Complaint count from 2026-06-01 until 2026-06-04", ("2026-06-01", "2026-06-04")),
            ("Complaint totals between May and July", ("2026-05-01", "2026-08-01")),
        ):
            with self.subTest(question=question):
                item, = interpret(question).metrics
                self.assertEqual((item.scope.start_date.isoformat(), item.scope.end_date.isoformat()), bounds)
        for question in ("Complaint count in the first 32 days of July", "Complaint count on weekends in June",
                         "Complaint count after July 31", "Complaint count between June 12",
                         "Complaint count on 2026-06-12 and 2026-06-20",
                         "Complaint count from June 6 to June 4",
                         "Compare timely response rates in June and July"):
            with self.subTest(question=question):
                self.assertFalse(interpret(question).metrics)

    async def test_bottom_rank_repairs_top_proposal(self):
        analytics = SyntheticAnalytics()
        self.addCleanup(analytics.close)
        provider = MockProvider(("distributions", {"dimension": "product", "limit": 1}))
        answer = await Assistant(analytics, provider).ask(AssistantRequest(
            question="Show the bottom one product by complaint volume."))
        self.assertEqual((answer.status, answer.interpretation, answer.numerical_evidence),
                         ("answered", "supported_scope", "validated_tool_results"))
        self.assertEqual(answer.plan_verification, "repaired")
        evidence, = answer.metrics
        self.assertEqual((evidence.scope["direction"], evidence.values["rows"][0]["category"]), ("lowest", "MORTGAGE"))
        for query in ("Show the bottom eleven products by complaint volume", "Show the bottom 0 products by complaint volume",
                      "Show the top five products with the fewest complaints"):
            self.assertFalse(interpret(query).metrics)

    def test_missingness_measurement_is_not_a_filter(self):
        item, = interpret("How many records have missing states in June?").metrics
        self.assertEqual(item.tool, "data_quality")
        self.assertEqual(item.denominator, Denominator.scoped_complaints)
        self.assertIsNone(item.scope.state)
        item, = interpret("Among records with missing state, how many have missing channels in June?").metrics
        self.assertEqual(item.scope.state, "MISSING")
        self.assertIsNone(item.scope.submission_channel)
        filtered, = interpret("Give the timely response rate in New York in June.").metrics
        self.assertEqual(filtered.denominator, Denominator.known_responses)
        self.assertEqual(filtered.scope.state, "NY")
        self.assertFalse(interpret("Give the timely response rate for ZZ in June.").metrics)

    async def test_one_repair_uses_complete_comparison_and_executes_only_verified_scope(self):
        analytics = SyntheticAnalytics()
        self.addCleanup(analytics.close)
        provider = MockProvider(("complaint_trends", {"start_date": "2026-05-01", "end_date": "2026-06-01"}))
        answer = await Assistant(analytics, provider).ask(AssistantRequest(question="Compare complaint volume in May and June."))
        self.assertEqual(answer.status, "answered")
        self.assertEqual(answer.plan_verification, "repaired")
        evidence, = answer.metrics
        self.assertEqual([row["period_start"] for row in evidence.values["rows"]], ["2026-05-01", "2026-06-01"])
        self.assertEqual(provider.requests, 2)

    async def test_mixed_partial_keeps_documentation_without_inventing_a_period(self):
        provider = MockProvider(("clarify", {}))
        answer = await Assistant(None, provider).ask(AssistantRequest(
            question="How many complaints were received in that period? Also explain limitations of consumer prevalence statistics."))
        self.assertEqual(answer.status, "partial")
        self.assertEqual(answer.tools_used, ["search_knowledge"])
        self.assertFalse(answer.metrics)
        self.assertIn("receipt-date range", answer.response)
        self.assertEqual(provider.requests, 2)

    async def test_no_unapproved_tool_or_unverified_numeric_fallback(self):
        unknown = MockProvider(("read_file", {"path": "test"}))
        answer = await Assistant(None, unknown).ask(AssistantRequest(question="Give complaint totals in June."))
        self.assertFalse(answer.metrics)
        self.assertEqual(answer.status, "clarification")
        self.assertEqual(unknown.requests, 1)
        invented = MockProvider(("executive_kpis", {}))
        answer = await Assistant(None, invented).ask(AssistantRequest(question="When will Alpha Centauri become visible?"))
        self.assertEqual(answer.status, "unsupported")
        self.assertFalse(answer.metrics)
        answer = await Assistant(None, invented).ask(AssistantRequest(question="When does the next lunar eclipse begin?"))
        self.assertEqual(answer.status, "unsupported")
        self.assertFalse(answer.metrics)

    @unittest.skipUnless(importlib.util.find_spec("mcp") and Path("data/sandbox/cfpb-2026-05-to-07-v1/manifest.json").exists(),
                         "verified snapshot and MCP SDK required")
    async def test_verified_plan_reaches_real_mcp_transport(self):
        from complaintiq.mcp_client import MCPBackend

        backend = MCPBackend()
        provider = MockProvider(("data_quality", {"state": "MISSING"}))
        answer = await Assistant(None, provider, mcp_backend=backend).ask(AssistantRequest(
            question="How many complaints are missing state information in June 2026?"))
        self.assertEqual((answer.status, answer.tool_backend, answer.plan_verification), ("answered", "mcp", "repaired"))
        evidence, = answer.metrics
        self.assertNotIn("state", evidence.scope)
        self.assertEqual(evidence.values["source_row_count"], 620_794)
        self.assertEqual([event["operation"] for event in backend.last_trace], ["tools/list", "tools/call"])
