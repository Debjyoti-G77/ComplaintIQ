"""Compute bounded, aggregate-only profiles of historical complaint archives."""

import argparse
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from .archive import (
    CSV_TO_NORMALIZED, MAX_COMPRESSED_BYTES, NORMALIZED_SCHEMA, SOURCE_TYPE, ArchiveError,
    open_archive,
)
from .normalize import TEXT_FIELDS

MAX_PROFILE_RECORDS = 50_000
FIELDS = ("complaint_id", "date_received", "date_sent_to_company", *TEXT_FIELDS)


def verified_provenance(path: Path) -> dict:
    """Load the download sidecar and verify that it describes this local file."""
    manifest = Path(f"{path}.provenance.json")
    try:
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        source = metadata["source_url"]
        start = date.fromisoformat(metadata["archive_coverage_start"])
        end = date.fromisoformat(metadata["archive_coverage_end"])
        timestamp = datetime.fromisoformat(metadata["downloaded_at_utc"])
        size = metadata["compressed_bytes"]
        checksum = metadata["sha256"]
        if (
            not source.startswith("https://files.consumerfinance.gov/")
            or start > end
            or timestamp.tzinfo is None
            or type(size) is not int
            or not 0 < size <= MAX_COMPRESSED_BYTES
            or metadata["source_type"] != SOURCE_TYPE
            or metadata["source_format"] != "zip"
            or metadata["normalized_schema"] != NORMALIZED_SCHEMA
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ArchiveError("Invalid archive provenance metadata") from None
    with path.open("rb") as source_file:
        source_file.seek(0, 2)
        if source_file.tell() != size:
            raise ArchiveError("ZIP size does not match recorded provenance")
        source_file.seek(0)
        if hashlib.file_digest(source_file, "sha256").hexdigest() != checksum:
            raise ArchiveError("ZIP checksum does not match recorded provenance")
    fields = (
        "source_url", "archive_coverage_start", "archive_coverage_end", "downloaded_at_utc",
        "compressed_bytes", "sha256", "source_type", "source_format", "normalized_schema",
    )
    return {key: metadata[key] for key in fields}


def profile_archive(path: Path, limit: int = 20_000, stride: int = 1) -> dict:
    """Profile at most limit regularly spaced rows without returning row contents."""
    if type(limit) is not int or not 1 <= limit <= MAX_PROFILE_RECORDS:
        raise ValueError(f"Profile limit must be between 1 and {MAX_PROFILE_RECORDS}")
    if type(stride) is not int or not 1 <= stride <= 25:
        raise ValueError("Profile stride must be between 1 and 25")
    provenance = verified_provenance(path)
    ids: set[str] = set()
    repeated_ids: set[str] = set()
    duplicate_rows = 0
    missing = Counter(dict.fromkeys(FIELDS, 0))
    records_by_date = Counter()
    product_counts = Counter()
    issue_counts = Counter()
    product_counts_with_narrative = Counter()
    product_counts_with_narrative_by_date = defaultdict(Counter)
    lengths = []
    count = rows_scanned = 0
    with open_archive(path) as archive:
        for rows_scanned, record in enumerate(archive.records, start=1):
            if (rows_scanned - 1) % stride:
                continue
            count += 1
            for field, value in record.items():
                if value is None:
                    missing[field] += 1
            identifier = record["complaint_id"]
            if identifier in ids:
                duplicate_rows += 1
                repeated_ids.add(identifier)
            ids.add(identifier)
            day = record["date_received"]
            records_by_date[day] += 1
            product, issue = record["product"], record["issue"]
            if product is not None:
                product_counts[product] += 1
            if issue is not None:
                issue_counts[issue] += 1
            narrative = record["complaint_what_happened"]
            if narrative is not None:
                lengths.append(len(narrative))
                if product is not None:
                    product_counts_with_narrative[product] += 1
                    product_counts_with_narrative_by_date[day][product] += 1
            if count == limit:
                break

        source_fields = {CSV_TO_NORMALIZED[h] for h in archive.headers if h in CSV_TO_NORMALIZED}
        member = {
            "name": archive.member_name,
            "uncompressed_bytes": archive.uncompressed_bytes,
            "columns": len(archive.headers),
            "encoding": "UTF-8 (optional BOM)",
            "absent_normalized_fields": sorted(set(FIELDS) - source_fields),
            "unmapped_source_columns": sum(h not in CSV_TO_NORMALIZED for h in archive.headers),
        }

    lengths.sort()
    length_stats = {
        "min": lengths[0],
        "mean": round(statistics.mean(lengths), 2),
        "median": statistics.median(lengths),
        "p95": lengths[math.ceil(.95 * len(lengths)) - 1],
        "max": lengths[-1],
    } if lengths else None
    return {
        "provenance": provenance,
        "member": member,
        "sample_method": "systematic sample from the first archive row",
        "sample_stride": stride,
        "sample_limit": limit,
        "rows_scanned": rows_scanned,
        "records_inspected": count,
        "with_narrative": len(lengths),
        "without_narrative": count - len(lengths),
        "unique_products": len(product_counts),
        "unique_issues": len(issue_counts),
        "product_counts": dict(product_counts.most_common()),
        "product_counts_with_narrative": dict(product_counts_with_narrative.most_common()),
        "product_counts_with_narrative_by_date": dict(sorted(
            product_counts_with_narrative_by_date.items()
        )),
        "missing_values": dict(missing),
        "duplicate_id_rows": duplicate_rows,
        "distinct_repeated_ids": len(repeated_ids),
        "date_received_min": min(records_by_date, default=None),
        "date_received_max": max(records_by_date, default=None),
        "observed_days": len(records_by_date),
        "records_outside_archive_coverage": sum(
            n for day, n in records_by_date.items()
            if not provenance["archive_coverage_start"] <= day <= provenance["archive_coverage_end"]
        ),
        "narrative_length_characters": length_stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Profile a local CFPB archive and emit aggregate JSON."
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument("--limit", type=int, default=20_000)
    parser.add_argument("--stride", type=int, default=1, help="Sample every nth row, starting at row 1.")
    args = parser.parse_args()
    try:
        profile = profile_archive(args.archive, args.limit, args.stride)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Archive profile failed: {error}\n")
    print(json.dumps(profile, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
