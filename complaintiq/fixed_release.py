"""Build the fixed public disclosure from the verified CFPB snapshot."""

import argparse
import hashlib
import json
import tempfile
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from .serving_analytics import (
    Analytics, Channel, Dimension, Distribution, END, Grain, KPIs, Product,
    Quality, Scope, SNAPSHOT_SHA256, START, Trend,
)

PROFILE = "public-fixed-v2"
ARTIFACT = "aggregate.json"
MAX_BYTES = 64_000
MIN_COUNT = 5
MONTHS = [START, date(2026, 6, 1), date(2026, 7, 1)]
REGIONS = {
    "Northeast": "CT ME MA NH RI VT NJ NY PA",
    "Midwest": "IN IL MI OH WI IA KS MN MO NE ND SD",
    "South": "DE DC FL GA MD NC SC VA WV AL KY MS TN AR LA OK TX",
    "West": "AZ CO ID MT NV NM UT WY AK CA HI OR WA",
}
REGION_BY_STATE = {state: region for region, states in REGIONS.items() for state in states.split()}
OTHER = "Other jurisdictions"
CATEGORIES = {
    Dimension.product: set(Product),
    Dimension.state: {*REGIONS, OTHER, "MISSING"},
    Dimension.submission_channel: {str(channel) for channel in Channel if channel != "MISSING"} | {None},
}
COUNT_FIELDS = ("complaint_count", "timely_response_count", "untimely_response_count", "unknown_response_count")


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    totals: KPIs
    months: list[Trend]
    distributions: dict[Dimension, list[Distribution]]
    quality: Quality


def check_release(data: Release):
    """Fail closed on inconsistent totals, sparse positive counts or unexpected cuts."""
    totals = data.totals
    if [row.period_start for row in data.months] != MONTHS or data.distributions.keys() != CATEGORIES.keys():
        raise ValueError("Unexpected disclosure groupings")
    for row in [totals, *data.months]:
        counts = [getattr(row, field) for field in COUNT_FIELDS]
        if any(value != 0 and value < MIN_COUNT for value in counts) or counts[0] != sum(counts[1:]):
            raise ValueError("Sparse or inconsistent response counts")
    for field in COUNT_FIELDS:
        if sum(getattr(row, field) for row in data.months) != getattr(totals, field):
            raise ValueError("Monthly counts do not reconcile")
    known = totals.timely_response_count + totals.untimely_response_count
    if not known or totals.known_response_count != known or totals.timely_response_rate != totals.timely_response_count / known:
        raise ValueError("Invalid response denominator")
    for dimension, rows in data.distributions.items():
        categories = {row.category for row in rows}
        if len(categories) != len(rows) or not categories <= CATEGORIES[dimension]:
            raise ValueError("Unexpected disclosure categories")
        if sum(row.complaint_count for row in rows) != totals.complaint_count or any(
            row.complaint_count < MIN_COUNT or row.complaint_share != row.complaint_count / totals.complaint_count for row in rows
        ):
            raise ValueError("Sparse or inconsistent distribution")
    quality = data.quality
    if (quality.source_row_count != totals.complaint_count
            or quality.distinct_complaint_id_count != totals.complaint_count
            or any(getattr(quality, field) != getattr(totals, field) for field in COUNT_FIELDS[1:])
            or any(value != 0 and value < MIN_COUNT
                   for value in quality.model_dump(exclude={"observed_receipt_day_count"}).values()
                   if isinstance(value, int))
            or quality.missing_state_count != sum(row.complaint_count for row in data.distributions[Dimension.state]
                                                  if row.category == "MISSING")
            or quality.missing_submission_channel_count != sum(
                row.complaint_count for row in data.distributions[Dimension.submission_channel] if row.category is None)):
        raise ValueError("Inconsistent quality metrics")


class PublicAnalytics:
    """Expose only precomputed, full-window results."""

    def __init__(self, data):
        self.data = data

    def kpis(self, scope):
        return self.data.totals

    def trends(self, scope, grain):
        return self.data.months

    def distributions(self, scope, dimension):
        return self.data.distributions[dimension]

    def quality(self, scope):
        return self.data.quality

    def close(self):
        pass


def open_public(manifest_path):
    path = manifest_path.with_name(ARTIFACT)
    with manifest_path.open("rb") as stream:
        manifest = json.loads(stream.read(MAX_BYTES + 1))
    with path.open("rb") as stream:
        content = stream.read(MAX_BYTES + 1)
    if (len(content) > MAX_BYTES or manifest.get("profile") != PROFILE
            or manifest.get("snapshot_sha256") != SNAPSHOT_SHA256
            or manifest.get("sha256") != hashlib.sha256(content).hexdigest()):
        raise ValueError("Unexpected public release provenance or checksum")
    result = Release.model_validate_json(content)
    if result.model_dump(mode="json") != json.loads(content):
        raise ValueError("Unexpected fields or values in public release")
    check_release(result)
    service = PublicAnalytics(result)
    Analytics.verify_baseline(service)
    return service


def fixed_scope(scope: Scope):
    return (scope.start_date == START and scope.end_date == END
            and all(getattr(scope, field) is None for field in ("product", "state", "submission_channel"))
            and getattr(scope, "grain", Grain.monthly) == Grain.monthly)


def export(snapshot, output):
    if output.exists():
        raise FileExistsError("Choose a new aggregate output directory")
    native = Analytics.open(snapshot)
    scope = Scope()
    try:
        totals = native.kpis(scope)
        raw = {dimension: native.distributions(scope, dimension) for dimension in Dimension}
        geo = {}
        for row in raw[Dimension.state]:
            region = REGION_BY_STATE.get(row.category, OTHER) if row.category else "MISSING"
            geo[region] = geo.get(region, 0) + row.complaint_count
        raw[Dimension.state] = [Distribution(category=region, complaint_count=count,
                                             complaint_share=count / totals.complaint_count)
                                for region, count in sorted(geo.items(), key=lambda item: (-item[1], item[0]))]
        data = Release(totals=totals, months=native.trends(scope, Grain.monthly),
                       distributions=raw, quality=native.quality(scope))
        check_release(data)
    finally:
        native.close()
    content = (data.model_dump_json(indent=2) + "\n").encode()
    manifest = {"profile": PROFILE, "snapshot_sha256": SNAPSHOT_SHA256,
                "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        release = Path(staging) / "release"
        release.mkdir()
        (release / ARTIFACT).write_bytes(content)
        (release / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        open_public(release / "manifest.json")
        release.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.snapshot, args.output), indent=2))


if __name__ == "__main__":
    main()
