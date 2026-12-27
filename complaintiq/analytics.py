"""Validate the BigQuery analytics scripts against an existing local snapshot."""

import argparse
import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path

import duckdb

SQL_DIR = Path(__file__).resolve().parents[1] / "sql" / "analytics"
PROJECT_DATASET = "__PROJECT_ID__.__DATASET_ID__"
RESPONSE_COUNTS = ("timely_response_count", "untimely_response_count", "unknown_response_count")
ADDITIVE_COUNTS = ("complaint_count", *RESPONSE_COUNTS)


def _local_sql(path: Path) -> str:
    sql = path.read_text(encoding="utf-8")
    # Translate only the dialect differences used by these checked-in queries.
    sql = re.sub(rf"`{re.escape(PROJECT_DATASET)}\.(\w+)`", r"\1", sql)
    sql = re.sub(r"DATE_TRUNC\((@?\w+), MONTH\)", r"CAST(DATE_TRUNC('month', \1) AS DATE)", sql)
    return sql.replace("@start_date", "$start_date").replace("@end_date", "$end_date")


def query_metrics(connection, start: date, end: date) -> dict:
    if start >= end:
        raise ValueError("start_date must be before end_date")
    connection.execute(_local_sql(SQL_DIR / "00_fact_complaints_daily.sql"))
    results = {}
    for path in sorted(SQL_DIR.glob("[0-9][0-9]_*.sql"))[1:]:
        result = connection.execute(_local_sql(path), {"start_date": start, "end_date": end})
        columns = [column[0] for column in result.description]
        results[path.stem.split("_", 1)[1]] = [dict(zip(columns, row)) for row in result.fetchall()]
    return results


def reconcile(results: dict, manifest: dict) -> dict:
    kpis, = results["executive_kpis"]
    quality, = results["data_quality"]
    total = manifest["full_snapshot"]["rows"]
    checks = {
        "source_manifest_and_fact_totals_match": (
            kpis["complaint_count"] == quality["source_row_count"] == total
        ),
        "required_fields_and_ids_are_valid": (
            total == quality["distinct_complaint_id_count"]
            and all(quality[field] == 0 for field in (
                "duplicate_complaint_id_count", "missing_complaint_id_count", "invalid_complaint_id_count",
                "missing_product_count", "snapshot_missing_receipt_date_count",
            ))
        ),
        "daily_counts_and_coverage_match_manifest": (
            {row["date_received"].isoformat(): row["complaint_count"] for row in results["daily_trend"]}
            == manifest["receipt_date_counts"]
            and quality["first_receipt_date"] == date.fromisoformat(manifest["receipt_date_start"])
            and quality["last_receipt_date"] == date.fromisoformat(manifest["receipt_date_end"])
            and quality["observed_receipt_day_count"] == len(manifest["receipt_date_counts"])
        ),
        "response_categories_match_source_and_sum_to_total": (
            all(kpis[field] == quality[field] for field in RESPONSE_COUNTS)
            and sum(kpis[field] for field in RESPONSE_COUNTS) == total
        ),
        "additive_counts_reconcile_across_rollups": all(
            sum(row[field] for row in results[rollup]) == kpis[field]
            for rollup in ("daily_trend", "monthly_trend", "timely_response") for field in ADDITIVE_COUNTS
        ),
        "distributions_reconcile_including_missing_categories": all(
            sum(row["complaint_count"] for row in results[f"{dimension}_distribution"]) == total
            and (dimension == "product" or sum(row["complaint_count"]
                 for row in results[f"{dimension}_distribution"] if row[dimension] is None)
                 == quality[f"missing_{dimension}_count"])
            for dimension in ("product", "state", "submission_channel")
        ),
    }
    failures = [name for name, passed in checks.items() if not passed]
    if failures:
        raise ValueError(f"Reconciliation failed: {', '.join(failures)}")
    return checks


def validate_snapshot(manifest_path: Path) -> dict:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    full = manifest["full_snapshot"]
    parquet = manifest_path.parent / full["file"]
    with parquet.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != full["sha256"]:
            raise ValueError("Parquet SHA-256 does not match the snapshot manifest")
    start = date.fromisoformat(manifest["receipt_date_start"])
    end = date.fromisoformat(manifest["receipt_date_end"]) + timedelta(days=1)
    with duckdb.connect(config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"}) as local:
        snapshot = local.read_parquet(str(parquet))
        expected = [(field["name"], {"INT64": "BIGINT", "DATE": "DATE", "STRING": "VARCHAR", "BOOLEAN": "BOOLEAN"}[
            field["type"]]) for field in manifest["schema"]]
        if list(zip(snapshot.columns, map(str, snapshot.types))) != expected:
            raise ValueError("Parquet schema does not match the snapshot manifest")
        snapshot.create_view("complaints_snapshot")
        results = query_metrics(local, start, end)
        checks = reconcile(results, manifest)
        fact_rows, = local.execute("SELECT COUNT(*) FROM fact_complaints_daily").fetchone()
    return {"duckdb_version": duckdb.__version__, "snapshot_sha256": full["sha256"],
            "start_date": start, "end_date_exclusive": end, "fact_row_count": fact_rows,
            "checks": checks, "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = validate_snapshot(args.manifest)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, default=date.isoformat, indent=2)
        output.write("\n")
    print(f"{len(report['checks'])} reconciliation checks passed; report: {args.output}")


if __name__ == "__main__":
    main()
