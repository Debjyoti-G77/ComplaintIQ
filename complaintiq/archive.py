"""Read official CFPB historical complaint CSVs directly from a local ZIP."""

import csv
import io
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo
from zlib import error as DecompressionError

from .normalize import Complaint, normalize_complaint

MAX_COMPRESSED_BYTES = 150_000_000
MAX_UNCOMPRESSED_BYTES = 1_500_000_000
NORMALIZED_SCHEMA = "complaintiq.complaint.v1"
SOURCE_TYPE = "cfpb_foia_narrative_archive"
CSV_TO_NORMALIZED = {
    "Complaint ID": "complaint_id",
    "Date received": "date_received",
    "Date sent to company": "date_sent_to_company",
    "Product": "product",
    "Sub-product": "sub_product",
    "Issue": "issue",
    "Sub-issue": "sub_issue",
    "Company": "company",
    "State": "state",
    "ZIP code": "zip_code",
    "Tags": "tags",
    "Submitted via": "submitted_via",
    "Consumer consent provided?": "consumer_consent_provided",
    "Consumer disputed?": "consumer_disputed",
    "Company response to consumer": "company_response",
    "Company public response": "company_public_response",
    "Timely response?": "timely",
    "Consumer complaint narrative": "complaint_what_happened",
}
REQUIRED_HEADERS = (
    "Complaint ID", "Date received", "Product", "Issue", "Consumer complaint narrative"
)


class ArchiveError(ValueError):
    """The archive or its CSV did not pass validation."""


@dataclass(frozen=True)
class ArchivedComplaints:
    member_name: str
    uncompressed_bytes: int
    headers: tuple[str, ...]
    records: Iterator[Complaint]


def _csv_member(archive: ZipFile, compressed_bytes: int) -> ZipInfo:
    members = archive.infolist()
    if len(members) > 32:
        raise ArchiveError("ZIP has too many entries for a single CSV export")
    files = []
    seen_paths = set()
    for entry in members:
        name = entry.orig_filename
        path = name.removesuffix("/") if entry.is_dir() else name
        if (
            any(ord(character) < 32 or character in '\\:' for character in name)
            or any(not part or part in {".", ".."} or part.endswith((".", " "))
                   for part in path.split("/"))
        ):
            raise ArchiveError("ZIP contains an unsafe member path")
        if path.casefold() in seen_paths:
            raise ArchiveError("ZIP contains duplicate member paths")
        seen_paths.add(path.casefold())
        file_type = stat.S_IFMT(entry.external_attr >> 16)
        if file_type not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG):
            raise ArchiveError("ZIP contains a non-regular member")
        if entry.flag_bits & 1:
            raise ArchiveError("ZIP contains an encrypted member")
        if entry.is_dir():
            if entry.file_size:
                raise ArchiveError("ZIP directory entry contains data")
            continue
        files.append(entry)

    if len(files) != 1 or PurePosixPath(files[0].filename).suffix.lower() != ".csv":
        raise ArchiveError("ZIP must contain exactly one CSV file")
    member = files[0]
    if member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
        raise ArchiveError("CSV member uses an unsupported compression method")
    if not 0 < member.file_size <= MAX_UNCOMPRESSED_BYTES:
        raise ArchiveError("CSV member is empty or exceeds the uncompressed size limit")
    if not 0 < member.compress_size <= compressed_bytes:
        raise ArchiveError("CSV member has an invalid compressed size")
    return member


def _records(
    reader, headers: tuple[str, ...], on_invalid_record: Callable[[int, str], None] | None
) -> Iterator[Complaint]:
    mapping = [(index, CSV_TO_NORMALIZED[header]) for index, header in enumerate(headers)
               if header in CSV_TO_NORMALIZED]
    for number, row in enumerate(reader, start=1):
        try:
            if len(row) != len(headers):
                raise ValueError("unexpected column count")
            record = normalize_complaint({field: row[index] for index, field in mapping})
        except ValueError as error:
            if on_invalid_record is None:
                raise ArchiveError(f"CSV data row {number}: {error}") from None
            on_invalid_record(number, str(error))
            continue
        yield record


@contextmanager
def open_archive(
    path: Path, *, on_invalid_record: Callable[[int, str], None] | None = None
) -> Iterator[ArchivedComplaints]:
    """Stream normalized rows, optionally reporting recoverable data-row errors."""
    try:
        with path.open("rb") as source:
            source.seek(0, io.SEEK_END)
            compressed_bytes = source.tell()
            source.seek(0)
            if not 0 < compressed_bytes <= MAX_COMPRESSED_BYTES:
                raise ArchiveError("ZIP is empty or exceeds the 150 MB compressed limit")
            if source.read(4) != b"PK\x03\x04":
                raise ArchiveError("File is not a supported ZIP")
            source.seek(0)
            with ZipFile(source) as archive:
                member = _csv_member(archive, compressed_bytes)
                with archive.open(member) as raw, io.TextIOWrapper(
                    raw, encoding="utf-8-sig", newline=""
                ) as decoded:
                    reader = csv.reader(decoded, strict=True)
                    headers = tuple(next(reader, ()))
                    if not headers or any(not header.strip() for header in headers):
                        raise ArchiveError("CSV has missing or blank headers")
                    if len({header.casefold() for header in headers}) != len(headers):
                        raise ArchiveError("CSV has duplicate headers")
                    missing = [header for header in REQUIRED_HEADERS if header not in headers]
                    if missing:
                        raise ArchiveError(f"CSV is missing required columns: {', '.join(missing)}")
                    yield ArchivedComplaints(
                        member.filename, member.file_size, headers,
                        _records(reader, headers, on_invalid_record),
                    )
    except UnicodeDecodeError:
        raise ArchiveError("CSV is not valid UTF-8") from None
    except csv.Error:
        raise ArchiveError("CSV contains malformed syntax or an oversized field") from None
    except (BadZipFile, NotImplementedError, RuntimeError, EOFError, DecompressionError):
        raise ArchiveError("ZIP is corrupt or unsupported") from None
