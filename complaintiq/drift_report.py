"""Compare verified historical cohorts using the frozen logistic policy."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from threadpoolctl import threadpool_limits

from .api import POLICY_SHA256, open_model
from .dataset import normalize_text
from .final_benchmark import read_period
from .inference import decisions, file_hash
from .monitoring import CONFIDENCE_BINS, confidence_bin, distribution, rate_shift
from .serving_analytics import Analytics, Dimension, Scope

SNAPSHOT = Path("data/sandbox/cfpb-2026-05-to-07-v1/manifest.json")
DATASET = Path("data/processed/cfpb-2026-05-to-07-v2-all11")
BUNDLE = Path("output/final-benchmark-v2")


def metadata_window(analytics, start, end):
    scope = Scope(start_date=start, end_date=end)
    products = {row.category: row.complaint_count for row in analytics.distributions(scope, Dimension.product)}
    daily = []
    while start < end:
        tomorrow = start + timedelta(days=1)
        daily.append(analytics.quality(Scope(start_date=start, end_date=tomorrow)))
        start = tomorrow
    return products, daily


def narrative_window(candidate, dataset, manifest, split, *, since=""):
    texts, labels, dates = read_period(dataset, manifest, split)
    records = [(normalize_text(text), label, str(day)) for text, label, day in zip(texts, labels, dates) if day >= since]
    bins = {f"{edge:.1f}": 0 for edge in CONFIDENCE_BINS[:-1]} | {"missing": 0}
    aggregates = {"reference_labels": Counter(label for _, label, _ in records), "predictions": Counter(),
                  "confidence": Counter(bins)}
    daily = defaultdict(Counter)
    with threadpool_limits(limits=1):
        for offset in range(0, len(records), 512):
            batch = records[offset:offset + 512]
            usable = [(text, label, day) for text, label, day in batch if text]
            for text, _label, day in batch:
                daily[day]["n"] += 1
                daily[day]["blank"] += not text
                if not text:
                    daily[day]["review"] += 1
                    aggregates["confidence"]["missing"] += 1
            if not usable:
                continue
            scores = candidate.score([row[0] for row in usable]).astype(float)
            predictions = decisions(scores, candidate.labels, candidate.entry["temperature"], candidate.entry["threshold"],
                                    candidate.entry["version"])
            for (_, _label, day), result in zip(usable, predictions):
                aggregates["predictions"][result["predicted_category"]] += 1
                aggregates["confidence"][confidence_bin(result["calibrated_confidence"])] += 1
                daily[day]["review"] += result["human_review"]
    return aggregates, daily


def recommendations(signals):
    actions = {"warning": "Investigate source mix, missing values and cohort support. Review recent labeled examples before changing policy.",
               "watch": "Collect the next comparable window and check for persistence.",
               "insufficient": "Accumulate more observations and receipt days before comparing.",
               "ok": "Continue monitoring at the current cadence."}
    return {name: actions[value["status"]] for name, value in signals.items()}


def historical_report(snapshot, dataset, bundle):
    june, july, august = date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1)
    analytics = Analytics.open(snapshot)
    try:
        reference_products, reference_meta = metadata_window(analytics, june, july)
        current_products, current_meta = metadata_window(analytics, july, august)
    finally:
        analytics.close()
    path = dataset / "split-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    frozen = json.loads((bundle / "frozen.json").read_text(encoding="utf-8"))
    if file_hash(path) != frozen["dataset_sha256"]:
        raise ValueError("Unverified monitoring dataset")
    candidate = open_model(bundle)
    baseline, baseline_days = narrative_window(candidate, dataset, manifest, "validation", since="2026-06-16")
    current, current_days = narrative_window(candidate, dataset, manifest, "test")
    signals = {"metadata_product": distribution(reference_products, current_products)}
    for field in ("missing_state_count", "missing_submission_channel_count", "unknown_response_count"):
        signals[f"metadata_{field}"] = rate_shift(*[[(getattr(row, field), row.source_row_count) for row in days]
                                                      for days in (reference_meta, current_meta)], effect=.001)
    for key in ("reference_labels", "predictions", "confidence"):
        signals[f"narrative_{key}"] = distribution(dict(baseline[key]), dict(current[key]))
    for field, threshold in (("blank", .01), ("review", .03)):
        signals[f"narrative_{field}"] = rate_shift(*[[(row[field], row["n"]) for row in days.values()]
                                                      for days in (baseline_days, current_days)], effect=threshold,
                                                      increase_only=True)
    original = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    if original["policy_sha256"] != POLICY_SHA256 or original["holdout_rows"] != sum(current["reference_labels"].values()):
        raise ValueError("Frozen benchmark does not match these monitoring cohorts")
    return {"kind": "observed_historical", "metadata_windows": ["June 2026", "July 2026"],
            "narrative_windows": ["June 16–30, 2026", "July 2026"], "dataset_sha256": file_hash(path),
            "snapshot_sha256": json.loads(snapshot.read_text(encoding="utf-8"))["full_snapshot"]["sha256"],
            "model_version": candidate.entry["version"], "policy_sha256": POLICY_SHA256, "signals": signals,
            "recommended_actions": recommendations(signals),
            "frozen_labeled_july_reference": {"metrics": original["models"]["logistic"]["metrics"],
                                              "review_policy": original["models"]["logistic"]["july_abstention"]}}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, ensure_ascii=False, allow_nan=False)
        file.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--bundle", type=Path, default=BUNDLE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path to preserve earlier reports")
    write_report(args.output, historical_report(args.snapshot, args.dataset, args.bundle))
    print(f"Wrote aggregate historical report to {args.output}")


if __name__ == "__main__":
    main()
