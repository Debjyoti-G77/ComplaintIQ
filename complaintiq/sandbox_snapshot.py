"""Build a reconciled, metadata-only Parquet snapshot for BigQuery Sandbox."""

import argparse
import hashlib
import json
import shutil
from collections import Counter
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from .archive import open_archive
from .archive_profile import verified_provenance
from .warehouse import SCHEMA, VERSION, parse_date, project_record

UPLOAD_LIMIT = 90_000_000
BATCH_ROWS = 50_000
SMOKE_ROWS = 100
MAX_ID = 2**63 - 1
COMPRESSION = {"compression": "zstd", "compression_level": 6}
WINDOWS = (
    ("2026-05-01", "2026-05-31"),
    ("2026-06-01", "2026-06-30"),
    ("2026-07-01", "2026-07-31"),
)
REQUIRED_METADATA_HEADERS = {"State", "Submitted via", "Timely response?"}
BQ_SCHEMA = tuple(
    (name, "INT64" if name == "complaint_id" else kind, mode)
    for name, kind, mode in SCHEMA
)
ARROW_TYPES = {"INT64": pa.int64(), "DATE": pa.date32(), "STRING": pa.string(), "BOOLEAN": pa.bool_()}
ARROW_SCHEMA = pa.schema([
    pa.field(name, ARROW_TYPES[kind], nullable=mode == "NULLABLE")
    for name, kind, mode in BQ_SCHEMA
])


def _sources(paths, reference: Path):
    reference_bytes = reference.read_bytes()
    profiles = json.loads(reference_bytes)["sources"]
    sources = []
    for path in paths:
        provenance = verified_provenance(path)
        matches = [entry for entry in profiles.values() if entry["archive"] == path.name]
        if len(matches) != 1:
            raise ValueError(f"Expected one reference profile for {path.name}")
        profile = matches[0]
        expected = profile["records_scanned"]
        daily = {day: count["complaints"] for day, count in profile["receipt_date_counts"].items()}
        if (profile["provenance"]["sha256"] != provenance["sha256"]
                or type(expected) is not int or expected < 1 or sum(daily.values()) != expected):
            raise ValueError(f"Reference profile does not describe a full scan of {path.name}")
        sources.append((provenance["archive_coverage_start"], provenance["archive_coverage_end"],
                        path, provenance, expected, daily))
    if sorted((start, end) for start, end, *_ in sources) != list(WINDOWS):
        raise ValueError("Expected one archive each for the complete May, June and July 2026 windows")
    return sorted(sources), hashlib.sha256(reference_bytes).hexdigest()


def _describe(path: Path, expected: int) -> dict:
    with pq.ParquetFile(path) as parquet:
        if not parquet.schema_arrow.equals(ARROW_SCHEMA) or parquet.metadata.num_rows != expected:
            raise ValueError(f"Parquet schema or row count mismatch in {path.name}")
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    return {"file": path.name, "rows": expected, "compressed_bytes": path.stat().st_size,
            "sha256": digest}


def _upload_files(snapshot: Path, full: dict, limit: int) -> list[dict]:
    if full["compressed_bytes"] < limit:
        return [full]

    parts = []
    with pq.ParquetFile(snapshot) as reader:
        for group in reader.iter_batches(batch_size=BATCH_ROWS):
            pending = [group]
            while pending:
                batch = pending.pop()
                path = snapshot.with_name(f"upload-{len(parts) + 1:04d}.parquet")
                pq.write_table(pa.Table.from_batches([batch]), path, **COMPRESSION)
                if path.stat().st_size < limit:
                    parts.append(_describe(path, batch.num_rows))
                else:
                    if batch.num_rows == 1:
                        raise ValueError("A one-row Parquet file exceeds the upload size limit")
                    mid = batch.num_rows // 2
                    pending.extend((batch.slice(mid), batch.slice(0, mid)))
    if sum(part["rows"] for part in parts) != full["rows"]:
        raise ValueError("Upload batch counts do not reconcile with the full snapshot")
    return parts


def _export(sources, directory: Path) -> dict:
    seen = {}
    date_counts = Counter()
    logical_bytes = 0
    summaries = []
    buffered, smoke = [], []
    with pq.ParquetWriter(directory / "snapshot.parquet", ARROW_SCHEMA, **COMPRESSION) as writer:
        for start, end, path, provenance, expected, daily in sources:
            scanned = duplicates = written = 0
            source_days = Counter()
            first = parse_date(start)
            days = {day.isoformat(): day for day in (
                first + timedelta(days=offset) for offset in range((parse_date(end) - first).days + 1)
            )}
            with open_archive(path) as archive:
                if not REQUIRED_METADATA_HEADERS.issubset(archive.headers):
                    raise ValueError(f"Missing required metadata headers in {path.name}")
                for number, record in enumerate(archive.records, 1):
                    scanned += 1
                    row = project_record(record)
                    identifier = int(row["complaint_id"])
                    day = row["date_received"]
                    if identifier > MAX_ID or day not in days:
                        raise ValueError(f"Invalid INT64 ID or out-of-window date in {path.name}, row {number}")
                    source_days[day] += 1
                    values = (days[day], row["product"], row["state"], row["submission_channel"], row["timely_response"])
                    previous = seen.get(identifier)
                    if previous is not None:
                        if previous != values:
                            raise ValueError(f"Conflicting duplicate complaint ID in {path.name}, row {number}")
                        duplicates += 1
                        continue
                    seen[identifier] = values
                    received, product, state, channel, timely = values
                    logical_bytes += 16 + (timely is not None) + sum(
                        2 + len(value.encode("utf-8")) for value in (product, state, channel) if value is not None
                    )
                    date_counts[day] += 1
                    written += 1
                    typed = {**row, "complaint_id": identifier, "date_received": received}
                    buffered.append(typed)
                    if len(smoke) < SMOKE_ROWS:
                        smoke.append(typed)
                    if len(buffered) == BATCH_ROWS:
                        writer.write_table(pa.Table.from_pylist(buffered, schema=ARROW_SCHEMA))
                        buffered.clear()
            if scanned != expected or scanned != written + duplicates:
                raise ValueError(f"Row count does not reconcile for {path.name}: scanned {scanned}, expected {expected}")
            if dict(source_days) != daily:
                raise ValueError(f"Daily row counts do not reconcile for {path.name}")
            missing = sorted(days.keys() - source_days.keys())
            summaries.append({"archive": path.name, "provenance": provenance, "expected_rows": expected,
                              "scanned_rows": scanned, "written_rows": written, "duplicate_rows": duplicates,
                              "rejected_rows": 0, "receipt_date_counts": dict(source_days),
                              "dates_without_records": missing})
        if buffered:
            writer.write_table(pa.Table.from_pylist(buffered, schema=ARROW_SCHEMA))
    if len(smoke) != SMOKE_ROWS:
        raise ValueError(f"At least {SMOKE_ROWS} validated complaints are required for the smoke file")
    pq.write_table(pa.Table.from_pylist(smoke, schema=ARROW_SCHEMA), directory / "smoke-100.parquet", **COMPRESSION)
    return {"sources": summaries, "unique_complaint_ids": len(seen), "receipt_date_start": min(date_counts),
            "receipt_date_end": max(date_counts), "receipt_date_counts": dict(date_counts),
            "estimated_bigquery_logical_bytes": logical_bytes,
            **{key: sum(source[key] for source in summaries)
               for key in ("scanned_rows", "written_rows", "duplicate_rows", "rejected_rows")}}


def export_snapshot(paths, reference: Path, output: Path) -> dict:
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    sources, reference_sha = _sources(paths, reference)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_name(f".{output.name}-{uuid4().hex}")
    staging.mkdir()
    try:
        report = _export(sources, staging)
        snapshot = staging / "snapshot.parquet"
        full = _describe(snapshot, report["unique_complaint_ids"])
        manifest = {
            "snapshot_version": 1, "warehouse_projection": VERSION, "pyarrow_version": pa.__version__,
            "compression": COMPRESSION, "reference_profile_sha256": reference_sha,
            "schema": [dict(name=name, type=kind, mode=mode) for name, kind, mode in BQ_SCHEMA],
            "duplicate_policy": "Keep the first equal warehouse projection by ID; abort on conflicts",
            "invalid_row_policy": "Abort without publishing any output",
            "conflicting_duplicate_rows": 0, "upload_limit_bytes_exclusive": UPLOAD_LIMIT,
            "smoke_file": _describe(staging / "smoke-100.parquet", SMOKE_ROWS), "full_snapshot": full,
            "upload_files": _upload_files(snapshot, full, UPLOAD_LIMIT), **report,
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        staging.rename(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("archives", type=Path, nargs=3)
    args = parser.parse_args()
    try:
        manifest = export_snapshot(args.archives, args.reference_manifest, args.output)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Snapshot failed: {error}\n")
    print(f"Wrote {manifest['written_rows']:,} rows to {args.output}; "
          f"removed {manifest['duplicate_rows']:,} duplicates; manifest: {args.output / 'manifest.json'}")


if __name__ == "__main__":
    main()
