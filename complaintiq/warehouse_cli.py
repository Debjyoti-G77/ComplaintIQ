"""Prepare or run ComplaintIQ warehouse ingestion. Dry run is the default."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .archive import open_archive
from .archive_profile import verified_provenance
from .cfpb import CFPBAPIClient, CFPBError
from .gcp import GCP, quality_sql, table_ddl
from .warehouse import (
    DAY, CloudConfig, WarehouseError, api_provenance, api_records, incremental_window,
    parse_date, prepare_batches,
)


def archive_provenance(path):
    verified = verified_provenance(path)
    url = verified["source_url"]
    if not re.fullmatch(r"https://files\.consumerfinance\.gov/f/documents/[A-Za-z0-9_.-]+\.zip", url):
        raise WarehouseError("Expected a verified CFPB archive URL")
    return {
        "kind": "archive", "source_url": url, "archive_sha256": verified["sha256"],
        "downloaded_at": verified["downloaded_at_utc"],
        "start_date": verified["archive_coverage_start"], "end_date": verified["archive_coverage_end"],
    }


def incremental(args, sink=None):
    through = args.through or datetime.now(UTC).date() - DAY
    if through >= datetime.now(UTC).date():
        raise ValueError("The through date must precede today in UTC")
    if through < args.start:
        raise ValueError("The through date precedes the source start")
    if sink is None:
        if args.checkpoint_through and args.checkpoint_through < args.start:
            raise ValueError("The assumed checkpoint precedes the source start")
        window = incremental_window(args.start, through, args.checkpoint_through,
                                    args.overlap_days, args.advance_days)
        return {"dry_run": True, "command": "incremental", "window": window,
                "assumed_checkpoint": args.checkpoint_through}
    sink.check_locations()
    with sink.lock() as run_id:
        checkpoint = sink.checkpoint(args.start)
        window = incremental_window(args.start, through, checkpoint.through,
                                    args.overlap_days, args.advance_days)
        if window is None:
            return {"command": "incremental", "status": "up_to_date", "through": checkpoint.through}
        start, end = window
        with TemporaryDirectory(prefix="complaintiq-warehouse-") as temporary:
            prepared = prepare_batches(api_records(CFPBAPIClient(), start, end), Path(temporary),
                                       api_provenance(start, end), args.batch_rows)
            sink.ingest(prepared, run_id)
            sink.advance(checkpoint, end, prepared.sha256, run_id)
            return {"command": "incremental", "rows": prepared.rows, "through": end,
                    "run_id": run_id, "batch_sha256": prepared.sha256}


def backfill(args, sink=None):
    # Pass a strict reader through EOF before touching cloud storage.
    provenance = archive_provenance(args.archive)
    with TemporaryDirectory(prefix="complaintiq-warehouse-") as temporary:
        with open_archive(args.archive) as source:
            prepared = prepare_batches(source.records, Path(temporary), provenance, args.batch_rows)
        if not prepared.rows:
            raise WarehouseError("Archive contains no data rows")
        result = {"command": "backfill", "dry_run": sink is None, "rows": prepared.rows,
                  "parts": len(prepared.batches), "batch_sha256": prepared.sha256}
        if sink is not None:
            sink.check_locations()
            with sink.lock() as run_id:
                sink.ingest(prepared, run_id)
                result["run_id"] = run_id
        return result


def quality(args, sink=None):
    if sink is None:
        return {"dry_run": True, "target_ddl": table_ddl("PROJECT.DATASET.complaints"),
                "quality_query": quality_sql("PROJECT.DATASET.complaints", partitioned=True),
                "parameter_names": ["products", "states", "channels"]}
    sink.check_locations()
    return sink.quality()


def _integer(lower, upper):
    def parse(value):
        number = int(value)
        if not lower <= number <= upper:
            raise argparse.ArgumentTypeError(f"expected an integer from {lower} to {upper}")
        return number
    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    archive = commands.add_parser("backfill", help="Load metadata from a verified official archive")
    archive.add_argument("archive", type=Path)
    archive.set_defaults(handler=backfill)
    api = commands.add_parser("incremental", help="Load a bounded overlapping CFPB date window")
    api.add_argument("--start", required=True, type=parse_date, help="Fixed first day of this source")
    api.add_argument("--through", type=parse_date, help="Last day to consider (default yesterday UTC)")
    api.add_argument("--checkpoint-through", type=parse_date, help="Assumed watermark for offline planning")
    api.add_argument("--overlap-days", type=_integer(0, 31), default=3)
    api.add_argument("--advance-days", type=_integer(1, 31), default=7)
    api.set_defaults(handler=incremental)
    check = commands.add_parser("quality", help="Validate the warehouse schema and analytical table")
    check.set_defaults(handler=quality)
    for command in (archive, api, check):
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--execute", action="store_true", help="Use ADC and the configured cloud resources")
        mode.add_argument("--dry-run", action="store_true", help="Plan or validate locally without ADC")
    for command in (archive, api):
        command.add_argument("--batch-rows", type=_integer(1, 100_000), default=25_000)

    args = parser.parse_args(argv)
    if args.execute and getattr(args, "checkpoint_through", None) is not None:
        parser.error("--checkpoint-through is only for offline planning")
    try:
        sink = GCP.connect(CloudConfig.from_env()) if args.execute else None
        result = args.handler(args, sink)
    except (CFPBError, WarehouseError, ValueError, OSError) as error:
        parser.exit(1, f"Warehouse command failed: {error}\n")
    print(json.dumps(result, default=str, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
