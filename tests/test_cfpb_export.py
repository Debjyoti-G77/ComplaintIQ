from datetime import date
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from complaintiq.cfpb import CFPBAPIClient, CFPBError, CFPBLimitError
from complaintiq.cfpb_export import csv_records

DAY = date(2026, 7, 13)
HEADER = b"Complaint ID,Date received,Product,State,Submitted via,Timely response?,Consumer narrative\n"


def row(identifier, day="2026-07-13"):
    return f'{identifier},{day},Credit card,NY,Web,Yes,"private\ntext"\n'.encode()


class Response(BytesIO):
    def __init__(self, body, length=None):
        super().__init__(body)
        self.headers = Message()
        self.headers["Content-Type"] = "text/csv; charset=utf-8"
        if length is not None:
            self.headers["Content-Length"] = str(length)


class CSVExportTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=CFPBAPIClient)
        self.client.timeout = 30
        self.open = self.enterContext(patch("complaintiq.cfpb_export.urlopen"))

    def test_complete_day_over_json_limit_and_privacy(self):
        count = 10_001
        body = HEADER + b"".join(row(identifier) for identifier in range(1, count + 1))
        self.open.return_value = Response(body, len(body))
        self.client.exact_count.side_effect = [count, count]
        records = list(csv_records(self.client, DAY, DAY))
        self.assertEqual(len(records), count)
        self.assertEqual(records[-1]["complaint_id"], str(count))
        self.assertIsNone(records[-1]["complaint_what_happened"])
        self.assertNotIn("private", str(records[-1]))
        self.assertEqual(self.client.exact_count.call_count, 2)
        query = parse_qs(urlsplit(self.open.call_args.args[0].full_url).query)
        self.assertEqual(query["format"], ["csv"])
        self.assertEqual(query["date_received_min"], [DAY.isoformat()])
        self.assertEqual(query["date_received_max"], [DAY.isoformat()])

    def test_short_export_duplicate_out_of_scope_and_count_drift(self):
        cases = [
            (HEADER + row(1), [2], "reconciliation"),
            (HEADER + row(1) * 2, [2], "duplicate"),
            (HEADER + row(1, "2026-07-14"), [1], "outside"),
            (HEADER + row(1), [1, 2], "reconciliation"),
            (b"Complaint ID,Date received,Product\n" + row(1), [1], "headers"),
            (HEADER + row(1)[:-1], [1], "truncated"),
        ]
        for body, counts, message in cases:
            with self.subTest(message=message):
                self.open.return_value = Response(body)
                self.client.exact_count.side_effect = counts
                with self.assertRaisesRegex(CFPBError, message):
                    list(csv_records(self.client, DAY, DAY))

    def test_interrupted_transfer_and_mismatching_content_length(self):
        stream = Response(HEADER + row(1))
        original = stream.readline

        def read(size):
            value = original(size)
            if not value:
                raise IncompleteRead(b"", 12)
            return value

        stream.readline = read
        self.open.return_value = stream
        self.client.exact_count.return_value = 1
        with self.assertRaisesRegex(CFPBError, "interrupted"):
            list(csv_records(self.client, DAY, DAY))
        body = HEADER + row(1)
        self.open.return_value = Response(body, len(body) + 1)
        with self.assertRaisesRegex(CFPBError, "Content-Length"):
            list(csv_records(self.client, DAY, DAY))

    def test_rejects_unbounded_and_non_exact_counts(self):
        self.client.exact_count.return_value = 100_001
        with self.assertRaises(CFPBLimitError):
            list(csv_records(self.client, DAY, DAY))
        self.open.assert_not_called()
        client = CFPBAPIClient()
        for total in ({"value": 10_000, "relation": "gte"}, 10_000):
            with patch.object(client, "_request", return_value={"hits": {"hits": [{}], "total": total}}):
                with self.assertRaisesRegex(CFPBError, "exact"):
                    client.exact_count(DAY, DAY)
