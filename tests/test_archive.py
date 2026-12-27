import csv
import hashlib
import io
import json
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from complaintiq.archive import ArchiveError, REQUIRED_HEADERS, open_archive
from complaintiq.archive_profile import profile_archive

HEADERS = (*REQUIRED_HEADERS, "ZIP code", "Date sent to company", "Timely response?")
ROW = ("007", "2026-07-14", "Credit card", "Synthetic issue", "", "001XX", "", "Yes")


def csv_bytes(headers=HEADERS, rows=(ROW,), encoding="utf-8"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue().encode(encoding)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "sample.zip"

    def write_zip(self, content, name="complaints.csv"):
        with ZipFile(self.path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr(name, content)

    def read_records(self):
        with open_archive(self.path) as archive:
            return list(archive.records)

    def write_manifest(self):
        content = self.path.read_bytes()
        manifest = Path(f"{self.path}.provenance.json")
        manifest.write_text(json.dumps({
            "source_url": "https://files.consumerfinance.gov/f/documents/synthetic.zip",
            "archive_coverage_start": "2026-07-01",
            "archive_coverage_end": "2026-07-31",
            "downloaded_at_utc": "2026-12-20T00:00:00Z",
            "compressed_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "source_type": "cfpb_foia_narrative_archive",
            "source_format": "zip",
            "normalized_schema": "complaintiq.complaint.v1",
        }), encoding="utf-8")

    def test_streams_bom_multiline_and_missing_narrative_into_live_schema(self):
        narrative = 'Synthetic text with a comma, "quotes" and a newline\nExample.'
        second = ("8", "2026-07-16", "Debt collection", "Synthetic issue", narrative,
                  "002XX", "2026-07-17", "No")
        self.write_zip(csv_bytes(rows=(ROW, second), encoding="utf-8-sig"), "sub/complaints.csv")

        with open_archive(self.path) as archive:
            self.assertEqual(archive.member_name, "sub/complaints.csv")
            first = next(archive.records)
            self.assertEqual(first["complaint_id"], "7")
            self.assertEqual(first["zip_code"], "001XX")
            self.assertEqual(first["timely"], "Yes")
            self.assertIsNone(first["consumer_consent_provided"])
            self.assertIsNone(first["complaint_what_happened"])
            following = next(archive.records)
            self.assertEqual(following["complaint_what_happened"], narrative)
            self.assertEqual(following["date_sent_to_company"], "2026-07-17")
            with self.assertRaises(StopIteration):
                next(archive.records)

    def test_invalid_zip_signature_and_truncation(self):
        for content in (b"not a ZIP", b"PK\x03\x04truncated"):
            with self.subTest(content=content):
                self.path.write_bytes(content)
                with self.assertRaisesRegex(ArchiveError, "ZIP"):
                    self.read_records()

    def test_unsafe_paths(self):
        for name in ("../bad.csv", "/bad.csv", "C:/bad.csv", "a\\..\\bad.csv", "a//bad.csv"):
            with self.subTest(name=name):
                self.write_zip(csv_bytes(), name)
                with self.assertRaisesRegex(ArchiveError, "unsafe member path"):
                    self.read_records()

    def test_symlink_rejected(self):
        entry = ZipInfo("linked.csv")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.write_zip(b"elsewhere.csv", entry)
        with self.assertRaisesRegex(ArchiveError, "non-regular member"):
            self.read_records()

    def test_unsupported_member_type_or_multiple_files(self):
        self.write_zip(csv_bytes(), "complaints.xlsx")
        with self.assertRaisesRegex(ArchiveError, "exactly one CSV"):
            self.read_records()
        with ZipFile(self.path, "w") as archive:
            archive.writestr("one.csv", csv_bytes())
            archive.writestr("two.csv", csv_bytes())
        with self.assertRaisesRegex(ArchiveError, "exactly one CSV"):
            self.read_records()

    def test_compressed_and_uncompressed_limits(self):
        self.write_zip(csv_bytes())
        for name, message in (
            ("MAX_COMPRESSED_BYTES", "compressed limit"),
            ("MAX_UNCOMPRESSED_BYTES", "uncompressed size limit"),
        ):
            with self.subTest(name=name), patch(f"complaintiq.archive.{name}", 40):
                with self.assertRaisesRegex(ArchiveError, message):
                    self.read_records()

    def test_missing_and_duplicate_required_columns(self):
        self.write_zip(csv_bytes(headers=HEADERS[1:], rows=()))
        with self.assertRaisesRegex(ArchiveError, "missing required columns: Complaint ID"):
            self.read_records()
        self.write_zip(csv_bytes(headers=(*HEADERS, "complaint id"), rows=()))
        with self.assertRaisesRegex(ArchiveError, "duplicate headers"):
            self.read_records()

    def test_invalid_encoding_csv_syntax_and_row_width(self):
        for content, message in (
            (csv_bytes() + b"\xff", "valid UTF-8"),
            (csv_bytes(rows=()) + b'"unclosed\n', "malformed syntax"),
            (csv_bytes(rows=(ROW[:-1],)), "unexpected column count"),
        ):
            with self.subTest(message=message):
                self.write_zip(content)
                with self.assertRaisesRegex(ArchiveError, message):
                    self.read_records()

    def test_aggregate_profile_stride_limit_and_duplicates(self):
        repeated = ("7", "2026-07-15", "Credit card", "Synthetic issue",
                    "Synthetic narrative", "001XX", "", "Yes")
        self.write_zip(csv_bytes(rows=(ROW, ROW, repeated, ROW, ROW)))
        self.write_manifest()

        report = profile_archive(self.path, limit=2, stride=2)

        self.assertEqual(report["rows_scanned"], 3)
        self.assertEqual(report["records_inspected"], 2)
        self.assertEqual(report["with_narrative"], 1)
        self.assertEqual(report["duplicate_id_rows"], 1)
        self.assertEqual(report["distinct_repeated_ids"], 1)
        self.assertEqual(report["missing_values"]["complaint_what_happened"], 1)
        self.assertEqual(report["narrative_length_characters"]["median"], 19)
        self.assertEqual(report["product_counts_with_narrative_by_date"],
                         {"2026-07-15": {"Credit card": 1}})
        self.assertNotIn("Synthetic narrative", json.dumps(report))

    def test_provenance_checksum_mismatch_fails(self):
        self.write_zip(csv_bytes())
        self.write_manifest()
        content = self.path.read_bytes()
        self.path.write_bytes(bytes([content[0] ^ 1]) + content[1:])

        with self.assertRaisesRegex(ArchiveError, "checksum does not match"):
            profile_archive(self.path)
