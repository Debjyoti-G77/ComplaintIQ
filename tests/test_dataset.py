import csv
import hashlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from complaintiq.archive import REQUIRED_HEADERS
from complaintiq.dataset import (
    FEATURE, SPLITS, TARGET, Example, Source, compare_taxonomy, deduplicate, narrative_key,
    normalize_text, prepare_dataset, select_scope, validate_windows, verify_leakage,
)

DATES = {
    "train": ("2026-05-01", "2026-05-31"),
    "validation": ("2026-06-01", "2026-06-30"),
    "test": ("2026-07-01", "2026-07-31"),
}


def example(split, identifier, label, text, row_number=1):
    start, end = DATES[split]
    source = Source(split, Path(f"{split}.zip"), {
        "archive_coverage_start": start, "archive_coverage_end": end,
    })
    return Example(source, row_number, {
        "complaint_id": identifier, "date_received": start, TARGET: label,
        FEATURE: normalize_text(text),
    }, narrative_key(text))


class DatasetRulesTests(unittest.TestCase):
    def test_text_and_identity_normalization(self):
        self.assertEqual(normalize_text("\tＣＡＦÉ\n   Example "), "CAFÉ Example")
        self.assertEqual(narrative_key("ＣＡＦÉ\n Example"), narrative_key("cafe\u0301 example"))
        self.assertNotEqual(narrative_key("Cafe"), narrative_key("Café"))

    def test_windows_require_chronological_disjoint_ranges(self):
        windows = [DATES[split] for split in SPLITS]
        validate_windows(windows)
        with self.assertRaisesRegex(ValueError, "chronological and disjoint"):
            validate_windows(windows[::-1])
        with self.assertRaisesRegex(ValueError, "chronological and disjoint"):
            validate_windows([windows[0], ("2026-05-31", "2026-06-30"), windows[2]])

    def test_taxonomy_keeps_ambiguous_labels_separate(self):
        taxonomy = compare_taxonomy({
            "train": {"Credit reporting", "Mortgage"},
            "validation": {"Credit reporting or other reports", "Mortgage"},
            "test": {"Mortgage"},
        })
        self.assertEqual(taxonomy["shared_across_periods"], ["Mortgage"])
        self.assertEqual(taxonomy["missing_by_split"]["test"],
                         ["Credit reporting", "Credit reporting or other reports"])

    def test_global_dedup_prefers_earliest_and_reserves_aliases(self):
        initial = example("train", "10", "Credit card", "Same Complaint")
        later = [
            example("validation", "11", "Credit card", " same\tcomplaint "),
            example("test", "11", "Credit card", "Other narration"),
            example("test", "12", "Credit card", "other narration"),
            example("test", "13", "Credit card", "Unique complaint"),
        ]
        kept, counts, conflicts = deduplicate([*later, initial])
        self.assertEqual(kept, {"train": [initial], "validation": [], "test": [later[-1]]})
        self.assertEqual(counts["validation"]["duplicate_narrative"], 1)
        self.assertEqual(counts["test"]["duplicate_id"], 1)
        self.assertEqual(counts["test"]["duplicate_narrative"], 1)
        self.assertEqual(conflicts["narrative_groups"], 0)
        self.assertEqual(verify_leakage(kept)["within_split_duplicates"], 0)

    def test_conflicting_ids_and_narratives_are_reported_and_quarantined(self):
        conflicts = [
            example("train", "1", "Credit card", "First version"),
            example("validation", "1", "Mortgage", "Other version"),
            example("validation", "2", "Debt collection", "Duplicate text"),
            example("test", "3", "Credit card", "DUPLICATE TEXT"),
        ]
        kept, counts, report = deduplicate(conflicts)
        self.assertFalse(any(kept.values()))
        self.assertEqual(report["complaint_id_groups"], 1)
        self.assertEqual(report["narrative_groups"], 1)
        self.assertEqual(report["narrative_label_sets"],
                         [{"labels": ("Credit card", "Debt collection"), "groups": 1}])
        self.assertEqual(counts["validation"]["conflicting_id"], 1)
        self.assertEqual(counts["validation"]["conflicting_text"], 1)

    def test_cross_split_leakage_check_rejects_matching_normalized_text(self):
        splits = dict.fromkeys(SPLITS, [])
        splits["train"] = [example("train", "10", "Credit card", "Shared text")]
        splits["test"] = [example("test", "11", "Credit card", "shared  TEXT")]
        with self.assertRaisesRegex(ValueError, "Leakage across train and test"):
            verify_leakage(splits)

    def test_support_thresholds_exclude_low_support_labels_without_sampling(self):
        kept = {split: [example(split, "1", "Credit card", "sample")] for split in SPLITS}
        kept["train"].append(example("train", "2", "Mortgage", "a different example"))
        with patch("complaintiq.dataset.MIN_SUPPORT", dict.fromkeys(SPLITS, 1)):
            scope, support, excluded = select_scope(kept)
        self.assertEqual(scope, {"Credit card"})
        self.assertEqual(support["Credit card"], dict.fromkeys(SPLITS, 1))
        self.assertEqual(excluded, {"Mortgage": ["validation", "test"]})


class DatasetBuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def archive(self, split, rows):
        path = self.root / f"{split}.zip"
        text = io.StringIO(newline="")
        writer = csv.writer(text)
        writer.writerow(REQUIRED_HEADERS)
        writer.writerows(rows)
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("complaints.csv", text.getvalue().encode("utf-8"))
        start, end = DATES[split]
        Path(f"{path}.provenance.json").write_text(json.dumps({
            "source_url": f"https://files.consumerfinance.gov/f/documents/{path.name}",
            "archive_coverage_start": start,
            "archive_coverage_end": end,
            "downloaded_at_utc": "2026-12-20T00:00:00Z",
            "compressed_bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "source_type": "cfpb_foia_narrative_archive",
            "source_format": "zip",
            "normalized_schema": "complaintiq.complaint.v1",
        }), encoding="utf-8")
        return path

    def test_complete_build_is_deterministic_and_keeps_metadata_separate(self):
        paths = []
        for index, split in enumerate(SPLITS, start=1):
            day = DATES[split][0]
            rows = [
                (str(index * 10), day, "Credit card", "Sample issue", f"Card sample {index}"),
                (str(index * 10 + 1), day, "Mortgage", "Sample issue", f"Home sample {index}"),
            ]
            if split == "train":
                rows.extend([
                    ("bad-id", day, "Credit card", "Sample issue", "Invalid ID"),
                    ("101", "2026-04-10", "Credit card", "Sample issue", "Outside date"),
                    ("102", day, "Credit card", "Sample issue", ""),
                    ("103", day, "Student loan", "Sample issue", "Low support text"),
                    ("104", day, "Mortgage", "Sample issue", "!!!"),
                ])
            if split == "validation":
                rows.append(("105", day, "Credit card", "Sample issue", "Another card sample"))
            paths.append(self.archive(split, rows))

        output = self.root / "prepared"
        with patch("complaintiq.dataset.MIN_SUPPORT", dict.fromkeys(SPLITS, 1)):
            result = prepare_dataset(paths, output)
            repeated = prepare_dataset(paths, self.root / "repeat")
        self.assertEqual(result, repeated)
        self.assertEqual(result["modeled_products"], ["Credit card", "Mortgage"])
        self.assertEqual([result["splits"][name]["rows"] for name in SPLITS], [2, 3, 2])
        self.assertEqual(result["sources"]["train"]["records_scanned"], 7)
        self.assertEqual(result["sources"]["train"]["invalid_rows"], 1)
        self.assertEqual(result["sources"]["train"]["issue_counts"], {"Sample issue": 6})
        self.assertEqual(result["sources"]["train"]["issue_counts_with_narrative"], {"Sample issue": 5})
        self.assertEqual(result["sources"]["train"]["receipt_date_counts"]["2026-05-01"],
                         {"complaints": 5, "with_narrative": 4})
        self.assertEqual(result["sources"]["train"]["eligibility_exclusions"], {
            "outside_source_window": 1, "missing_narrative": 1, "unusable_narrative": 1,
        })
        models = [json.loads(line) for line in
                  (output / "train.ndjson").read_text(encoding="utf-8").splitlines()]
        metadata = [json.loads(line) for line in
                    (output / "train.metadata.ndjson").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(all(set(row) == {FEATURE, TARGET} for row in models))
        self.assertTrue(all(FEATURE not in row for row in metadata))
        self.assertEqual([row["example_index"] for row in metadata], [0, 1])
        for name, checksum in result["output_sha256"].items():
            self.assertEqual(hashlib.sha256((output / name).read_bytes()).hexdigest(), checksum)
        with self.assertRaisesRegex(ValueError, "new output directory"):
            prepare_dataset(paths, output)

    def test_all_product_scope_keeps_low_support_classes_with_coverage(self):
        paths = []
        for number, split in enumerate(SPLITS, start=1):
            day = DATES[split][0]
            paths.append(self.archive(split, [
                (str(number * 10), day, "Credit card", "Synthetic", f"Card text {number}"),
                (str(number * 10 + 1), day, "Mortgage", "Synthetic", f"Mortgage text {number}"),
            ]))
        result = prepare_dataset(paths, self.root / "all-products", all_products=True)
        self.assertEqual(result["modeled_products"], ["Credit card", "Mortgage"])
        self.assertEqual(result["below_planning_support_by_product"]["Mortgage"], list(SPLITS))
        self.assertEqual(result["excluded_products_and_below_threshold_splits"], {})

        paths[-1] = self.archive("test", [
            ("30", DATES["test"][0], "Credit card", "Synthetic", "Only card")
        ])
        with self.assertRaisesRegex(ValueError, "each split: Mortgage"):
            prepare_dataset(paths, self.root / "missing-product", all_products=True)
