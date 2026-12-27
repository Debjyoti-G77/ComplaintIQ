import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from complaintiq.cli import main

from test_cfpb import hit, page, response


class CLITests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.output = Path(directory) / "raw" / "complaints.ndjson"
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.open_url = self.enterContext(patch("complaintiq.cfpb.urlopen"))
        self.args = ["--start-date", "2024-05-01", "--end-date", "2024-05-10",
                     "--output", str(self.output)]

    def test_ndjson_preserves_optional_narratives_without_logging_them(self):
        narrative = "Synthetic text\nSecond line."
        self.open_url.return_value = response(page([
            hit(2, date_received="2024-05-10T12:00:00-05:00", zip_code="001XX",
                complaint_what_happened=narrative),
            hit(1),
        ], 2))

        self.assertEqual(main(self.args), 0)

        lines = self.output.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        first, second = [json.loads(line) for line in lines]
        self.assertEqual(first["date_received"], "2024-05-10")
        self.assertEqual(first["zip_code"], "001XX")
        self.assertEqual(first["complaint_what_happened"], narrative)
        self.assertIsNone(second["complaint_what_happened"])
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "pages_fetched": 1, "total_matches": 2, "records_received": 2, "records_saved": 2,
            "with_narrative": 1, "without_narrative": 1,
        })
        self.assertEqual(self.stderr.getvalue(), "")

    def test_later_page_failure_preserves_previous_export(self):
        self.output.parent.mkdir()
        self.output.write_text("previous export", encoding="utf-8")
        self.open_url.side_effect = [
            response(page([hit(3)], 3, {"2": [1715360400000, "3"]})),
            io.BytesIO(b"invalid JSON"),
        ]
        self.assertEqual(main(self.args + ["--page-size", "1"]), 1)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous export")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertIn("Page 2", self.stderr.getvalue())
        self.assertEqual(self.stdout.getvalue(), "")

    def test_empty_search_writes_empty_ndjson(self):
        self.open_url.return_value = response(page([], 0))
        self.assertEqual(main(self.args), 0)
        self.assertEqual(self.output.read_bytes(), b"")
