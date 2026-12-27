import asyncio
import importlib.util
import json
import unittest
from html.parser import HTMLParser

AVAILABLE = all(importlib.util.find_spec(name) for name in ("fastapi", "duckdb", "scipy"))
if AVAILABLE:
    from complaintiq.api import create_app


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.assets = [], []

    def handle_starttag(self, tag, attributes):
        values = dict(attributes)
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "script" and "src" in values:
            self.assets.append(values["src"])
        if tag == "link" and values.get("rel") == "stylesheet":
            self.assets.append(values["href"])


async def get(app, path):
    events = []
    sent_request = False

    async def receive():
        nonlocal sent_request
        if sent_request:
            await asyncio.Future()
        sent_request = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(event):
        events.append(event)

    await app({"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "method": "GET", "path": path, "root_path": "", "scheme": "http",
               "headers": [], "query_string": b"", "client": ("127.0.0.1", 12345)}, receive, send)
    return events[0]["status"], dict(events[0]["headers"]), b"".join(event.get("body", b"") for event in events)


@unittest.skipUnless(AVAILABLE, "install local serving dependencies")
class FrontendTests(unittest.IsolatedAsyncioTestCase):
    async def test_shell_assets_and_private_file_isolation(self):
        app = create_app()
        status, headers, body = await get(app, "/")
        self.assertEqual(status, 200)
        self.assertIn(b"script-src 'self'", headers[b"content-security-policy"])
        page = Page()
        page.feed(body.decode())
        self.assertTrue({"overview", "classifier", "assistant", "evidence"} <= set(page.ids))
        self.assertEqual(len(page.ids), len(set(page.ids)))
        for asset in page.assets:
            self.assertTrue(asset.startswith("/assets/"))
            self.assertEqual((await get(app, asset))[0], 200)
        for private in ("/output/final-benchmark-v2/policy.json", "/data/snapshot.parquet", "/assets/../../api.py"):
            self.assertEqual((await get(app, private))[0], 404)

    async def test_public_filter_metadata_has_only_expected_fields(self):
        status, _, body = await get(create_app(), "/v1/ui/config")
        self.assertEqual(status, 200)
        config = json.loads(body)
        self.assertEqual(set(config), {"start_date", "end_date_exclusive", "products", "states", "channels", "assistant_enabled"})
        self.assertEqual((config["start_date"], config["end_date_exclusive"]), ("2026-05-01", "2026-08-01"))
        self.assertFalse(config["assistant_enabled"])
