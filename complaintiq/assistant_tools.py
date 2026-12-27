"""Allowlisted tools over Phase 10 service methods, with verified rendering."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .assistant_types import MetricEvidence, Source
from .serving_analytics import Dimension, Distribution, Grain, KPIs, Quality, ResponsePerformance, Scope, Trend


class TrendArgs(Scope):
    grain: Grain = Grain.monthly


class DistributionArgs(Scope):
    dimension: Dimension = Dimension.product
    limit: int = Field(default=5, ge=1, le=10, strict=True)


class ResponseArgs(DistributionArgs):
    order: Literal["lowest_rate", "most_untimely"] = "lowest_rate"

class VolumeArgs(DistributionArgs):
    direction: Literal["highest", "lowest"] = "highest"


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


TOOLS = {
    "executive_kpis": (Scope, "Total volume, timely rate and response counts."),
    "complaint_trends": (TrendArgs, "Complaint volume over time. Compare adjacent months with one monthly call spanning both periods."),
    "distributions": (VolumeArgs, "Rank complaint volume by product, state or submission_channel; direction highest or lowest."),
    "response_performance": (ResponseArgs, "Rank response performance by product, state or channel, using known statuses for rates."),
    "data_quality": (Scope, "Missing values, dates and complaint ID quality."),
    "search_knowledge": (NoArgs, "Retrieve source use, metric definitions, classifier reliability or limitations."),
    "clarify": (NoArgs, "Use by itself if the question has ambiguous dates, dimension or metric."),
    "unsupported": (NoArgs, "Use by itself for external, individual, current, or non-ComplaintIQ questions."),
}

ANALYTICS_OUTPUTS = {
    "executive_kpis": TypeAdapter(KPIs),
    "complaint_trends": TypeAdapter(Annotated[list[Trend], Field(max_length=92)]),
    "distributions": TypeAdapter(Annotated[list[Distribution], Field(max_length=10)]),
    "response_performance": TypeAdapter(Annotated[list[ResponsePerformance], Field(max_length=10)]),
    "data_quality": TypeAdapter(Quality),
}


def validate_arguments(model, args):
    if not isinstance(args, dict):
        raise ValueError("Expected argument object")
    for date_field in ("start_date", "end_date"):
        if date_field in args and (not isinstance(args[date_field], str)
                                   or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args[date_field])):
            raise ValueError("Dates must be ISO strings")
    return model.model_validate(args)


ANALYTICS_SOURCE = Source(document_id="cfpb-sandbox-snapshot", chunk_id="verified-daily-fact",
                          title="ComplaintIQ verified CFPB snapshot and Phase 8 metrics", location="docs/analytics.md")


def tool_schemas():
    result = []
    for name, (arguments, description) in TOOLS.items():
        schema = arguments.model_json_schema()
        # Keep native tool schemas compact. Actual validation uses the full Pydantic enum schemas.
        fields = {}
        for field, spec in schema.get("properties", {}).items():
            if field in ("product", "state", "submission_channel"):
                description_by_field = {"product": "Optional filter using the requested uppercase warehouse product code.",
                                        "state": "Optional filter using the requested two-letter uppercase state code; MISSING selects null.",
                                        "submission_channel": "Optional filter using the requested uppercase channel code; MISSING selects null."}
                fields[field] = {"type": "string", "description": description_by_field[field]}
            elif "$ref" in spec:
                fields[field] = schema["$defs"][spec["$ref"].split("/")[-1]]
            else:
                fields[field] = {key: value for key, value in spec.items() if key not in {"title", "default"}}
            if field == "start_date":
                fields[field]["description"] = "First receipt date included, YYYY-MM-DD. For a full month use its first day."
            elif field == "end_date":
                fields[field]["description"] = "First receipt date excluded, YYYY-MM-DD. For a full month use the first day of the next month."
            elif field == "limit":
                fields[field]["description"] = "Number of ranking rows requested by the user."
        result.append({"type": "function", "function": {"name": name, "description": description,
                       "parameters": {"type": "object", "properties": fields, "additionalProperties": False}}})
    return result


def percentage(value):
    return "unavailable" if value is None else f"{value:.2%}"


def category(value):
    return value if value is not None else "Missing"


def execute(analytics, name, arguments, identifier):
    return render(name, arguments, analytics_result(analytics, name, arguments), identifier)


def analytics_result(analytics, name, arguments):
    match name:
        case "executive_kpis":
            return analytics.kpis(arguments)
        case "data_quality":
            return analytics.quality(arguments)
        case "complaint_trends":
            return analytics.trends(arguments, arguments.grain)
        case "distributions":
            rows = analytics.distributions(arguments, arguments.dimension)
            if arguments.direction == "lowest":
                rows = sorted(rows, key=lambda row: (row.complaint_count, row.category is None, row.category))
            return rows[:arguments.limit]
        case "response_performance":
            rows = analytics.response_performance(arguments, arguments.dimension)
            if arguments.order == "lowest_rate":
                rows = sorted((row for row in rows if row.timely_response_rate is not None),
                              key=lambda row: (row.timely_response_rate, category(row.category)))
            else:
                rows = sorted(rows, key=lambda row: (-row.untimely_response_count, category(row.category)))
            return rows[:arguments.limit]
        case _:
            raise ValueError("Unknown analytics tool")


def render(name, arguments, result, identifier):
    match name:
        case "executive_kpis":
            data = result.model_dump(mode="json")
            text = (f"{data['complaint_count']:,} complaints, {data['untimely_response_count']:,} untimely responses "
                    f"and {data['unknown_response_count']:,} unknown statuses. Timely among known responses: "
                    f"{percentage(data['timely_response_rate'])}.")
        case "data_quality":
            data = result.model_dump(mode="json")
            total = data["source_row_count"]
            for field in ("state", "submission_channel"):
                data[f"missing_{field}_rate"] = data[f"missing_{field}_count"] / total if total else None
            text = (f"{data['source_row_count']:,} complaints across {data['observed_receipt_day_count']} observed days. "
                    f"Missing state: {data['missing_state_count']:,} ({percentage(data['missing_state_rate'])}). Missing channel: "
                    f"{data['missing_submission_channel_count']:,} ({percentage(data['missing_submission_channel_rate'])}). "
                    f"Duplicate IDs: {data['duplicate_complaint_id_count']:,}. Missingness rates use all complaints in scope.")
        case "complaint_trends":
            periods = result
            rows = [row.model_dump(mode="json") for row in periods]
            changes = []
            for earlier, later in zip(periods, periods[1:]):
                a, b = earlier.period_start, later.period_start
                adjacent = b.year * 12 + b.month == a.year * 12 + a.month + 1
                if (arguments.grain == Grain.monthly and arguments.start_date.day == arguments.end_date.day == 1
                        and adjacent and earlier.complaint_count):
                    delta = later.complaint_count - earlier.complaint_count
                    changes.append({"from": a.isoformat(), "to": b.isoformat(), "change": delta,
                                    "change_rate": delta / earlier.complaint_count})
            displayed = rows if len(rows) <= 12 else rows[:6] + rows[-6:]
            data = {"period_count": len(rows), "complaint_count": sum(row.complaint_count for row in periods),
                    "rows": displayed, "changes": changes, "rows_truncated": len(rows) > len(displayed)}
            counts = "; ".join(f"{row['period_start']}: {row['complaint_count']:,}" for row in displayed)
            comparison = " ".join(f"{item['from']} to {item['to']}: {item['change']:+,} ({item['change_rate']:+.2%})."
                                  for item in changes)
            text = (f"{data['complaint_count']:,} complaints across {len(rows)} observed periods. "
                    f"{'First and last periods: ' if data['rows_truncated'] else ''}{counts}. {comparison}"
                    if displayed else "No complaints matched these trend filters.")
        case "distributions":
            rows = result
            data = {"rows": [row.model_dump(mode="json") for row in rows]}
            text = "; ".join(f"{category(row.category)}: {row.complaint_count:,} ({percentage(row.complaint_share)})"
                             for row in rows) + "." if rows else "No complaints matched these distribution filters."
        case "response_performance":
            rows = result
            data = {"rows": [row.model_dump(mode="json") for row in rows]}
            text = "; ".join(f"{category(row.category)}: {row.untimely_response_count:,} untimely, "
                             f"{row.unknown_response_count:,} unknown, {percentage(row.timely_response_rate)} timely "
                             f"({row.known_response_count:,} known)" for row in rows) + "." if rows else (
                                 "No response groups matched these filters and ranking rules.")
        case _:
            raise ValueError("Unknown analytics tool")
    scope = arguments.model_dump(mode="json", exclude_none=True)
    period = f"Receipt dates {scope['start_date']} through {scope['end_date']} (exclusive)."
    labels = ", ".join(f"{name.replace('_', ' ')}={scope[name]}" for name in ("product", "state", "submission_channel")
                       if name in scope)
    if labels:
        period += f" Filters: {labels}."
    return MetricEvidence(evidence_id=identifier, tool=name, scope=scope, values=data), f"{text} {period}"
