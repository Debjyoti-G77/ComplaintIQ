import csv
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from complaintiq.archive import NORMALIZED_SCHEMA, REQUIRED_HEADERS, SOURCE_TYPE

if importlib.util.find_spec("pyarrow"):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from complaintiq import sandbox_snapshot as snapshot


@unittest.skipUnless(importlib.util.find_spec("pyarrow"), "install requirements-parquet.txt")
class SandboxSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.reference = self.directory / "reference.json"
        self.output = self.directory / "output"

    def make_sources(self, *, conflict=False, out_of_window=False):
        profiles, archives = {}, []
        for index, (start, end) in enumerate(snapshot.WINDOWS):
            path = self.directory / f"month-{index}.zip"
            rows = [(index * 100 + number, start, "Debt collection") for number in range(1, 41)]
            if not index:
                rows.append((1, start, "Mortgage" if conflict else "Debt collection"))
            if index == 1 and out_of_window:
                rows[0] = (101, "2026-05-31", "Debt collection")
            csv_buffer = io.StringIO(newline="")
            writer = csv.writer(csv_buffer)
            writer.writerow((*REQUIRED_HEADERS, "State", "Submitted via", "Timely response?", "Company", "ZIP code"))
            for identifier, day, product in rows:
                writer.writerow((identifier, day, product, "private issue", "private narrative", "CA", "Web",
                                 "Yes", "private company", "12345"))
            with ZipFile(path, "w", ZIP_DEFLATED) as zipped:
                zipped.writestr("complaints.csv", csv_buffer.getvalue())
            provenance = {"source_url": f"https://files.consumerfinance.gov/f/documents/{path.name}",
                          "archive_coverage_start": start, "archive_coverage_end": end,
                          "downloaded_at_utc": "2026-12-20T00:00:00+00:00", "source_type": SOURCE_TYPE,
                          "source_format": "zip", "normalized_schema": NORMALIZED_SCHEMA,
                          "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "compressed_bytes": path.stat().st_size}
            Path(f"{path}.provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
            profiles[index] = {"archive": path.name, "provenance": provenance, "records_scanned": len(rows),
                               "receipt_date_counts": {day: {"complaints": count}
                                                       for day, count in Counter(r[1] for r in rows).items()}}
            archives.append(path)
        self.reference.write_text(json.dumps({"sources": profiles}), encoding="utf-8")
        return archives

    def test_typed_projection_reconciliation_and_reproducibility(self):
        archives = self.make_sources()
        report = snapshot.export_snapshot(reversed(archives), self.reference, self.output)
        table = pq.read_table(self.output / "snapshot.parquet")
        self.assertEqual(table.schema, snapshot.ARROW_SCHEMA)
        self.assertEqual(table.column_names, [field[0] for field in snapshot.BQ_SCHEMA])
        self.assertEqual(table["date_received"][0].as_py(), date(2026, 5, 1))
        self.assertEqual(table["complaint_id"][0].as_py(), 1)
        self.assertIs(table["timely_response"][0].as_py(), True)
        self.assertEqual(len(set(table["complaint_id"].to_pylist())), 120)
        self.assertEqual((report["scanned_rows"], report["written_rows"], report["duplicate_rows"],
                          report["rejected_rows"]), (121, 120, 1, 0))
        self.assertEqual(report["estimated_bigquery_logical_bytes"], 120 * 43)
        self.assertEqual(pq.read_table(self.output / "smoke-100.parquet"), table.slice(0, 100))
        self.assertEqual(report["full_snapshot"]["sha256"],
                         hashlib.sha256((self.output / "snapshot.parquet").read_bytes()).hexdigest())
        other = snapshot.export_snapshot(archives, self.reference, self.directory / "other")
        self.assertEqual(report, other)
        with self.assertRaises(FileExistsError):
            snapshot.export_snapshot(archives, self.reference, self.output)

    def test_conflicting_duplicate_aborts_without_publishing(self):
        with self.assertRaisesRegex(ValueError, "Conflicting duplicate"):
            snapshot.export_snapshot(self.make_sources(conflict=True), self.reference, self.output)
        self.assertFalse(self.output.exists())

    def test_out_of_window_aborts_without_publishing(self):
        with self.assertRaisesRegex(ValueError, "out-of-window date"):
            snapshot.export_snapshot(self.make_sources(out_of_window=True), self.reference, self.output)
        self.assertFalse(self.output.exists())

    def test_reference_count_mismatch_aborts_without_publishing(self):
        archives = self.make_sources()
        reference = json.loads(self.reference.read_text(encoding="utf-8"))
        reference["sources"]["0"]["records_scanned"] += 1
        reference["sources"]["0"]["receipt_date_counts"]["2026-05-01"]["complaints"] += 1
        self.reference.write_text(json.dumps(reference), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Row count does not reconcile"):
            snapshot.export_snapshot(archives, self.reference, self.output)
        self.assertFalse(self.output.exists())

    def test_oversize_fallback_preserves_rows_and_order(self):
        report = snapshot.export_snapshot(self.make_sources(), self.reference, self.output)
        full_path = self.output / "snapshot.parquet"
        full = pq.read_table(full_path)
        single = self.directory / "single.parquet"
        pq.write_table(full.slice(0, 1), single, **snapshot.COMPRESSION)
        limit = (report["full_snapshot"]["compressed_bytes"] + single.stat().st_size) // 2
        parts = snapshot._upload_files(full_path, report["full_snapshot"], limit)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(part["compressed_bytes"] < limit for part in parts))
        self.assertEqual(pa.concat_tables([pq.read_table(self.output / part["file"]) for part in parts]), full)
