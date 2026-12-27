import argparse
import base64
from datetime import date
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from complaintiq.cfpb import CFPBAPIClient, CFPBError, CFPBLimitError, SearchResult
from complaintiq.gcp import Checkpoint, GCP, merge_sql, table_ddl
from complaintiq.warehouse import (
    InDoubtError, CloudConfig, WarehouseError, api_provenance, api_records,
    incremental_window, prepare_batches,
)
from complaintiq.warehouse_cli import incremental, main

START = date(2024, 5, 11)
END = date(2024, 5, 12)
CFG = CloudConfig("test-project", "test-raw", "test-state", maximum_bytes_billed=123_456_789)
RUN_ID = "ciq_" + "a" * 32


def record(identifier="101", day=START):
    return {
        "complaint_id": identifier, "date_received": day.isoformat(), "product": "Credit card",
        "state": "NY", "submitted_via": "Web", "timely": "Yes", "zip_code": "12345",
        "complaint_what_happened": "private narrative", "issue": "private issue",
        "company_public_response": "private reply", "company": "private name",
    }


class PreconditionFailed(Exception):
    pass


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


class Forbidden(Exception):
    pass


def cloud():
    errors = SimpleNamespace(PreconditionFailed=PreconditionFailed, NotFound=NotFound,
                             BadRequest=BadRequest, Forbidden=Forbidden)
    sdk = SimpleNamespace(
        SchemaField=lambda n, t, mode: SimpleNamespace(name=n, field_type=t, mode=mode),
        Table=lambda name, schema: SimpleNamespace(name=name, schema=schema),
        QueryJobConfig=SimpleNamespace, LoadJobConfig=SimpleNamespace,
        ArrayQueryParameter=lambda *args: args, ScalarQueryParameter=lambda *args: args,
    )
    return GCP(CFG, Mock(), Mock(), sdk, errors, lambda _: 12345)


class WarehouseTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def test_export_uses_only_controlled_types_and_fields(self):
        sample = record()
        sample.update(product="unrecognized private text", state="1 Main Street",
                      submitted_via="unknown private text", timely="unknown private text")
        prepared = prepare_batches([sample], self.directory, api_provenance(START, END), 1)
        self.assertEqual(json.loads(prepared.batches[0].path.read_bytes()), {
            "complaint_id": "101", "date_received": "2024-05-11", "product": "OTHER",
            "state": None, "submission_channel": "OTHER", "timely_response": None,
        })
        for malformed in (record("name@example.test"), record(day=date(2023, 1, 1)),
                          {**record(), "product": None}):
            with self.assertRaises((WarehouseError, ValueError)):
                prepare_batches([malformed], self.directory, api_provenance(START, END), 1)
        with self.assertRaisesRegex(WarehouseError, "duplicate"):
            prepare_batches([record(), record()], self.directory, api_provenance(START, END), 1)

    def test_immutable_upload_checks_duplicate_object_and_integrity(self):
        prepared = prepare_batches([record()], self.directory, api_provenance(START, END), 1)
        sink = cloud()
        blob = sink.raw.blob.return_value
        blob.upload_from_file.side_effect = PreconditionFailed
        blob.size = prepared.batches[0].path.stat().st_size
        blob.crc32c = base64.b64encode((12345).to_bytes(4, "big")).decode()
        blob.content_type = "application/x-ndjson"
        uri, = sink.upload(prepared)
        self.assertIn(prepared.sha256, uri)
        self.assertEqual(blob.upload_from_file.call_args.kwargs["if_generation_match"], 0)
        blob.crc32c = "wrong"
        with self.assertRaisesRegex(WarehouseError, "checksum"):
            sink.upload(prepared)
        blob.upload_from_file.side_effect = OSError("upload failed")
        with self.assertRaisesRegex(OSError, "upload failed"):
            sink.upload(prepared)

    def test_api_complete_guard_and_division_of_oversized_ranges(self):
        client = CFPBAPIClient()
        with patch.object(client, "_request", return_value={
            "hits": {"hits": [], "total": {"value": 10001, "relation": "eq"}},
        }) as fetch:
            with self.assertRaises(CFPBLimitError):
                client.fetch(START, END, max_records=10_000, require_complete=True)
            fetch.assert_called_once()
        with patch.object(client, "_request", return_value={
            "hits": {"hits": [], "total": {"value": 0, "relation": "eq"}},
            "_meta": {"has_data_issue": True},
        }):
            with self.assertRaisesRegex(CFPBError, "stale or incomplete"):
                client.fetch(START, END, require_complete=True)
        fake = Mock()
        fake.fetch.side_effect = [
            CFPBLimitError(), SearchResult([record()], 1, 1, 1),
            SearchResult([record("102", END)], 1, 1, 1),
        ]
        self.assertEqual(len(list(api_records(fake, START, END))), 2)
        self.assertEqual([call.args for call in fake.fetch.call_args_list],
                         [(START, END), (START, START), (END, END)])
        fake.fetch.side_effect = [SearchResult([record()], 1, 4, 1)]
        with self.assertRaisesRegex(WarehouseError, "partial"):
            list(api_records(fake, START, START))
        fake.fetch.side_effect = CFPBLimitError
        with patch("complaintiq.warehouse.csv_records", return_value=iter([record()])) as export:
            self.assertEqual(list(api_records(fake, START, START)), [record()])
            export.assert_called_once_with(fake, START, START)

    def test_interrupted_csv_never_starts_ingestion_or_advances_checkpoint(self):
        sink = Mock()
        sink.lock.return_value = MagicMock()
        sink.checkpoint.return_value = Checkpoint(START, None)
        args = argparse.Namespace(start=START, through=START, overlap_days=3, advance_days=7, batch_rows=1)

        def interrupted(*_):
            yield record()
            raise CFPBError("CFPB CSV retrieval was interrupted")

        with (
            patch.object(CFPBAPIClient, "fetch", side_effect=CFPBLimitError),
            patch("complaintiq.warehouse.csv_records", side_effect=interrupted),
        ):
            with self.assertRaisesRegex(CFPBError, "interrupted"):
                incremental(args, sink)
        sink.ingest.assert_not_called()
        sink.advance.assert_not_called()

    def test_partial_load_or_stage_count_never_merges(self):
        sink = cloud()
        prepared = prepare_batches([record()], self.directory, api_provenance(START, END), 1)
        with (
            patch.object(sink, "check_target"),
            patch.object(sink, "upload", return_value=["gs://test/raw"]),
            patch.object(sink, "_query") as query,
        ):
            job = sink.bq.load_table_from_uri.return_value
            job.result.return_value = job  # LoadJob.result is not an iterable.
            job.output_rows, job.errors, job.error_result = 0, None, None
            with self.assertRaisesRegex(WarehouseError, "partial"):
                sink.ingest(prepared, RUN_ID)
            query.assert_not_called()
            job.output_rows = 1
            sink.bq.get_table.return_value.schema = sink._schema()
            query.return_value = [{"rows": 0, "unique_ids": 0, "invalid": 0}]
            with self.assertRaisesRegex(WarehouseError, "row count"):
                sink.ingest(prepared, RUN_ID)
            self.assertFalse(any("MERGE" in call.args[0] for call in query.call_args_list))
            config = sink.bq.load_table_from_uri.call_args.kwargs["job_config"]
            self.assertEqual((config.max_bad_records, config.write_disposition), (0, "WRITE_EMPTY"))

    def test_query_limit_and_idempotent_merge_match_on_id(self):
        sink = cloud()
        with patch.object(sink, "_job", side_effect=lambda submit, name: (submit(), [])):
            sink._query(merge_sql(CFG.table_id, "test-project.complaintiq.stage"), "test_job")
        call = sink.bq.query.call_args
        sql = call.args[0]
        self.assertIn("ON T.complaint_id = S.complaint_id", sql)
        self.assertIn("T.batch_sha256 != @batch_sha256", sql)
        self.assertIn("maximum_bytes_billed", vars(call.kwargs["job_config"]))
        self.assertEqual(call.kwargs["job_config"].maximum_bytes_billed, CFG.maximum_bytes_billed)
        self.assertIn("PARTITION BY date_received", table_ddl(CFG.table_id))

    def test_checkpoint_generation_and_corruption(self):
        sink = cloud()
        blob = sink.state.blob.return_value
        blob.generation = 9
        sink.advance(Checkpoint(START, START, 9), END, "b" * 64, RUN_ID)
        self.assertEqual(blob.upload_from_string.call_args.kwargs["if_generation_match"], 9)
        blob.download_as_bytes.return_value = blob.upload_from_string.call_args.args[0]
        self.assertEqual(sink.checkpoint(START), Checkpoint(START, END, 9))
        self.assertEqual(blob.download_as_bytes.call_args.kwargs["if_generation_match"], 9)
        blob.download_as_bytes.return_value = blob.download_as_bytes.return_value.replace(b"test-project", b"wrong")
        with self.assertRaisesRegex(WarehouseError, "invalid"):
            sink.checkpoint(START)

    def test_failure_does_not_advance_and_uncertain_job_keeps_writer_lock(self):
        sink = Mock()
        sink.lock.return_value = MagicMock()
        sink.lock.return_value.__enter__.return_value = RUN_ID
        sink.checkpoint.return_value = Checkpoint(START, None)
        args = argparse.Namespace(start=START, through=END, overlap_days=3, advance_days=7, batch_rows=3)
        with patch("complaintiq.warehouse_cli.api_records", return_value=iter([record()])):
            sink.ingest.side_effect = WarehouseError("failed stage")
            with self.assertRaisesRegex(WarehouseError, "failed stage"):
                incremental(args, sink)
        sink.advance.assert_not_called()
        sink.reset_mock()
        with patch("complaintiq.warehouse_cli.api_records", return_value=iter([record()])):
            sink.ingest.side_effect = None
            incremental(args, sink)
        self.assertEqual([call[0] for call in sink.mock_calls if call[0] in {"ingest", "advance"}],
                         ["ingest", "advance"])
        for error, releases in ((InDoubtError("unknown job"), False), (WarehouseError("failed"), True)):
            adapter = cloud()
            blob = adapter.state.blob.return_value
            blob.generation = 2
            with self.assertRaises(type(error)), adapter.lock():
                raise error
            if releases:
                blob.delete.assert_called_once_with(if_generation_match=2)
            else:
                blob.delete.assert_not_called()

    def test_dry_run_plans_offline_and_overlap_replays_prior_dates(self):
        self.assertEqual(incremental_window(START, date(2024, 5, 20), END, 2, 2),
                         (START, date(2024, 5, 14)))
        with (
            patch("complaintiq.warehouse_cli.GCP.connect") as connect,
            patch("sys.stdout", new_callable=StringIO) as output,
        ):
            main(["incremental", "--start", "2024-05-11", "--through", "2024-05-20",
                  "--checkpoint-through", "2024-05-12", "--dry-run"])
            self.assertEqual(json.loads(output.getvalue())["window"], ["2024-05-11", "2024-05-19"])
            connect.assert_not_called()
