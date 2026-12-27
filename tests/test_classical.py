import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import url2pathname

HAS_ML = all(importlib.util.find_spec(name) is not None for name in ("sklearn", "mlflow"))
if HAS_ML:
    from joblib import load
    from complaintiq.classical import candidates, evaluate, load_benchmark
    from complaintiq.dataset import FEATURE, TARGET


@unittest.skipUnless(HAS_ML, "Install requirements-ml to run classical model tests")
class ClassicalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.dataset = self.root / "synthetic"
        self.dataset.mkdir()
        self.train = [
            ("card purchase statement", "Card"), ("card payment statement", "Card"),
            ("card purchase payment", "Card"), ("loan repayment mortgage", "Loan"),
            ("loan payment mortgage", "Loan"), ("loan repayment servicer", "Loan"),
        ]
        self.validation = [
            ("card statement heldouttoken", "Card"), ("loan mortgage unseenword", "Loan"),
        ]
        self.write_dataset()

    def write_dataset(self):
        manifest = {
            "dataset_schema": "complaintiq.narrative_product.v1", "feature": FEATURE,
            "target": TARGET, "modeled_products": ["Card", "Loan"], "splits": {},
            "output_sha256": {},
        }
        for split, rows, month, end in (
            ("train", self.train, "05", "31"), ("validation", self.validation, "06", "30")
        ):
            name = f"{split}.ndjson"
            data = "".join(json.dumps({FEATURE: text, TARGET: label}) + "\n"
                           for text, label in rows).encode()
            (self.dataset / name).write_bytes(data)
            manifest["splits"][split] = {
                "date_start": f"2026-{month}-01", "date_end": f"2026-{month}-{end}",
                "class_counts": dict(Counter(label for _, label in rows)), "rows": len(rows),
            }
            manifest["output_sha256"][name] = hashlib.sha256(data).hexdigest()
        (self.dataset / "split-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_vectorizer_is_fit_on_training_only(self):
        data = load_benchmark(self.dataset)
        model = dict(candidates(42))["logistic-ordinary"]
        model.fit(data.train_text, data.train_targets)
        model.predict(data.validation_text)
        vocabulary = model["tfidf"].vocabulary_
        self.assertIn("card", vocabulary)
        self.assertNotIn("heldouttoken", vocabulary)
        self.assertNotIn("unseenword", vocabulary)
        self.assertTrue(model["tfidf"].sublinear_tf)
        self.assertEqual(model["tfidf"].ngram_range, (1, 2))

    def test_evaluation_reports_order_and_zero_recall(self):
        outcome = evaluate(["Card", "Card", "Loan"], ["Card", "Card", "Card"], ["Card", "Loan"])
        self.assertEqual(outcome["confusion_matrix"]["counts"], [[2, 0], [1, 0]])
        self.assertEqual(outcome["per_class"]["Loan"]["recall"], 0)
        self.assertEqual(outcome["metrics"]["balanced_accuracy"], 0.5)
        self.assertAlmostEqual(outcome["metrics"]["macro_f1"], 0.4)

    def test_loader_rejects_metadata_in_model_rows(self):
        path = self.dataset / "validation.ndjson"
        path.write_text(json.dumps({FEATURE: "test sample", TARGET: "Loan", "company": "Hidden"})
                        + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "expected only a narrative and known product"):
            load_benchmark(self.dataset)

    def test_loader_rejects_changed_hash_and_wrong_validation_dates(self):
        path = self.dataset / "validation.ndjson"
        path.write_text(path.read_text(encoding="utf-8").replace("heldouttoken", "changedtoken"),
                        encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "checksum or class counts"):
            load_benchmark(self.dataset)
        self.write_dataset()
        path = self.dataset / "split-manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["splits"]["validation"]["date_start"] = "2026-07-01"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "May training and June validation"):
            load_benchmark(self.dataset)

    def test_real_tracking_and_model_round_trip_never_require_test_file(self):
        output, tracking = self.root / "results", self.root / "tracking"
        execution = subprocess.run([
            sys.executable, "-B", "-m", "complaintiq.classical", "--dataset", str(self.dataset),
            "--output", str(output), "--tracking", str(tracking),
        ], capture_output=True, text=True, timeout=90)
        self.assertEqual(execution.returncode, 0, execution.stderr)
        result = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
        self.assertEqual(len(result["candidates"]), 5)
        self.assertFalse((self.dataset / "test.ndjson").exists())
        best = load(output / "best-model.joblib")
        data = load_benchmark(self.dataset)
        saved = next(item for item in result["candidates"] if item["candidate"] == result["selected"])
        self.assertEqual(
            saved["per_class"], evaluate(data.validation_targets,
                                         best.predict(data.validation_text), data.labels)["per_class"]
        )
        with closing(sqlite3.connect(tracking / "tracking.sqlite")) as database:
            status, artifact_uri = database.execute(
                "SELECT status, artifact_uri FROM runs WHERE run_uuid = ?",
                (result["selected_run_id"],),
            ).fetchone()
            (tag,) = database.execute(
                "SELECT value FROM tags WHERE run_uuid = ? AND key = 'complaintiq.selected'",
                (result["selected_run_id"],),
            ).fetchone()
        self.assertEqual(status, "FINISHED")
        self.assertEqual(tag, "true")
        parts = urlsplit(artifact_uri)
        self.assertEqual(parts.scheme, "file")
        self.assertEqual({file.name for file in Path(url2pathname(parts.path)).iterdir()},
                         {"model.joblib", "evaluation.json", "configuration.json",
                          "confusion-matrix.csv"})
