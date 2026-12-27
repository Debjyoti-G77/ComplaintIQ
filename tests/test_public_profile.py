import importlib.util
import tempfile
import unittest
from pathlib import Path

from test_api import SyntheticAnalytics, request

AVAILABLE = all(importlib.util.find_spec(name) for name in ("fastapi", "duckdb"))
if AVAILABLE:
    from complaintiq.api import create_app
    from complaintiq.fixed_release import Release, check_release
    from complaintiq.public_analytics import load_fact
    from complaintiq.serving_analytics import Analytics, Scope, analytics_connection


@unittest.skipUnless(AVAILABLE, "install public serving dependencies")
class PublicProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_readiness_without_model_and_assistant(self):
        def forbidden(*_):
            self.fail("Public profile tried to load a private service")

        app = create_app(profile="public", model_loader=forbidden, analytics_loader=SyntheticAnalytics,
                         assistant_factory=forbidden)
        async with app.router.lifespan_context(app):
            self.assertEqual(await request(app, "/ready"), (200, {"status": "ready", "inference": False, "analytics": True}))
            self.assertEqual((await request(app, "/v1/classify", method="POST", body=b'{"narrative":"synthetic"}'))[0], 503)
            self.assertEqual((await request(app, "/v1/assistant/query", method="POST", body=b'{"question":"synthetic"}'))[0], 503)
            self.assertEqual((await request(app, "/_local/metrics"))[0], 404)
            status, config = await request(app, "/v1/ui/config")
            self.assertEqual((status, config["profile"], config["assistant_enabled"]), (200, "public", False))
            self.assertEqual((config["products"], config["states"], config["channels"]), ([], [], []))
            self.assertEqual((await request(app, "/v1/analytics/trends"))[0], 200)

    async def test_fixed_scope_blocks_filters_before_analytics(self):
        app = create_app(profile="public")
        for suffix in ("kpis?state=CA", "trends?grain=daily", "quality?start_date=2026-06-01",
                       "distributions?dimension=product&submission_channel=WEB"):
            path, query = suffix.split("?")
            status, body = await request(app, f"/v1/analytics/{path}", query=query)
            self.assertEqual(status, 422)
            self.assertEqual(body["code"], "unavailable_public_breakdown")

    def test_fixed_release_rejects_sparse_and_unapproved_distributions(self):
        from complaintiq.serving_analytics import Dimension, Grain

        with analytics_connection() as conn:
            conn.execute("""CREATE VIEW fact_complaints_daily AS
                SELECT day AS date_received, 'CREDIT_CARD' AS product, 'CA' AS state,
                       'WEB' AS submission_channel, 12::BIGINT AS complaint_count,
                       6::BIGINT AS timely_response_count, 6::BIGINT AS untimely_response_count,
                       0::BIGINT AS unknown_response_count
                FROM (VALUES (DATE '2026-05-01'), (DATE '2026-06-01'), (DATE '2026-07-01')) dates(day)""")
            native = Analytics(conn)
            scope = Scope()
            data = Release(totals=native.kpis(scope), months=native.trends(scope, Grain.monthly),
                           distributions={dim: native.distributions(scope, dim) for dim in Dimension},
                           quality=native.quality(scope))
            region = data.distributions[Dimension.state][0]
            with self.assertRaisesRegex(ValueError, "categories"):
                check_release(data)
            region.category = "West"
            check_release(data)
            data.months[0].untimely_response_count = 4
            with self.assertRaisesRegex(ValueError, "Sparse"):
                check_release(data)

    def test_typed_aggregate_keeps_filters_and_rejects_extra_fields(self):
        with tempfile.TemporaryDirectory() as temp, analytics_connection() as conn:
            path = Path(temp) / "fixture.parquet"
            query = """SELECT DATE '2026-06-01' AS date_received, 'CREDIT_CARD' AS product, 'CA' AS state,
                'WEB' AS submission_channel, 3::BIGINT AS complaint_count, 1::BIGINT AS timely_response_count,
                1::BIGINT AS untimely_response_count, 1::BIGINT AS unknown_response_count"""
            conn.sql(query + ", 111 AS complaint_id").write_parquet(str(path))
            with self.assertRaisesRegex(ValueError, "schema"):
                load_fact(conn, path)
            conn.sql(query).write_parquet(str(path))
            self.assertEqual(load_fact(conn, path), (1, 3))
            analytics = Analytics(conn)
            self.assertEqual(analytics.kpis(Scope(state="CA")).timely_response_rate, .5)
            self.assertEqual(analytics.kpis(Scope(state="TX")).complaint_count, 0)
