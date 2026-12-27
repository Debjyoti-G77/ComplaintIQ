"""Reconcile the official filtered CSV stream against exact CFPB search counts."""

import csv
from datetime import date
import http.client
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .archive import CSV_TO_NORMALIZED
from .cfpb import BASE_URL, CFPBAPIClient, CFPBError, CFPBLimitError
from .normalize import Complaint, normalize_complaint

MAX_EXPORT_RECORDS = 100_000
MAX_EXPORT_BYTES = 128 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
EXPORT_COLUMNS = {
    header: field for header, field in CSV_TO_NORMALIZED.items()
    if field in {"complaint_id", "date_received", "product", "state", "submitted_via", "timely"}
}


def _lines(response):
    length = response.headers.get("Content-Length")
    if length is not None and (not length.isascii() or not length.isdecimal()
                               or int(length) > MAX_EXPORT_BYTES):
        raise CFPBError("Invalid or oversized CFPB export Content-Length")
    received = 0
    while line := response.readline(MAX_LINE_BYTES + 1):
        received += len(line)
        if received > MAX_EXPORT_BYTES or len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise CFPBError("CFPB CSV stream has a truncated or oversized line")
        yield line.decode("utf-8-sig" if received == len(line) else "utf-8")
    if length is not None and received != int(length):
        raise CFPBError("CFPB CSV stream did not match its Content-Length")


def csv_records(client: CFPBAPIClient, start: date, end: date):
    """Yield only metadata; completeness is established when this iterator reaches EOF."""
    expected = client.exact_count(start, end)
    if expected > MAX_EXPORT_RECORDS:
        raise CFPBLimitError(f"CFPB reported {expected} matches above its CSV export limit")
    if not expected:
        return
    params = urlencode({
        "format": "csv", "date_received_min": start.isoformat(), "date_received_max": end.isoformat(),
        "no_aggs": "true", "no_highlight": "true", "sort": "created_date_desc",
    })
    request = Request(f"{BASE_URL}?{params}", headers={
        "Accept": "text/csv", "Accept-Encoding": "identity", "User-Agent": "ComplaintIQ/0.1",
    })
    seen: set[str] = set()
    try:
        with urlopen(request, timeout=client.timeout) as response:
            if response.headers.get_content_type() != "text/csv":
                raise CFPBError("CFPB export did not return CSV")
            reader = csv.reader(_lines(response), strict=True)
            headers = next(reader, [])
            if not EXPORT_COLUMNS.keys() <= set(headers) or len(set(headers)) != len(headers):
                raise CFPBError("CFPB CSV headers are incomplete or duplicated")
            columns = [(headers.index(name), field) for name, field in EXPORT_COLUMNS.items()]
            for number, row in enumerate(reader, start=1):
                if number > expected or len(row) != len(headers):
                    raise CFPBError("CFPB CSV row count or shape disagrees with the export contract")
                record: Complaint = normalize_complaint({field: row[i] for i, field in columns})
                identifier = record["complaint_id"]
                if identifier in seen:
                    raise CFPBError("CFPB CSV contains a duplicate complaint ID")
                if not start.isoformat() <= record["date_received"] <= end.isoformat():
                    raise CFPBError("CFPB CSV contains a receipt date outside the requested window")
                seen.add(identifier)
                yield record
    except (ValueError, csv.Error, OSError, http.client.HTTPException):
        raise CFPBError("CFPB CSV retrieval was interrupted or malformed") from None
    if len(seen) != expected or client.exact_count(start, end) != expected:
        raise CFPBError("CFPB CSV count failed reconciliation with exact search totals")
