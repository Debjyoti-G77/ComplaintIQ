"""Privacy-minimized records and batch preparation for the GCP warehouse."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import TypedDict

from .cfpb import BASE_URL, MAX_COMPLETE_RECORDS, CFPBAPIClient, CFPBLimitError
from .cfpb_export import csv_records
from .normalize import complaint_id

VERSION = "cfpb_metadata_v1"
FIRST_DAY = date(2011, 12, 1)
DAY = timedelta(days=1)
CLUSTERING = ("product", "state", "complaint_id")
SCHEMA = (
    ("complaint_id", "STRING", "REQUIRED"),
    ("date_received", "DATE", "REQUIRED"),
    ("product", "STRING", "REQUIRED"),
    ("state", "STRING", "NULLABLE"),
    ("submission_channel", "STRING", "NULLABLE"),
    ("timely_response", "BOOLEAN", "NULLABLE"),
)
TARGET_SCHEMA = SCHEMA + (
    ("source_kind", "STRING", "REQUIRED"),
    ("observed_at", "TIMESTAMP", "REQUIRED"),
    ("batch_sha256", "STRING", "REQUIRED"),
)

# Only these controlled classifications cross the export boundary.
PRODUCTS = {
    "Checking or savings account": "CHECKING_SAVINGS",
    "Credit card": "CREDIT_CARD",
    "Credit card or prepaid card": "CREDIT_OR_PREPAID_CARD",
    "Credit reporting": "CREDIT_REPORTING",
    "Credit reporting, credit repair services, or other personal consumer reports": "CREDIT_REPORTING",
    "Credit reporting or other personal consumer reports": "CREDIT_REPORTING",
    "Debt collection": "DEBT_COLLECTION",
    "Debt or credit management": "DEBT_CREDIT_MANAGEMENT",
    "Money transfer, virtual currency, or money service": "MONEY_TRANSFER",
    "Money transfer": "MONEY_TRANSFER",
    "Mortgage": "MORTGAGE",
    "Payday loan, title loan, personal loan, or advance loan": "PERSONAL_PAYDAY_TITLE_ADVANCE",
    "Payday loan, title loan, or personal loan": "PERSONAL_PAYDAY_TITLE_ADVANCE",
    "Payday loan": "PAYDAY_LOAN",
    "Prepaid card": "PREPAID_CARD",
    "Student loan": "STUDENT_LOAN",
    "Vehicle loan or lease": "VEHICLE_LOAN_LEASE",
    "Bank account or service": "BANK_ACCOUNT_SERVICE",
    "Consumer Loan": "CONSUMER_LOAN",
    "Debt settlement": "DEBT_SETTLEMENT",
    "Virtual currency": "VIRTUAL_CURRENCY",
}
STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE "
    "NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY AS GU MP PR VI".split()
)
CHANNELS = {
    "Web": "WEB", "Phone": "PHONE", "Postal mail": "POSTAL_MAIL", "Email": "EMAIL",
    "Fax": "FAX", "Referral": "REFERRAL",
}


class WarehouseError(RuntimeError):
    """The ingestion could not safely proceed."""


class InDoubtError(WarehouseError):
    """A potentially mutating remote operation has an unknown outcome."""


class WarehouseRow(TypedDict):
    complaint_id: str
    date_received: str
    product: str
    state: str | None
    submission_channel: str | None
    timely_response: bool | None


def json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def parse_date(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value or parsed < FIRST_DAY:
        raise ValueError("Expected YYYY-MM-DD within the CFPB reporting period")
    return parsed


def project_record(record: dict) -> WarehouseRow:
    identifier = complaint_id(record.get("complaint_id"))
    if len(identifier) > 19:
        raise ValueError("Complaint ID exceeds the warehouse limit")
    received = parse_date(record.get("date_received") or "")
    product = record.get("product")
    if not isinstance(product, str) or not product.strip():
        raise ValueError("Missing product classification")
    state = record.get("state")
    channel = record.get("submitted_via")
    timely = record.get("timely")
    return {
        "complaint_id": identifier,
        "date_received": received.isoformat(),
        "product": PRODUCTS.get(product, "OTHER"),
        "state": state if isinstance(state, str) and state in STATES else None,
        "submission_channel": CHANNELS.get(channel, "OTHER") if isinstance(channel, str) else None,
        "timely_response": {"Yes": True, "No": False}.get(timely) if isinstance(timely, str) else None,
    }


@dataclass(frozen=True)
class CloudConfig:
    project: str
    raw_bucket: str
    state_bucket: str
    dataset: str = "complaintiq"
    table: str = "complaints"
    location: str = "us-central1"
    maximum_bytes_billed: int = 1_000_000_000

    @property
    def table_id(self) -> str:
        return f"{self.project}.{self.dataset}.{self.table}"

    @classmethod
    def from_env(cls):
        cfg = cls(
            project=os.environ.get("COMPLAINTIQ_GCP_PROJECT", ""),
            raw_bucket=os.environ.get("COMPLAINTIQ_GCS_BUCKET", ""),
            state_bucket=os.environ.get("COMPLAINTIQ_STATE_BUCKET", ""),
            dataset=os.environ.get("COMPLAINTIQ_BQ_DATASET", "complaintiq"),
            table=os.environ.get("COMPLAINTIQ_BQ_TABLE", "complaints"),
            location=os.environ.get("COMPLAINTIQ_GCP_LOCATION", "us-central1"),
            maximum_bytes_billed=int(os.environ.get("COMPLAINTIQ_BQ_MAX_BYTES", "1000000000")),
        )
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", cfg.project)
            or not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket)
                       for bucket in (cfg.raw_bucket, cfg.state_bucket))
            or cfg.raw_bucket == cfg.state_bucket
            or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,100}", name)
                       for name in (cfg.dataset, cfg.table))
            or not re.fullmatch(r"[a-zA-Z0-9-]{2,25}", cfg.location)
            or cfg.maximum_bytes_billed <= 0
        ):
            raise ValueError("Invalid warehouse environment configuration")
        return cfg


@dataclass(frozen=True)
class Batch:
    path: Path
    sha256: str
    rows: int


@dataclass(frozen=True)
class Prepared:
    batches: list[Batch]
    rows: int
    sha256: str
    provenance: dict[str, str]


def prepare_batches(records, directory: Path, provenance: dict[str, str], batch_rows: int) -> Prepared:
    # Complete the read, including archive CRC validation, before making any cloud write.
    if not 1 <= batch_rows <= 100_000:
        raise ValueError("Batch row limit is out of range")
    seen = set()
    batches = []
    rows = []
    start, end = (parse_date(provenance[field]).isoformat() for field in ("start_date", "end_date"))
    if start > end:
        raise ValueError("Source coverage dates are reversed")

    def flush():
        content = b"".join(json_bytes(row) + b"\n" for row in rows)
        path = directory / f"{len(batches):06d}.ndjson"
        path.write_bytes(content)
        batches.append(Batch(path, hashlib.sha256(content).hexdigest(), len(rows)))
        rows.clear()

    for record in records:
        row = project_record(record)
        if not start <= row["date_received"] <= end:
            raise WarehouseError("Record falls outside its declared source coverage")
        if row["complaint_id"] in seen:
            raise WarehouseError("Source contains duplicate complaint IDs")
        seen.add(row["complaint_id"])
        rows.append(row)
        if len(rows) == batch_rows:
            flush()
    if rows:
        flush()
    fingerprint = hashlib.sha256(json_bytes({
        "schema": VERSION, "source": provenance, "parts": [batch.sha256 for batch in batches],
    })).hexdigest()
    return Prepared(batches, len(seen), fingerprint, provenance)


def api_records(client: CFPBAPIClient, start: date, end: date):
    """Split oversized windows and use a reconciled CSV export for an oversized day."""
    try:
        result = client.fetch(start, end, page_size=100, max_records=MAX_COMPLETE_RECORDS,
                              require_complete=True)
    except CFPBLimitError:
        if start == end:
            yield from csv_records(client, start, end)
            return
        middle = start + (end - start) // 2
        yield from api_records(client, start, middle)
        yield from api_records(client, middle + DAY, end)
        return
    if len(result.records) != result.total_matches or result.records_received != result.total_matches:
        raise WarehouseError("CFPB window was partial or truncated")
    for record in result.records:
        if not start <= parse_date(record["date_received"]) <= end:
            raise WarehouseError("CFPB returned a record outside the requested window")
        yield record


def incremental_window(initial: date, through: date, checkpoint: date | None,
                       overlap: int, advance_days: int) -> tuple[date, date] | None:
    frontier = initial if checkpoint is None else checkpoint + DAY
    if frontier > through:
        return None
    return max(FIRST_DAY, initial, frontier - overlap * DAY), min(
        through, frontier + (advance_days - 1) * DAY
    )


def api_provenance(start: date, end: date) -> dict[str, str]:
    return {"kind": "api", "source_url": BASE_URL,
            "start_date": start.isoformat(), "end_date": end.isoformat()}
