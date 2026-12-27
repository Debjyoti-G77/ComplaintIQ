"""Produce and serve only the verified aggregate fact for the public demo."""

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path

from .serving_analytics import Analytics, Channel, END, Product, SNAPSHOT_SHA256, START, State, analytics_connection, checksum

NAME = "aggregate.parquet"
SCHEMA = {"date_received": "DATE", "product": "VARCHAR", "state": "VARCHAR", "submission_channel": "VARCHAR",
          "complaint_count": "BIGINT", "timely_response_count": "BIGINT", "untimely_response_count": "BIGINT",
          "unknown_response_count": "BIGINT"}
MAX_BYTES = 4_000_000


def load_fact(connection, path):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Oversized public aggregate")
    fact = connection.read_parquet(str(path))
    if list(zip(fact.columns, map(str, fact.types))) != list(SCHEMA.items()):
        raise ValueError("Public aggregate schema mismatch")
    fact.create_view("fact_complaints_daily")
    window = connection.execute("""SELECT COUNT(*) FROM fact_complaints_daily WHERE date_received IS NULL
        OR date_received < ? OR date_received >= ? OR complaint_count IS NULL OR complaint_count <= 0
        OR timely_response_count IS NULL OR timely_response_count < 0 OR untimely_response_count IS NULL
        OR untimely_response_count < 0 OR unknown_response_count IS NULL OR unknown_response_count < 0
        OR timely_response_count + untimely_response_count + unknown_response_count != complaint_count
        OR product IS NULL OR product NOT IN (SELECT UNNEST(?))
        OR state = 'MISSING' OR (state IS NOT NULL AND state NOT IN (SELECT UNNEST(?)))
        OR submission_channel = 'MISSING' OR (submission_channel IS NOT NULL AND submission_channel NOT IN (SELECT UNNEST(?)))""",
        [START, END, list(Product), list(State), list(Channel)]).fetchone()[0]
    duplicates = connection.execute("""SELECT 1 FROM fact_complaints_daily
        GROUP BY date_received,product,state,submission_channel HAVING COUNT(*) > 1 LIMIT 1""").fetchone()
    if window or duplicates:
        raise ValueError("Public aggregate contains invalid or duplicate cells")
    return connection.execute("SELECT COUNT(*), MIN(complaint_count) FROM fact_complaints_daily").fetchone()


def open_public(manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    path = manifest_path.parent / NAME
    if manifest.get("profile") != "public-aggregate-v1" or manifest.get("snapshot_sha256") != SNAPSHOT_SHA256:
        raise ValueError("Wrong public aggregate provenance")
    if path.stat().st_size > MAX_BYTES or manifest.get("sha256") != checksum(path):
        raise ValueError("Public aggregate checksum mismatch")
    connection = analytics_connection()
    try:
        rows, _ = load_fact(connection, path)
        if rows != manifest.get("rows"):
            raise ValueError("Public aggregate row count mismatch")
        service = Analytics(connection)
        service.verify_baseline()
        return service
    except Exception:
        connection.close()
        raise


def export(snapshot, output):
    if output.exists():
        raise FileExistsError("Choose a new aggregate output directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    native = Analytics.open(snapshot)
    staging = Path(tempfile.mkdtemp(prefix=".public-", dir=output.parent))
    try:
        target = staging / NAME
        native.connection.sql("SELECT * FROM fact_complaints_daily ORDER BY date_received,product,state,submission_channel").write_parquet(
            str(target), compression="zstd")
        relation = native.connection.read_parquet(str(target))
        relation.create_view("public_check")
        differing = native.connection.sql("""(SELECT * FROM fact_complaints_daily EXCEPT ALL SELECT * FROM public_check)
            UNION ALL (SELECT * FROM public_check EXCEPT ALL SELECT * FROM fact_complaints_daily)""").fetchall()
        if differing:
            raise ValueError("Public aggregate cells differ from verified snapshot")
        rows, min_count, small = native.connection.execute("SELECT COUNT(*), MIN(complaint_count), COUNT(*) FILTER(WHERE complaint_count < 5) FROM public_check").fetchone()
        report = {"profile": "public-aggregate-v1", "snapshot_sha256": SNAPSHOT_SHA256, "rows": rows,
                  "sha256": checksum(target), "compressed_bytes": target.stat().st_size,
                  "all_cells_reconciled": True, "small_cell_review": {"minimum": min_count, "cells_under_five": small}}
        manifest = staging / "manifest.json"
        manifest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        open_public(manifest).close()
        os.rename(staging, output)
        return report
    finally:
        native.close()
        if staging.exists():
            shutil.rmtree(staging)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.snapshot, args.output), indent=2))


if __name__ == "__main__":
    main()
