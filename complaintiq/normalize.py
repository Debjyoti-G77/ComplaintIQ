"""Convert CFPB complaint sources to a stable, JSON-serializable schema."""

from datetime import date, datetime

Complaint = dict[str, str | None]

TEXT_FIELDS = (
    "company",
    "product",
    "sub_product",
    "issue",
    "sub_issue",
    "state",
    "zip_code",
    "tags",
    "submitted_via",
    "consumer_consent_provided",
    "consumer_disputed",
    "company_response",
    "company_public_response",
    "timely",
    "complaint_what_happened",
)


def complaint_id(value: object) -> str:
    """Validate a positive CFPB identifier and return its decimal string."""
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        if canonical := value.lstrip("0"):
            return canonical
    raise ValueError("complaint_id must be a positive decimal identifier")


def optional_text(source: dict[str, object], field: str) -> str | None:
    value = source.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text or null")
    return value if value.strip() else None


def normalize_date(value: str, field: str) -> str:
    try:
        if "T" in value:
            return datetime.fromisoformat(value).date().isoformat()
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"{field} must be an ISO date or timestamp")


def normalize_complaint(source: dict[str, object]) -> Complaint:
    received = optional_text(source, "date_received")
    if received is None:
        raise ValueError("date_received is required")
    sent = optional_text(source, "date_sent_to_company")
    return {
        "complaint_id": complaint_id(source.get("complaint_id")),
        "date_received": normalize_date(received, "date_received"),
        "date_sent_to_company": normalize_date(sent, "date_sent_to_company") if sent else None,
        **{field: optional_text(source, field) for field in TEXT_FIELDS},
    }
