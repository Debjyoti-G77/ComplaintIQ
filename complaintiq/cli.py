"""Command-line entry point and local NDJSON export."""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Sequence

from .cfpb import CFPBAPIClient, CFPBError
from .normalize import Complaint


def _iso_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected a date in YYYY-MM-DD format")


def _write_ndjson(path: Path, records: list[Complaint]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, suffix=".tmp", delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            for record in records:
                temporary.write(json.dumps(record, ensure_ascii=False) + "\n")
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m complaintiq", description="Save a bounded sample of CFPB complaints as NDJSON."
    )
    parser.add_argument("--start-date", required=True, type=_iso_date, help="First date received.")
    parser.add_argument("--end-date", required=True, type=_iso_date, help="Last date received.")
    parser.add_argument("--page-size", type=int, default=25, help="Records per API page (1 to 100).")
    parser.add_argument("--max-records", type=int, default=100, help="Maximum records saved (1 to 1,000).")
    parser.add_argument("--timeout", type=float, default=30, help="Socket timeout per request in seconds.")
    parser.add_argument("--max-retries", type=int, default=3, help="Retries per request (0 to 5).")
    parser.add_argument("--output", type=Path, default=Path("data/raw/complaints.ndjson"))
    args = parser.parse_args(argv)
    if args.output.suffix.lower() not in {".ndjson", ".jsonl"}:
        parser.error("--output must end in .ndjson or .jsonl")

    try:
        client = CFPBAPIClient(timeout=args.timeout, max_retries=args.max_retries)
        result = client.fetch(
            args.start_date, args.end_date, page_size=args.page_size, max_records=args.max_records
        )
        _write_ndjson(args.output, result.records)
    except (CFPBError, OSError, ValueError) as error:
        print(f"Extraction failed: {error}", file=sys.stderr)
        return 1

    with_narrative = sum(record["complaint_what_happened"] is not None for record in result.records)
    print(json.dumps({
        "pages_fetched": result.pages_fetched,
        "total_matches": result.total_matches,
        "records_received": result.records_received,
        "records_saved": len(result.records),
        "with_narrative": with_narrative,
        "without_narrative": len(result.records) - with_narrative,
    }))
    return 0
