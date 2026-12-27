import importlib.util
import unittest
from datetime import date

if importlib.util.find_spec("duckdb"):
    import duckdb

    from complaintiq.analytics import query_metrics, reconcile


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "install requirements-analytics.txt")
class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.database = duckdb.connect()
        self.addCleanup(self.database.close)
        self.database.execute("""
            CREATE TABLE complaints_snapshot (
                complaint_id BIGINT, date_received DATE, product VARCHAR, state VARCHAR,
                submission_channel VARCHAR, timely_response BOOLEAN
            );
            INSERT INTO complaints_snapshot VALUES
                (1, '2026-05-01', 'DEBT', 'CA', 'WEB', TRUE),
                (2, '2026-05-01', 'DEBT', 'CA', 'WEB', FALSE),
                (3, '2026-05-01', 'DEBT', 'CA', 'WEB', NULL),
                (4, '2026-05-02', 'CARD', NULL, NULL, NULL),
                (5, '2026-05-03', 'CARD', 'TX', 'PHONE', TRUE),
                (6, '2026-07-15', 'DEBT', 'TX', 'PHONE', FALSE);
        """)

    def test_additive_fact_and_response_denominator(self):
        results = query_metrics(self.database, date(2026, 5, 1), date(2026, 5, 3))
        kpis, = results["executive_kpis"]
        self.assertEqual(kpis, {"complaint_count": 4, "timely_response_count": 1, "untimely_response_count": 1,
                                "unknown_response_count": 2, "known_response_count": 2, "timely_response_rate": 0.5})
        self.assertEqual(self.database.execute("SELECT COUNT(*) FROM fact_complaints_daily").fetchone(), (4,))
        card, debt = results["timely_response"]
        self.assertIsNone(card["timely_response_rate"])
        self.assertEqual(debt["timely_response_rate"], 0.5)
        self.assertEqual(results["state_distribution"][-1], {"state": None, "complaint_count": 1, "complaint_share": 0.25})
        self.assertEqual(results["submission_channel_distribution"][-1]["complaint_share"], 0.25)
        self.assertEqual(results["month_over_month"], [])

    def test_month_over_month_uses_previous_calendar_month(self):
        def months():
            return query_metrics(self.database, date(2026, 5, 1), date(2026, 8, 1))["month_over_month"]

        may, july = months()
        self.assertIsNone(may["complaint_change_rate"])
        self.assertIsNone(july["previous_complaint_count"])
        self.database.execute("INSERT INTO complaints_snapshot VALUES (7, '2026-06-01', 'DEBT', 'TX', 'WEB', TRUE)")
        may, june, july = months()
        self.assertEqual(june["previous_complaint_count"], may["complaint_count"])
        self.assertEqual(june["complaint_count_change"], -4)
        self.assertEqual(june["complaint_change_rate"], -0.8)
        self.assertEqual(july["complaint_change_rate"], 0.0)

    def test_reconciliation_catches_daily_mismatch_and_duplicate_id(self):
        manifest = {"full_snapshot": {"rows": 5}, "receipt_date_start": "2026-05-01",
                    "receipt_date_end": "2026-05-03",
                    "receipt_date_counts": {"2026-05-01": 3, "2026-05-02": 1, "2026-05-03": 1}}
        start, end = date(2026, 5, 1), date(2026, 5, 4)
        results = query_metrics(self.database, start, end)
        self.assertTrue(all(reconcile(results, manifest).values()))
        results["daily_trend"][0]["complaint_count"] = 2
        with self.assertRaisesRegex(ValueError, "daily_counts_and_coverage"):
            reconcile(results, manifest)
        self.database.execute("UPDATE complaints_snapshot SET complaint_id = 1 WHERE complaint_id = 2")
        results = query_metrics(self.database, start, end)
        self.assertEqual(results["data_quality"][0]["duplicate_complaint_id_count"], 1)
        with self.assertRaisesRegex(ValueError, "required_fields_and_ids"):
            reconcile(results, manifest)

    def test_empty_window_and_global_missing_date(self):
        self.database.execute("INSERT INTO complaints_snapshot VALUES (7, NULL, 'DEBT', NULL, NULL, TRUE)")
        results = query_metrics(self.database, date(2026, 6, 1), date(2026, 7, 1))
        self.assertEqual(results["executive_kpis"][0]["complaint_count"], 0)
        self.assertIsNone(results["executive_kpis"][0]["timely_response_rate"])
        self.assertEqual(results["data_quality"][0]["snapshot_missing_receipt_date_count"], 1)
        self.assertEqual(results["daily_trend"], [])
