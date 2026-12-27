"""Typed, bounded analytics for the verified local Sandbox snapshot."""

import hashlib
import json
from datetime import date
from enum import StrEnum
from pathlib import Path
from threading import Lock

import duckdb
from pydantic import BaseModel, ConfigDict, model_validator

from .analytics import SQL_DIR, _local_sql
from .warehouse import CHANNELS, PRODUCTS, STATES

START, END = date(2026, 5, 1), date(2026, 8, 1)
SNAPSHOT_SHA256 = "4808d0e15d5ccc81731910cfe8b3b4b8347cac7babe5a28a90d58068d588fc12"
Product = StrEnum("Product", {code: code for code in sorted(set(PRODUCTS.values()) | {"OTHER"})})
State = StrEnum("State", {code: code for code in sorted(STATES | {"MISSING"})})
Channel = StrEnum("Channel", {code: code for code in sorted(set(CHANNELS.values()) | {"OTHER", "MISSING"})})


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: date = START
    end_date: date = END
    product: Product | None = None
    state: State | None = None
    submission_channel: Channel | None = None

    @model_validator(mode="after")
    def check_window(self):
        if not START <= self.start_date < self.end_date <= END:
            raise ValueError("Date bounds must be inside snapshot coverage")
        return self


class Grain(StrEnum):
    daily = "daily"
    monthly = "monthly"


class Dimension(StrEnum):
    product = "product"
    state = "state"
    submission_channel = "submission_channel"


class Counts(BaseModel):
    complaint_count: int
    timely_response_count: int
    untimely_response_count: int
    unknown_response_count: int


class KPIs(Counts):
    known_response_count: int
    timely_response_rate: float | None


class Trend(Counts):
    period_start: date


class Distribution(BaseModel):
    category: str | None
    complaint_count: int
    complaint_share: float


class ResponsePerformance(KPIs):
    category: str | None


class Quality(BaseModel):
    source_row_count: int
    distinct_complaint_id_count: int
    duplicate_complaint_id_count: int
    missing_complaint_id_count: int
    invalid_complaint_id_count: int
    missing_product_count: int
    missing_state_count: int
    missing_submission_channel_count: int
    timely_response_count: int
    untimely_response_count: int
    unknown_response_count: int
    first_receipt_date: date | None
    last_receipt_date: date | None
    observed_receipt_day_count: int
    snapshot_missing_receipt_date_count: int


QUALITY_SQL = """SELECT
    COALESCE(SUM(complaint_count), 0) AS source_row_count,
    COALESCE(SUM(complaint_count), 0) AS distinct_complaint_id_count,
    0 AS duplicate_complaint_id_count, 0 AS missing_complaint_id_count,
    0 AS invalid_complaint_id_count, 0 AS missing_product_count,
    COALESCE(SUM(complaint_count) FILTER (WHERE state IS NULL), 0) AS missing_state_count,
    COALESCE(SUM(complaint_count) FILTER (WHERE submission_channel IS NULL), 0) AS missing_submission_channel_count,
    COALESCE(SUM(timely_response_count), 0) AS timely_response_count,
    COALESCE(SUM(untimely_response_count), 0) AS untimely_response_count,
    COALESCE(SUM(unknown_response_count), 0) AS unknown_response_count,
    MIN(date_received) AS first_receipt_date, MAX(date_received) AS last_receipt_date,
    COUNT(DISTINCT date_received) AS observed_receipt_day_count,
    0 AS snapshot_missing_receipt_date_count
FROM fact_complaints_daily
WHERE date_received >= $start_date AND date_received < $end_date"""

FILES = {"kpis": "01_executive_kpis", Grain.daily: "02_daily_trend", Grain.monthly: "03_monthly_trend",
         Dimension.product: "05_product_distribution", Dimension.state: "06_state_distribution",
         Dimension.submission_channel: "07_submission_channel_distribution"}


class Analytics:
    def __init__(self, connection):
        self.connection = connection
        self.lock = Lock()
        self.queries = {key: _local_sql(SQL_DIR / f"{name}.sql") for key, name in FILES.items()}

    @classmethod
    def open(cls, manifest_path: Path):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        snapshot = manifest_path.parent / "snapshot.parquet"
        if (manifest["full_snapshot"]["sha256"] != SNAPSHOT_SHA256 or checksum(snapshot) != SNAPSHOT_SHA256
                or manifest["unique_complaint_ids"] != 1_912_770 or manifest["rejected_rows"] != 0):
            raise ValueError("Unverified analytics snapshot")
        connection = analytics_connection()
        try:
            connection.read_parquet(str(snapshot)).create_view("complaints_snapshot")
            connection.execute(_local_sql(SQL_DIR / "00_fact_complaints_daily.sql"))
            connection.execute("CREATE TABLE serving_fact AS SELECT * FROM fact_complaints_daily")
            connection.execute("DROP VIEW fact_complaints_daily")
            connection.execute("DROP VIEW complaints_snapshot")
            connection.execute("CREATE VIEW fact_complaints_daily AS SELECT * FROM serving_fact")
            service = cls(connection)
            service.verify_baseline()
            return service
        except Exception:
            connection.close()
            raise

    def verify_baseline(self):
        totals = self.kpis(Scope())
        quality = self.quality(Scope())
        if (totals.complaint_count, totals.untimely_response_count, totals.timely_response_count,
            totals.unknown_response_count, quality.missing_state_count, quality.first_receipt_date,
            quality.last_receipt_date, quality.observed_receipt_day_count) != (
                1_912_770, 8_446, 1_904_324, 0, 2_339, START, date(2026, 7, 31), 92):
            raise ValueError("Analytics reconciliation failed")

    def close(self):
        self.connection.close()

    def _run(self, sql: str, scope: Scope) -> list[dict]:
        params = {"start_date": scope.start_date, "end_date": scope.end_date}
        clauses = []
        for column in ("product", "state", "submission_channel"):
            value = getattr(scope, column)
            if value == "MISSING":
                clauses.append(f"{column} IS NULL")
            elif value is not None:
                clauses.append(f"{column} = ${column}")
                params[column] = value.value
        if clauses:
            sql = sql.replace("date_received < $end_date", "date_received < $end_date AND " + " AND ".join(clauses))
        with self.lock:
            result = self.connection.execute(sql, params)
            names = [column[0] for column in result.description]
            return [dict(zip(names, row)) for row in result.fetchall()]

    def kpis(self, scope: Scope) -> KPIs:
        return KPIs(**self._run(self.queries["kpis"], scope)[0])

    def trends(self, scope: Scope, grain: Grain) -> list[Trend]:
        key = "date_received" if grain == Grain.daily else "month_start"
        return [Trend(period_start=row.pop(key), **row) for row in self._run(self.queries[grain], scope)]

    def distributions(self, scope: Scope, dimension: Dimension) -> list[Distribution]:
        return [Distribution(category=row.pop(dimension.value), **row)
                for row in self._run(self.queries[dimension], scope)]

    def response_performance(self, scope: Scope, dimension: Dimension) -> list[ResponsePerformance]:
        sql = _local_sql(SQL_DIR / "08_timely_response.sql").replace("product", dimension.value)
        return [ResponsePerformance(category=row.pop(dimension.value), **row) for row in self._run(sql, scope)]

    def quality(self, scope: Scope) -> Quality:
        # This immutable snapshot was validated for unique IDs and required fields before export.
        return Quality(**self._run(QUALITY_SQL, scope)[0])


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def analytics_connection():
    return duckdb.connect(config={"threads": "1", "memory_limit": "96MB",
                                  "autoinstall_known_extensions": "false", "autoload_known_extensions": "false"})
