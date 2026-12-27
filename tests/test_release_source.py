"""Mandatory artifact-free smoke checks for the documented CI environment."""

import unittest
from unittest.mock import patch

from complaintiq.api import create_app
from complaintiq.demo import open_demo

from test_api import request


class SourceWalkthroughTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_reaches_readiness_with_synthetic_filters(self):
        app = create_app(profile="demo")
        async with app.router.lifespan_context(app):
            status, ready = await request(app, "/ready")
            self.assertEqual((status, ready["analytics"], ready["inference"]), (200, True, False))
            status, kpis = await request(app, "/v1/analytics/kpis")
            self.assertEqual((status, kpis["complaint_count"], kpis["known_response_count"]), (200, 112, 110))
            status, kpis = await request(app, "/v1/analytics/kpis", query="state=CA")
            self.assertEqual((status, kpis["complaint_count"]), (200, 74))
            _, config = await request(app, "/v1/ui/config")
            self.assertEqual(config["profile"], "demo")

    async def test_analytics_only_rejects_post_before_reading_body(self):
        for profile in ("demo", "public"):
            app = create_app(profile=profile)
            for path in ("/v1/classify", "/v1/assistant/query"):
                events = []

                async def receive():
                    self.fail("Disabled endpoint tried to read a request body")

                async def send(event):
                    events.append(event)

                await app({"type": "http", "method": "POST", "path": path, "root_path": "", "scheme": "http",
                           "query_string": b"", "headers": []}, receive, send)
                self.assertEqual(events[0]["status"], 503)

    async def test_synthetic_backend_uses_actual_complaintiq_mcp_contract(self):
        from complaintiq.mcp_client import MCPBackend, server_parameters

        command = ("import asyncio; from pathlib import Path; from complaintiq.demo import open_demo; "
                   "from complaintiq.mcp_server import create_server, serve; "
                   "asyncio.run(serve(create_server(Path('.'), analytics_loader=open_demo)))")
        params = server_parameters().model_copy(update={"args": ["-c", command]})
        backend = MCPBackend()
        with patch("complaintiq.mcp_client.server_parameters", return_value=params):
            async with backend.session() as invoke:
                kpis = await invoke("executive_kpis", {"state": "CA"})
                bottom = await invoke("distributions", {"dimension": "product", "direction": "lowest", "limit": 1})
        with open_demo().connection as connection:
            expected, = connection.execute(
                "SELECT SUM(complaint_count) FROM fact_complaints_daily WHERE state='CA'").fetchone()
        self.assertEqual(kpis.complaint_count, expected)
        self.assertEqual((bottom[0].category, bottom[0].complaint_count), ("DEBT_COLLECTION", 10))
        self.assertEqual([event["operation"] for event in backend.last_trace], ["tools/list", "tools/call", "tools/call"])
