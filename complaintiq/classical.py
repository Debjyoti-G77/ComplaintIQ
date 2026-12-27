"""Train and track classical text classifiers using May and June only."""

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import warnings
from collections import Counter
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from joblib import dump
from sklearn.dummy import DummyClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score,
    precision_recall_fscore_support,
)
from sklearn.pipeline import Pipeline
from sklearn.svm import LinearSVC
from threadpoolctl import threadpool_limits

from .dataset import FEATURE, TARGET

EXPERIMENT = "ComplaintIQ Classical NLP"
FIT_THREADS = 1
LATENCY_SAMPLES = 128
LATENCY_WARMUP = 8


@dataclass(frozen=True)
class BenchmarkData:
    labels: list[str]
    train_text: list[str]
    train_targets: list[str]
    validation_text: list[str]
    validation_targets: list[str]
    identity: dict


def _read_split(path: Path, expected_hash: str, counts: dict) -> tuple[list[str], list[str]]:
    digest = hashlib.sha256()
    texts, targets = [], []
    with path.open("rb") as stream:
        for number, line in enumerate(stream, start=1):
            digest.update(line)
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                raise ValueError(f"{path.name}, line {number}: invalid NDJSON") from None
            if (
                not isinstance(row, dict) or set(row) != {FEATURE, TARGET}
                or not isinstance(row[FEATURE], str) or not row[FEATURE].strip()
                or not isinstance(row[TARGET], str) or row[TARGET] not in counts
            ):
                raise ValueError(f"{path.name}, line {number}: expected only a narrative and known product")
            texts.append(row[FEATURE])
            targets.append(row[TARGET])
    if digest.hexdigest() != expected_hash or Counter(targets) != counts:
        raise ValueError(f"{path.name}: checksum or class counts differ from the manifest")
    return texts, targets


def load_benchmark(dataset: Path) -> BenchmarkData:
    """Verify and load the two fixed input files. No July artifact is opened."""
    manifest_bytes = (dataset / "split-manifest.json").read_bytes()
    try:
        manifest = json.loads(manifest_bytes)
        labels = sorted(manifest["modeled_products"])
        if (
            manifest["dataset_schema"] != "complaintiq.narrative_product.v1"
            or manifest["feature"] != FEATURE or manifest["target"] != TARGET
            or len(labels) < 2 or len(set(labels)) != len(labels)
        ):
            raise ValueError
        splits = {}
        for split, window in (
            ("train", ("2026-05-01", "2026-05-31")),
            ("validation", ("2026-06-01", "2026-06-30")),
        ):
            declared = manifest["splits"][split]
            counts = declared["class_counts"]
            if (
                (declared["date_start"], declared["date_end"]) != window
                or set(counts) != set(labels)
                or any(type(n) is not int or n <= 0 for n in counts.values())
                or sum(counts.values()) != declared["rows"]
            ):
                raise ValueError
            splits[split] = {
                "date_start": window[0], "date_end": window[1], "class_counts": counts,
                "sha256": manifest["output_sha256"][f"{split}.ndjson"],
            }
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("Manifest must define valid May training and June validation splits") from None
    loaded = {
        split: _read_split(dataset / f"{split}.ndjson", info["sha256"], info["class_counts"])
        for split, info in splits.items()
    }
    return BenchmarkData(labels, *loaded["train"], *loaded["validation"], {
        "dataset_version": dataset.resolve().name,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "splits_used": splits,
    })


def candidates(seed: int) -> list[tuple[str, Pipeline]]:
    configurations = [("dummy-majority", Pipeline([("classifier", DummyClassifier(
        strategy="most_frequent", random_state=seed
    ))]))]
    for weight, suffix in ((None, "ordinary"), ("balanced", "balanced")):
        for name, classifier in (
            ("logistic", LogisticRegression(
                C=4.0, solver="lbfgs", max_iter=1000, class_weight=weight, random_state=seed
            )),
            ("linear-svm", LinearSVC(
                C=1.0, dual="auto", max_iter=5000, class_weight=weight, random_state=seed
            )),
        ):
            configurations.append((f"{name}-{suffix}", Pipeline([
                ("tfidf", TfidfVectorizer(
                    ngram_range=(1, 2), min_df=2, max_features=75_000, sublinear_tf=True
                )),
                ("classifier", classifier),
            ])))
    return configurations


def evaluate(targets: list[str], predicted, labels: list[str]) -> dict:
    precision, recall, f1, support = precision_recall_fscore_support(
        targets, predicted, labels=labels, zero_division=0
    )
    matrix = confusion_matrix(targets, predicted, labels=labels).tolist()
    confusions = sorted(
        ((n, labels[i], labels[j]) for i, row in enumerate(matrix)
         for j, n in enumerate(row) if i != j and n),
        key=lambda item: (-item[0], item[1], item[2]),
    )
    return {
        "metrics": {
            "macro_f1": f1_score(targets, predicted, labels=labels, average="macro", zero_division=0),
            "accuracy": accuracy_score(targets, predicted),
            "balanced_accuracy": balanced_accuracy_score(targets, predicted),
            "weighted_f1": f1_score(targets, predicted, labels=labels, average="weighted",
                                    zero_division=0),
        },
        "per_class": {
            label: {"precision": float(p), "recall": float(r), "f1": float(f), "support": int(n)}
            for label, p, r, f, n in zip(labels, precision, recall, f1, support)
        },
        "confusion_matrix": {"labels": labels, "counts": matrix},
        "largest_off_diagonal": [
            {"actual": actual, "predicted": predicted_label, "count": count}
            for count, actual, predicted_label in confusions[:10]
        ],
    }


def _latency(model: Pipeline, texts: list[str], indices: list[int]) -> dict:
    for index in indices[:LATENCY_WARMUP]:
        model.predict([texts[index]])
    milliseconds = []
    for index in indices:
        sample = [texts[index]]
        start = perf_counter()
        model.predict(sample)
        milliseconds.append((perf_counter() - start) * 1000)
    return {
        "inference_median_ms": statistics.median(milliseconds),
        "inference_p95_ms": sorted(milliseconds)[math.ceil(len(milliseconds) * .95) - 1],
    }


def _json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _measure(model: Pipeline, data: BenchmarkData, indices: list[int]) -> dict:
    with threadpool_limits(limits=FIT_THREADS), warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        start = perf_counter()
        model.fit(data.train_text, data.train_targets)
        elapsed = perf_counter() - start
        result = evaluate(data.validation_targets, model.predict(data.validation_text), data.labels)
        result["metrics"].update(_latency(model, data.validation_text, indices))
    result["metrics"]["training_seconds"] = elapsed
    return result


def _record_candidate(client, experiment_id: str, config: dict, model: Pipeline,
                      data: BenchmarkData, indices: list[int], artifacts: Path) -> dict:
    name = config["candidate"]
    run_id = client.create_run(experiment_id, run_name=name).info.run_id
    try:
        params = {"dataset_version": data.identity["dataset_version"],
                  "manifest_sha256": data.identity["manifest_sha256"], "seed": config["seed"],
                  "model_type": config["model_type"],
                  "validation_policy": "June only", "native_threads": FIT_THREADS,
                  **{f"{split}_sha256": info["sha256"]
                     for split, info in data.identity["splits_used"].items()}}
        params.update(config["hyperparameters"])
        for key, value in params.items():
            client.log_param(run_id, key, value)
        report = _measure(model, data, indices)
        report.update(candidate=name, run_id=run_id)
        _json(artifacts / "evaluation.json", report)
        _json(artifacts / "configuration.json", config)
        with (artifacts / "confusion-matrix.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            matrix = report["confusion_matrix"]
            writer.writerow(["actual / predicted", *matrix["labels"]])
            for label, counts in zip(matrix["labels"], matrix["counts"]):
                writer.writerow([label, *counts])
        dump(model, artifacts / "model.joblib", compress=3)
        for metric, value in report["metrics"].items():
            client.log_metric(run_id, f"validation_{metric}" if metric != "training_seconds" else metric,
                              value)
        client.log_artifacts(run_id, str(artifacts))
    except BaseException:
        client.set_terminated(run_id, status="FAILED")
        raise
    client.set_terminated(run_id, status="FINISHED")
    return report


def run_benchmark(dataset: Path, output: Path, tracking: Path, *, seed: int = 42) -> dict:
    data = load_benchmark(dataset)
    output.mkdir(parents=True)
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    from mlflow import MlflowClient
    from sqlalchemy import URL

    tracking = tracking.resolve()
    tracking.mkdir(parents=True, exist_ok=True)
    backend = str(URL.create("sqlite", database=(tracking / "tracking.sqlite").as_posix()))
    artifact_uri = (tracking / "artifacts").as_uri()
    client = MlflowClient(tracking_uri=backend, registry_uri=backend)
    experiment = client.get_experiment_by_name(EXPERIMENT)
    if experiment is not None and experiment.artifact_location != artifact_uri:
        raise ValueError("Existing experiment artifact location does not match the local artifact root")
    experiment_id = (experiment.experiment_id if experiment else
                     client.create_experiment(EXPERIMENT, artifact_location=artifact_uri))
    indices = random.Random(seed).sample(
        range(len(data.validation_text)), min(LATENCY_SAMPLES, len(data.validation_text))
    )
    common = {
        "dataset": data.identity,
        "seed": seed,
        "selection_metric": "June macro-F1; fixed candidate order breaks exact ties",
        "environment": {
            "python": platform.python_version(), "platform": platform.platform(),
            "processor": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor(),
            "logical_cpus": os.cpu_count(),
            "dependencies": {item.metadata["Name"]: item.version for item in distributions()
                             if item.metadata["Name"]},
        },
        "measurement": {
            "native_threads": FIT_THREADS, "batch_size": 1, "latency_samples": len(indices),
            "warmup_calls": min(LATENCY_WARMUP, len(indices)),
            "latency": "End-to-end Pipeline.predict on in-memory validation text; seeded sample",
            "training": "Pipeline.fit wall time, including training-only feature extraction",
        },
    }
    reports = []
    best = None
    for name, model in candidates(seed):
        with TemporaryDirectory(prefix=".candidate-", dir=output) as temporary:
            folder = Path(temporary)
            config = {**common, "candidate": name, "model_type": type(model["classifier"]).__name__,
                      "hyperparameters": {key: str(value) for key, value in model.get_params().items()
                                          if key.startswith(("tfidf__", "classifier__"))}}
            print(f"Running {name}", flush=True)
            report = _record_candidate(client, experiment_id, config, model, data, indices, folder)
            reports.append(report)
            if best is None or report["metrics"]["macro_f1"] > best["metrics"]["macro_f1"]:
                best = report
                shutil.copyfile(folder / "model.joblib", output / "best-model.joblib")
    if best is None:
        raise RuntimeError("No classical candidates completed")
    client.set_tag(best["run_id"], "complaintiq.selected", "true")
    summary = {**common, "selected": best["candidate"], "selected_run_id": best["run_id"],
               "selected_model_sha256": hashlib.sha256(
                   (output / "best-model.joblib").read_bytes()).hexdigest(),
               "experiment_id": experiment_id, "candidates": reports}
    _json(output / "benchmark.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare classical models using May and June only.")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New local results directory.")
    parser.add_argument("--tracking", type=Path, default=Path("output/mlflow"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    try:
        result = run_benchmark(args.dataset, args.output, args.tracking, seed=args.seed)
    except (OSError, ValueError, ConvergenceWarning) as error:
        parser.exit(1, f"Classical benchmark failed: {error}\n")
    print(json.dumps({"selected": result["selected"], "run_id": result["selected_run_id"],
                      "candidates": {r["candidate"]: r["metrics"] for r in result["candidates"]}},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
