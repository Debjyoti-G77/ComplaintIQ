import io
import json
import unittest
from datetime import date
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from complaintiq.cfpb import CFPBAPIClient, CFPBError

START, END = date(2024, 5, 1), date(2024, 5, 10)
SORT_DATE = 1715360400000


def hit(identifier, **fields):
    return {
        "_source": {"complaint_id": identifier, "date_received": "2024-05-10", **fields},
        "sort": [SORT_DATE, str(identifier)],
    }


def page(hits, total, breakpoints=None):
    return {
        "hits": {"hits": hits, "total": {"value": total, "relation": "eq"}},
        "_meta": {"break_points": {} if breakpoints is None else breakpoints},
    }


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def http_error(code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return HTTPError("https://example.invalid", code, "test status", headers, io.BytesIO())


class CFPBClientTests(unittest.TestCase):
    def setUp(self):
        self.open_url = self.enterContext(patch("complaintiq.cfpb.urlopen"))
        self.sleep = self.enterContext(patch("complaintiq.cfpb.time.sleep"))
        self.client = CFPBAPIClient(timeout=4)

    def query(self, index):
        request = self.open_url.call_args_list[index].args[0]
        return parse_qs(urlsplit(request.full_url).query)

    def test_multiple_pages_use_destination_breakpoint_and_cursor(self):
        breakpoints = {"2": [SORT_DATE, "4"], "3": [SORT_DATE, "2"]}
        self.open_url.side_effect = [
            response(page([hit(5), hit(4)], 5, breakpoints)),
            response(page([hit(3), hit(2)], 5, breakpoints)),
            response(page([hit(1)], 5)),
        ]

        result = self.client.fetch(START, END, page_size=2, max_records=10)

        self.assertEqual([r["complaint_id"] for r in result.records], ["5", "4", "3", "2", "1"])
        self.assertEqual(result.pages_fetched, 3)
        self.assertEqual(result.total_matches, 5)
        first = self.query(0)
        self.assertEqual(first["date_received_min"], ["2024-05-01"])
        self.assertEqual(first["date_received_max"], ["2024-05-10"])
        self.assertEqual(first["frm"], ["0"])
        self.assertNotIn("format", first)
        self.assertNotIn("search_after", first)
        self.assertEqual(self.query(1)["search_after"], [f"{SORT_DATE}_4"])
        self.assertEqual(self.query(1)["page"], ["2"])
        self.assertEqual(self.query(1)["frm"], ["2"])
        self.assertEqual(self.query(2)["search_after"], [f"{SORT_DATE}_2"])
        self.assertEqual(self.query(2)["frm"], ["4"])
        self.assertEqual(self.open_url.call_args.kwargs["timeout"], 4)

    def test_empty_results(self):
        self.open_url.return_value = response(page([], 0))

        result = self.client.fetch(START, END)

        self.assertEqual((result.records, result.pages_fetched, result.total_matches), ([], 1, 0))
        self.open_url.assert_called_once()

    def test_duplicates_across_pages_fail_the_run(self):
        self.open_url.side_effect = [
            response(page([hit(2)], 2, {"2": [SORT_DATE, "2"]})),
            response(page([hit("002")], 2)),
        ]
        with self.assertRaisesRegex(CFPBError, "duplicate complaint ID"):
            self.client.fetch(START, END, page_size=1)

    def test_malformed_responses_fail_without_retry(self):
        cases = [
            (b"<html>", "valid JSON"),
            ([], "hits object"),
            ({"hits": []}, "hits object"),
            (page([], -1), "exact nonnegative total"),
            (page([], 3), "inconsistent"),
            (page([{}], 1), "expected a complaint object"),
            (page([hit(True)], 1), "positive decimal identifier"),
            (page([hit(1, date_received="2024-02-31")], 1), "ISO date or timestamp"),
            (page([hit(1, zip_code=1234)], 1), "zip_code must be text"),
            ({**page([], 0), "timed_out": True}, "incomplete search"),
            ({**page([], 0), "_shards": {"failed": 1}}, "incomplete search"),
        ]
        for payload, message in cases:
            with self.subTest(message=message):
                self.open_url.reset_mock()
                self.open_url.return_value = (
                    io.BytesIO(payload) if isinstance(payload, bytes) else response(payload)
                )
                with self.assertRaisesRegex(CFPBError, message):
                    self.client.fetch(START, END)
                self.open_url.assert_called_once()
        self.sleep.assert_not_called()

    def test_retryable_status_and_network_timeout_back_off(self):
        self.open_url.side_effect = [
            http_error(503), URLError(TimeoutError("timed out")), http_error(429, 5),
            response(page([], 0)),
        ]

        self.assertEqual(self.client.fetch(START, END).total_matches, 0)

        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [1, 2, 5])
        self.assertEqual(self.open_url.call_count, 4)

    def test_retry_budget_exhaustion_fails(self):
        self.open_url.side_effect = [http_error(503), http_error(503), http_error(503)]
        with self.assertRaisesRegex(CFPBError, r"HTTP 503 .* after 3 attempt"):
            CFPBAPIClient(max_retries=2).fetch(START, END)
        self.assertEqual(self.open_url.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_non_retryable_status_fails_immediately(self):
        self.open_url.side_effect = http_error(403)
        with self.assertRaisesRegex(CFPBError, "HTTP 403"):
            self.client.fetch(START, END)
        self.open_url.assert_called_once()
        self.sleep.assert_not_called()

    def test_long_retry_after_stops_without_exceeding_wait_budget(self):
        self.open_url.side_effect = http_error(429, 120)
        with self.assertRaisesRegex(CFPBError, "beyond the 30s wait limit"):
            self.client.fetch(START, END)
        self.open_url.assert_called_once()
        self.sleep.assert_not_called()

    def test_exact_record_limit_keeps_server_page_size(self):
        self.open_url.side_effect = [
            response(page([hit(5), hit(4)], 5, {"2": [SORT_DATE, "4"]})),
            response(page([hit(3), hit(2)], 5)),
        ]

        result = self.client.fetch(START, END, page_size=2, max_records=3)

        self.assertEqual([r["complaint_id"] for r in result.records], ["5", "4", "3"])
        self.assertEqual(self.query(0)["size"], ["2"])
        self.assertEqual(self.query(1)["size"], ["2"])
        self.assertEqual(self.query(1)["frm"], ["2"])
        self.assertEqual(result.records_received, 4)
        self.assertEqual(self.open_url.call_count, 2)

    def test_limit_smaller_than_page_size_is_requested_exactly(self):
        self.open_url.return_value = response(page([hit(5)], 5))
        self.assertEqual(len(self.client.fetch(START, END, page_size=100, max_records=1).records), 1)
        self.assertEqual(self.query(0)["size"], ["1"])
        self.open_url.assert_called_once()

    def test_repeated_continuation_cursor_fails_without_third_request(self):
        repeated = [SORT_DATE, "3"]
        self.open_url.side_effect = [
            response(page([hit(3)], 3, {"2": repeated})),
            response(page([hit(2)], 3, {"3": repeated})),
        ]
        with self.assertRaisesRegex(CFPBError, "repeated continuation cursor"):
            self.client.fetch(START, END, page_size=1)
        self.assertEqual(self.open_url.call_count, 2)

    def test_missing_or_mismatched_breakpoint_fails(self):
        for breakpoints, message in [
            ({"1": [SORT_DATE, "3"]}, "missing or malformed"),
            ({"2": [SORT_DATE, "2"]}, "does not match"),
        ]:
            with self.subTest(breakpoints=breakpoints):
                self.open_url.return_value = response(page([hit(3)], 3, breakpoints))
                with self.assertRaisesRegex(CFPBError, message):
                    self.client.fetch(START, END, page_size=1)

    def test_match_count_drift_during_pagination_fails(self):
        self.open_url.side_effect = [
            response(page([hit(3)], 3, {"2": [SORT_DATE, "3"]})),
            response(page([hit(2)], 4)),
        ]
        with self.assertRaisesRegex(CFPBError, "match count changed"):
            self.client.fetch(START, END, page_size=1)

    def test_invalid_configuration_makes_no_request(self):
        with self.assertRaises(ValueError):
            self.client.fetch(END, START)
        for kwargs in ({"page_size": 0}, {"page_size": 101}, {"max_records": 0}, {"max_records": 1001}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.client.fetch(START, END, **kwargs)
        self.open_url.assert_not_called()
