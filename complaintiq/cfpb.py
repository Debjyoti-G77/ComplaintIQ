# SPDX-License-Identifier: Apache-2.0
"""Bounded CFPB search client, adapted from the upstream client.

Modified for ComplaintIQ. See THIRD_PARTY_NOTICES.md for provenance and changes.
"""

import http.client
import json
import math
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .normalize import Complaint, complaint_id, normalize_complaint

BASE_URL = "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"
MAX_PAGE_SIZE = 100
MAX_RECORDS = 1_000
MAX_COMPLETE_RECORDS = 10_000
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
MAX_RETRY_DELAY = 30


class CFPBError(RuntimeError):
    """The extraction could not safely complete."""


class CFPBLimitError(CFPBError):
    """The reported total exceeds the complete-search bound."""


@dataclass(frozen=True)
class SearchResult:
    records: list[Complaint]
    pages_fetched: int
    total_matches: int
    records_received: int


def _retry_after(headers: Message | None) -> float:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return 0
    try:
        if value.isascii() and value.isdecimal():
            return float(int(value))
        until = parsedate_to_datetime(value)
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return max(0, (until - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


def _cursor_token(pair: object, page: int) -> str:
    if not isinstance(pair, list) or len(pair) != 2:
        raise CFPBError(f"Page {page}: missing or malformed continuation cursor")
    timestamp, identifier = pair
    if type(timestamp) is not int or timestamp < 0:
        raise CFPBError(f"Page {page}: malformed continuation timestamp")
    try:
        return f"{timestamp}_{complaint_id(identifier)}"
    except ValueError:
        raise CFPBError(f"Page {page}: malformed continuation identifier") from None


class CFPBAPIClient:
    """Retrieve a small, validated batch from the public CFPB API."""

    def __init__(self, timeout: float = 30, max_retries: int = 3):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        if type(max_retries) is not int or not 0 <= max_retries <= 5:
            raise ValueError("max_retries must be an integer between 0 and 5")
        self.timeout = timeout
        self.max_retries = max_retries

    def _request(self, params: dict[str, str | int], page: int) -> object:
        request = Request(
            f"{BASE_URL}?{urlencode(params)}",
            headers={"Accept": "application/json", "User-Agent": "ComplaintIQ/0.1"},
        )
        for attempt in range(self.max_retries + 1):
            retry_after = 0
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except ValueError:
                raise CFPBError(f"Page {page}: response is not valid JSON") from None
            except HTTPError as error:
                with error:
                    failure = f"HTTP {error.code} ({error.reason})"
                    if error.code not in RETRYABLE_STATUS:
                        raise CFPBError(f"Page {page}: CFPB returned {failure}") from None
                    retry_after = _retry_after(error.headers)
            except (URLError, OSError, http.client.IncompleteRead) as error:
                reason = error.reason if isinstance(error, URLError) else error
                failure = f"network error ({reason})"
            if attempt == self.max_retries:
                raise CFPBError(f"Page {page}: {failure} after {attempt + 1} attempt(s)") from None
            if retry_after > MAX_RETRY_DELAY:
                raise CFPBError(f"Page {page}: {failure} requested a retry beyond the 30s wait limit")
            time.sleep(max(2**attempt, retry_after))

    def exact_count(self, start_date: date, end_date: date) -> int:
        """Return only an explicitly exact count for the inclusive search window."""
        payload = self._request({
            "date_received_min": start_date.isoformat(),
            "date_received_max": end_date.isoformat(),
            "size": 1, "frm": 0, "page": 1, "sort": "created_date_desc",
            "no_aggs": "true", "no_highlight": "true",
        }, 1)
        hits, count = _page_hits(payload, 1)
        data = cast(dict, payload)
        if not isinstance(data["hits"].get("total"), dict) or len(hits) != min(count, 1):
            raise CFPBError("CFPB did not provide a reconciled exact count")
        _check_freshness(data)
        return count

    def fetch(
        self, start_date: date, end_date: date, *, page_size: int = 25, max_records: int = 100,
        require_complete: bool = False,
    ) -> SearchResult:
        if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
            raise ValueError("provide valid start and end dates in chronological order")
        if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        limit = MAX_COMPLETE_RECORDS if require_complete else MAX_RECORDS
        if type(max_records) is not int or not 1 <= max_records <= limit:
            raise ValueError(f"max_records must be between 1 and {limit}")

        # CFPB requires frm to be a multiple of size and computes breakpoints using size.
        size = min(page_size, max_records)
        params: dict[str, str | int] = {
            "date_received_min": start_date.isoformat(),
            "date_received_max": end_date.isoformat(),
            "size": size,
            "sort": "created_date_desc",
            "no_aggs": "true",
            "no_highlight": "true",
        }
        records: list[Complaint] = []
        seen_ids: set[str] = set()
        seen_cursors: set[str] = set()
        total_matches = None

        for page, offset in enumerate(range(0, max_records, size), start=1):
            params.update(frm=offset, page=page)
            payload = self._request(params, page)
            hits, total = _page_hits(payload, page)
            if require_complete:
                data = cast(dict, payload)
                if not isinstance(data["hits"].get("total"), dict):
                    raise CFPBError("CFPB complete retrieval requires an explicitly exact total")
                _check_freshness(data)
                if total > max_records:
                    raise CFPBLimitError(f"CFPB reported {total} matches above the {max_records} cap")
            if total_matches is not None and total != total_matches:
                raise CFPBError(f"Page {page}: match count changed during pagination")
            total_matches = total
            if len(hits) != min(size, total - offset):
                raise CFPBError(f"Page {page}: hit count is inconsistent with the reported total")

            for position, hit in enumerate(hits, start=1):
                if not isinstance(hit, dict) or not isinstance(hit.get("_source"), dict):
                    raise CFPBError(f"Page {page}, hit {position}: expected a complaint object")
                try:
                    record = normalize_complaint(hit["_source"])
                except ValueError as error:
                    raise CFPBError(f"Page {page}, hit {position}: {error}") from None
                identifier = cast(str, record["complaint_id"])
                if identifier in seen_ids:
                    raise CFPBError(f"Page {page}, hit {position}: duplicate complaint ID")
                seen_ids.add(identifier)
                records.append(record)

            if len(records) >= min(total, max_records):
                return SearchResult(records[:max_records], page, total, len(records))

            # The breakpoint key is the destination page, not the current page.
            meta = cast(dict, payload).get("_meta")
            breakpoints = meta.get("break_points") if isinstance(meta, dict) else None
            pair = breakpoints.get(str(page + 1)) if isinstance(breakpoints, dict) else None
            cursor = _cursor_token(pair, page)
            if cursor in seen_cursors:
                raise CFPBError(f"Page {page}: repeated continuation cursor")
            if "sort" in hits[-1] and cursor != _cursor_token(hits[-1]["sort"], page):
                raise CFPBError(f"Page {page}: continuation cursor does not match the last hit")
            seen_cursors.add(cursor)
            params["search_after"] = cursor

        raise CFPBError("Page limit reached before the extraction could complete")


def _check_freshness(payload: dict) -> None:
    meta = payload.get("_meta")
    if isinstance(meta, dict) and (meta.get("has_data_issue") or meta.get("is_data_stale")):
        raise CFPBError("CFPB marked the search data as stale or incomplete")


def _page_hits(payload: object, page: int) -> tuple[list, int]:
    if not isinstance(payload, dict) or not isinstance(payload.get("hits"), dict):
        raise CFPBError(f"Page {page}: expected a JSON search result with a hits object")
    envelope = payload["hits"]
    hits = envelope.get("hits")
    total = envelope.get("total")
    if isinstance(total, dict) and total.get("relation") == "eq":
        total = total.get("value")
    if not isinstance(hits, list) or type(total) is not int or total < 0:
        raise CFPBError(f"Page {page}: expected a hit list and an exact nonnegative total")
    shards = payload.get("_shards")
    if payload.get("timed_out") or payload.get("terminated_early") or (
        isinstance(shards, dict) and shards.get("failed", 0)
    ):
        raise CFPBError(f"Page {page}: CFPB reported incomplete search results")
    return hits, total
