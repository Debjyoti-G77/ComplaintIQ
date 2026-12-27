"""Build local, chronological CFPB text-classification datasets."""

import argparse
import hashlib
import json
import math
import statistics
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from .archive import open_archive
from .archive_profile import FIELDS, verified_provenance
from .normalize import Complaint

FEATURE = "complaint_what_happened"
TARGET = "product"
SPLITS = ("train", "validation", "test")
MIN_SUPPORT = {"train": 500, "validation": 100, "test": 100}


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def narrative_key(text: str) -> bytes:
    canonical = normalize_text(normalize_text(text).casefold())
    return hashlib.sha256(canonical.encode("utf-8")).digest()


@dataclass(frozen=True)
class Source:
    split: str
    path: Path
    provenance: dict

    @property
    def dates(self) -> tuple[str, str]:
        return self.provenance["archive_coverage_start"], self.provenance["archive_coverage_end"]


@dataclass(frozen=True)
class Example:
    source: Source
    row_number: int
    record: Complaint
    key: bytes

    @property
    def label(self) -> str:
        return cast(str, self.record[TARGET])

    @property
    def complaint_id(self) -> str:
        return cast(str, self.record["complaint_id"])

    @property
    def date_received(self) -> str:
        return cast(str, self.record["date_received"])


def validate_windows(windows: list[tuple[str, str]]) -> None:
    if len(windows) != len(SPLITS):
        raise ValueError("Provide one date window for each of train, validation, and test")
    previous_end = None
    for start_value, end_value in windows:
        start, end = date.fromisoformat(start_value), date.fromisoformat(end_value)
        if start > end or (previous_end is not None and start <= previous_end):
            raise ValueError("Train, validation, and test windows must be chronological and disjoint")
        previous_end = end


def scan_source(source: Source) -> tuple[dict, list[Example]]:
    """Profile all rows through EOF and collect eligible narrative candidates."""
    missing = Counter(dict.fromkeys(FIELDS, 0))
    invalid = Counter()
    products = Counter()
    narrative_products = Counter()
    eligibility = Counter()
    days = Counter()
    narrative_days = Counter()
    issues = Counter()
    narrative_issues = Counter()
    source_ids = set()
    repeated_source_rows = 0
    lengths = []
    examples = []
    valid_rows = invalid_rows = 0
    start, end = source.dates

    def report_invalid(_row_number: int, reason: str) -> None:
        nonlocal invalid_rows
        invalid_rows += 1
        invalid[reason] += 1

    with open_archive(source.path, on_invalid_record=report_invalid) as archive:
        for record in archive.records:
            valid_rows += 1
            for field, value in record.items():
                if value is None:
                    missing[field] += 1
            identifier = cast(str, record["complaint_id"])
            day = cast(str, record["date_received"])
            product, issue, narrative = record[TARGET], record["issue"], record[FEATURE]
            if identifier in source_ids:
                repeated_source_rows += 1
            source_ids.add(identifier)
            days[day] += 1
            if product is not None:
                products[product] += 1
            if issue is not None:
                issues[issue] += 1
            if narrative is not None:
                lengths.append(len(narrative))
                narrative_days[day] += 1
                if issue is not None:
                    narrative_issues[issue] += 1
                if product is not None:
                    narrative_products[product] += 1

            if not start <= day <= end:
                eligibility["outside_source_window"] += 1
                continue
            if narrative is None:
                eligibility["missing_narrative"] += 1
                continue
            if product is None:
                eligibility["missing_product"] += 1
                continue
            text = normalize_text(narrative)
            if not any(character.isalnum() for character in text):
                eligibility["unusable_narrative"] += 1
                continue
            record[FEATURE] = text
            example = Example(source, valid_rows + invalid_rows, record, narrative_key(text))
            examples.append(example)

        profile = {
            "archive": source.path.name,
            "provenance": source.provenance,
            "member": archive.member_name,
            "uncompressed_bytes": archive.uncompressed_bytes,
            "csv_headers": archive.headers,
            "records_scanned": valid_rows + invalid_rows,
            "valid_rows": valid_rows,
            "invalid_rows": invalid_rows,
            "invalid_row_reasons": dict(invalid),
            "with_narrative": len(lengths),
            "without_narrative": valid_rows - len(lengths),
            "unique_products": len(products),
            "unique_issues": len(issues),
            "product_counts": dict(products),
            "product_counts_with_narrative": dict(narrative_products),
            "issue_counts": dict(issues),
            "issue_counts_with_narrative": dict(narrative_issues),
            "receipt_date_counts": {
                day: {"complaints": count, "with_narrative": narrative_days[day]}
                for day, count in days.items()
            },
            "missing_values": dict(missing),
            "duplicate_id_rows_in_source": repeated_source_rows,
            "first_date_received": min(days, default=None),
            "last_date_received": max(days, default=None),
            "observed_days": len(days),
            "records_outside_source_window": sum(n for day, n in days.items() if not start <= day <= end),
            "candidate_count": len(examples),
            "eligibility_exclusions": dict(eligibility),
        }
    if lengths:
        lengths.sort()
        profile["narrative_length_characters"] = {
            "min": lengths[0],
            "mean": round(statistics.mean(lengths), 2),
            "median": statistics.median(lengths),
            "p95": lengths[math.ceil(.95 * len(lengths)) - 1],
            "max": lengths[-1],
        }
    else:
        profile["narrative_length_characters"] = None
    return profile, examples


def compare_taxonomy(products_by_split: dict[str, set[str]]) -> dict:
    observed = set().union(*products_by_split.values())
    shared = set.intersection(*products_by_split.values()) if products_by_split else set()
    return {
        "label_policy": "Exact source product labels; no taxonomy mappings",
        "label_provenance": "Original product categories selected by consumers",
        "union": sorted(observed),
        "shared_across_periods": sorted(shared),
        "missing_by_split": {
            split: sorted(observed - labels) for split, labels in products_by_split.items()
        },
    }


def _conflict_summary(groups: dict) -> list[dict]:
    by_labels = Counter(tuple(sorted(labels)) for labels in groups.values())
    return [{"labels": labels, "groups": count} for labels, count in sorted(by_labels.items())]


def deduplicate(examples: list[Example]) -> tuple[dict[str, list[Example]], dict, dict]:
    labels_by_id = defaultdict(set)
    labels_by_narrative = defaultdict(set)
    for example in examples:
        labels_by_id[example.complaint_id].add(example.label)
        labels_by_narrative[example.key].add(example.label)
    conflicting_ids = {key: labels for key, labels in labels_by_id.items() if len(labels) > 1}
    conflicting_narratives = {
        key: labels for key, labels in labels_by_narrative.items() if len(labels) > 1
    }
    conflicts = {
        "complaint_id_groups": len(conflicting_ids),
        "complaint_id_label_sets": _conflict_summary(conflicting_ids),
        "narrative_groups": len(conflicting_narratives),
        "narrative_label_sets": _conflict_summary(conflicting_narratives),
    }
    counts = {split: Counter() for split in SPLITS}
    kept = {split: [] for split in SPLITS}
    seen_ids = set()
    seen_texts = set()
    for example in sorted(examples, key=lambda row: (
        row.date_received, row.complaint_id, row.row_number
    )):
        split = example.source.split
        identifier, key = example.complaint_id, example.key
        id_conflict, text_conflict = identifier in conflicting_ids, key in conflicting_narratives
        if id_conflict or text_conflict:
            reason = "conflicting_id_and_text" if id_conflict and text_conflict else (
                "conflicting_id" if id_conflict else "conflicting_text"
            )
            counts[split][reason] += 1
            continue
        if identifier in seen_ids:
            counts[split]["duplicate_id"] += 1
        elif key in seen_texts:
            counts[split]["duplicate_narrative"] += 1
        else:
            kept[split].append(example)
            counts[split]["kept_before_scope"] += 1
        # Record aliases even when a duplicate row was dropped.
        seen_ids.add(identifier)
        seen_texts.add(key)
    return kept, {split: dict(counts[split]) for split in SPLITS}, conflicts


def select_scope(kept: dict[str, list[Example]]) -> tuple[set[str], dict, dict]:
    counts = {split: Counter(row.label for row in kept[split]) for split in SPLITS}
    labels = set().union(*(counter.keys() for counter in counts.values()))
    support = {label: {split: counts[split][label] for split in SPLITS} for label in sorted(labels)}
    excluded = {
        label: [split for split in SPLITS if support[label][split] < MIN_SUPPORT[split]]
        for label in support
    }
    excluded = {label: splits for label, splits in excluded.items() if splits}
    return labels - excluded.keys(), support, excluded


def verify_leakage(rows: dict[str, list[Example]]) -> dict:
    ids_by_split = {}
    keys_by_split = {}
    for split, examples in rows.items():
        ids_by_split[split] = {item.complaint_id for item in examples}
        keys_by_split[split] = {item.key for item in examples}
        if len(ids_by_split[split]) != len(examples) or len(keys_by_split[split]) != len(examples):
            raise ValueError(f"Duplicate ID or normalized narrative within {split}")
        if any(not item.source.dates[0] <= item.date_received <= item.source.dates[1]
               or item.source.split != split for item in examples):
            raise ValueError(f"Source split or receipt date mismatch in {split}")
    overlaps = {}
    for index, left in enumerate(SPLITS):
        for right in SPLITS[index + 1:]:
            overlap = {
                "complaint_ids": len(ids_by_split[left] & ids_by_split[right]),
                "normalized_narratives": len(keys_by_split[left] & keys_by_split[right]),
            }
            if any(overlap.values()):
                raise ValueError(f"Leakage across {left} and {right}")
            overlaps[f"{left}/{right}"] = overlap
    return {"within_split_duplicates": 0, "cross_split_overlaps": overlaps}


def _write_json(path: Path, report: dict) -> None:
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_split(directory: Path, split: str, rows: list[Example]) -> None:
    with (directory / f"{split}.ndjson").open("w", encoding="utf-8", newline="\n") as data, (
        directory / f"{split}.metadata.ndjson"
    ).open("w", encoding="utf-8", newline="\n") as metadata:
        for index, example in enumerate(rows):
            record = example.record
            data.write(json.dumps({FEATURE: record[FEATURE], TARGET: example.label},
                                  ensure_ascii=False) + "\n")
            metadata.write(json.dumps({
                "example_index": index,
                "source_archive": example.source.path.name,
                "source_row": example.row_number,
                **{field: value for field, value in record.items() if field != FEATURE},
            }, ensure_ascii=False) + "\n")


def prepare_dataset(paths: list[Path], output: Path, *, all_products: bool = False) -> dict:
    if len(paths) != len(SPLITS):
        raise ValueError("Provide one archive for each split")
    if output.exists():
        raise ValueError("Choose a new output directory")
    sources = [Source(split, path, verified_provenance(path)) for split, path in zip(SPLITS, paths)]
    validate_windows([source.dates for source in sources])
    profiles, candidates = {}, []
    for source in sources:
        profile, examples = scan_source(source)
        profiles[source.split] = profile
        candidates.extend(examples)
    taxonomy = compare_taxonomy({split: set(profile["product_counts"])
                                 for split, profile in profiles.items()})
    kept, removals, conflicts = deduplicate(candidates)
    scope, support, excluded = select_scope(kept)
    # Include structured-only products in the exclusion report.
    for label in set(taxonomy["union"]) - support.keys():
        support[label] = dict.fromkeys(SPLITS, 0)
        excluded[label] = list(SPLITS)
    if all_products:
        unrepresented = [label for label, counts in support.items() if not all(counts.values())]
        if unrepresented:
            raise ValueError(
                "All-product scope requires eligible examples for each product in each split: "
                + ", ".join(sorted(unrepresented))
            )
        scope = set(support)
    if len(scope) < 2:
        raise ValueError("Fewer than two labels meet the split support thresholds")
    final = {split: [row for row in kept[split] if row.label in scope] for split in SPLITS}
    leakage = verify_leakage(final)
    for split in SPLITS:
        removals[split]["excluded_by_scope"] = len(kept[split]) - len(final[split])

    manifest = {
        "dataset_schema": "complaintiq.narrative_product.v1",
        "feature": FEATURE,
        "target": TARGET,
        "sources": profiles,
        "preprocessing": {
            "text": "Unicode NFKC and collapse whitespace; preserve case in model text",
            "narrative_identity": "NFKC and collapsed whitespace after casefold; SHA-256 UTF-8",
            "invalid_records": "Skip and count invalid data rows, missing labels or text, "
                               "text without letters or numbers, and dates outside the source window",
            "deduplication": "Quarantine eligible rows with conflicting labels by ID or text, then "
                             "keep the earliest row by receipt date, ID and source row, reserving aliases",
            "evaluation": "Retain all eligible rows for modeled classes; no resampling",
            "metadata_join": "Zero-based example_index matches the split NDJSON row order",
        },
        "taxonomy": taxonomy,
        "minimum_support": MIN_SUPPORT,
        "modeled_products": sorted(scope),
        "excluded_products_and_below_threshold_splits": {} if all_products else excluded,
        "support_after_dedup_before_scope": support,
        "deduplication": removals,
        "leakage_checks": leakage,
        "splits": {
            split: {
                "date_start": source.dates[0],
                "date_end": source.dates[1],
                "rows": len(final[split]),
                "class_counts": dict(Counter(row.label for row in final[split])),
                "model_file": f"{split}.ndjson",
                "metadata_file": f"{split}.metadata.ndjson",
            } for split, source in zip(SPLITS, sources)
        },
    }
    if all_products:
        manifest["scope_policy"] = "All observed products with support in every split"
        manifest["below_planning_support_by_product"] = excluded
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".complaintiq-", dir=output.parent) as temporary:
        staging = Path(temporary) / "dataset"
        staging.mkdir()
        for split in SPLITS:
            _write_split(staging, split, final[split])
        _write_json(staging / "label-conflicts.json", conflicts)
        manifest["output_sha256"] = {
            path.name: _file_sha256(path) for path in sorted(staging.iterdir())
        }
        _write_json(staging / "split-manifest.json", manifest)
        staging.rename(output)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare local chronological CFPB datasets.")
    for split in SPLITS:
        parser.add_argument(f"--{split}", type=Path, required=True, help="Local archive ZIP")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--all-products", action="store_true",
                        help="Keep every source product represented in all three splits.")
    args = parser.parse_args()
    try:
        manifest = prepare_dataset([args.train, args.validation, args.test], args.output,
                                   all_products=args.all_products)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Dataset preparation failed: {error}\n")
    print(json.dumps({
        "modeled_products": len(manifest["modeled_products"]),
        "split_rows": {split: result["rows"] for split, result in manifest["splits"].items()},
        "leakage_checks": manifest["leakage_checks"],
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
