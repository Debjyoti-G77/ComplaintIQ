"""Freeze, calibrate on June and score the untouched July holdout once."""

import argparse
import json
import os
import platform
import shutil
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import url2pathname

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import logsumexp, softmax
from threadpoolctl import threadpool_limits

from .classical import _read_split, evaluate
from .inference import Candidate, file_hash, load_candidate, review_scores


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def fit_temperature(scores, labels):
    def objective(log_temperature):
        scaled = scores / np.exp(log_temperature)
        return np.mean(logsumexp(scaled, axis=1) - scaled[np.arange(len(labels)), labels])
    result = minimize_scalar(objective, bounds=(-3, 3), method="bounded")
    if not result.success:
        raise RuntimeError("Temperature fit failed")
    return float(np.exp(result.x))


def probability_metrics(probs, labels):
    selected = probs[np.arange(len(labels)), labels]
    confidence = probs.max(axis=1)
    correct = probs.argmax(axis=1) == labels
    bins = np.minimum((15 * confidence).astype(int), 14)
    ece = sum(abs(confidence[bins == b].sum() - correct[bins == b].sum())
              for b in range(15)) / len(labels)
    return {"brier": float(np.mean((probs ** 2).sum(axis=1) - 2 * selected + 1)),
            "log_loss": float(-np.log(np.maximum(selected, np.finfo(float).tiny)).mean()),
            "ece_15": float(ece)}


def tradeoff(rank, correct, target_coverage):
    keep_count = int(np.ceil(target_coverage * len(rank)))
    threshold = float(np.partition(rank, len(rank) - keep_count)[len(rank) - keep_count])
    return {"target_coverage": target_coverage, "threshold": threshold,
            **selective_metrics(rank, correct, threshold)}


def selective_metrics(rank, correct, threshold):
    keep = rank >= threshold
    return {"coverage": float(keep.mean()), "accuracy": float(correct[keep].mean()) if keep.any() else None,
            "accepted": int(keep.sum())}


def read_period(dataset, manifest, split):
    counts = manifest["splits"][split]["class_counts"]
    name = f"{split}.ndjson"
    texts, targets = _read_split(dataset / name, manifest["output_sha256"][name], counts)
    name = f"{split}.metadata.ndjson"
    path = dataset / name
    if file_hash(path) != manifest["output_sha256"][name]:
        raise ValueError("Metadata checksum mismatch")
    dates = []
    with path.open(encoding="utf-8") as stream:
        for index, line in enumerate(stream):
            row = json.loads(line)
            if row["example_index"] != index or row["product"] != targets[index]:
                raise ValueError("Metadata does not align with the model split")
            dates.append(row["date_received"])
    if len(dates) != len(targets):
        raise ValueError("Metadata row count differs from model split")
    return texts, targets, np.array(dates)


def paired_intervals(targets, predictions, days, classes):
    """Resample entire July receipt days, identically for every model."""
    _, day_ids = np.unique(days, return_inverse=True)
    n_days = int(day_ids.max()) + 1
    rng = np.random.default_rng(42)
    weights = rng.multinomial(n_days, np.full(n_days, 1 / n_days), size=2000)
    scores = {}
    for kind, pred in predictions.items():
        daily = np.zeros((n_days, classes, classes), dtype=np.int64)
        np.add.at(daily, (day_ids, targets, pred), 1)
        matrices = np.einsum("bd,dij->bij", weights, daily)
        true_positives = matrices.diagonal(axis1=1, axis2=2)
        denom = matrices.sum(axis=1) + matrices.sum(axis=2)
        f1 = np.divide(2 * true_positives, denom, out=np.zeros_like(denom, dtype=float), where=denom > 0)
        scores[kind] = (f1.mean(axis=1), true_positives.sum(axis=1) / matrices.sum(axis=(1, 2)))
    return {
        f"{kind}_minus_logistic": {
            metric: np.quantile(values[i] - scores["logistic"][i], [.025, .975]).tolist()
            for i, metric in enumerate(("macro_f1", "accuracy"))
        } for kind, values in scores.items() if kind != "logistic"
    }


def freeze(args, client, dataset_hash, labels):
    classical = read_json(args.classical / "benchmark.json")
    transformer = read_json(args.transformer / "evaluation.json")
    config = read_json(args.transformer / "configuration.json")
    if (classical["dataset"]["manifest_sha256"] != dataset_hash
            or config["dataset"]["manifest_sha256"] != dataset_hash
            or transformer["best_epoch"] != 11 or transformer["history"][-1]["epoch"] != 14
            or transformer["stop_reason"] != "patience"):
        raise ValueError("Unexpected dataset or transformer experiment identity")
    models = {}
    copied = args.output / "models"
    copied.mkdir()
    for kind, name in (("logistic", "logistic-balanced"), ("svm", "linear-svm-balanced"),
                       ("distilbert", None)):
        if name:
            source = next(row for row in classical["candidates"] if row["candidate"] == name)
            run_id = source["run_id"]
            uri = urlsplit(client.get_run(run_id).info.artifact_uri)
            if uri.scheme != "file" or uri.netloc:
                raise ValueError("Expected local MLflow artifacts")
            artifact = Path(url2pathname(uri.path)) / "model.joblib"
            path = copied / f"{kind}.joblib"
            shutil.copyfile(artifact, path)
            if kind == "logistic" and file_hash(path) != classical["selected_model_sha256"]:
                raise ValueError("Logistic artifact checksum mismatch")
            items = [path]
            june = source["metrics"]
        else:
            run_id = transformer["run_id"]
            path = copied / kind
            shutil.copytree(args.transformer / "checkpoint", path)
            items = sorted(item for item in path.iterdir() if item.is_file())
            june = transformer["evaluation"]["metrics"]
        models[kind] = {
            "kind": kind, "artifact": path.relative_to(args.output).as_posix(),
            "sha256": {item.relative_to(args.output).as_posix(): file_hash(item) for item in items},
            "bytes": sum(item.stat().st_size for item in items),
            "source_run": run_id, "version": f"{kind}-2026-v2-{run_id[:8]}",
            "original_june_metrics": june,
        }
    return {"labels": labels, "dataset_sha256": dataset_hash, "models": models}


def run(args):
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    from mlflow import MlflowClient
    from sqlalchemy import URL
    import torch

    torch.set_num_threads(1)
    database = (args.tracking / "tracking.sqlite").resolve()
    client = MlflowClient(tracking_uri=str(URL.create("sqlite", database=database.as_posix())))
    args.output.mkdir(parents=True)
    path = args.dataset / "split-manifest.json"
    manifest = read_json(path)
    labels = sorted(manifest["modeled_products"])
    label_ids = {label: index for index, label in enumerate(labels)}
    frozen = freeze(args, client, file_hash(path), labels)
    write_json(args.output / "frozen.json", frozen)
    june, june_targets, june_dates = read_period(args.dataset, manifest, "validation")
    fit = june_dates <= "2026-06-15"
    assess = ~fit
    june_y = np.array([label_ids[label] for label in june_targets])
    device = "cuda" if torch.cuda.is_available() else "cpu"
    policy = {"freeze_sha256": file_hash(args.output / "frozen.json"),
              "temperature_fit": "June 1–15, minimum negative log likelihood",
              "threshold_fit": "June 16–30, at least 80% accepted; accept threshold ties",
              "june_fit_rows": int(fit.sum()), "june_assess_rows": int(assess.sum()), "models": {}}
    indices = np.random.default_rng(42).choice(np.flatnonzero(assess), 48, replace=False)
    latencies = {}
    for kind, entry in frozen["models"].items():
        print(f"Calibrating and timing {kind} using June", flush=True)
        candidate = Candidate(args.output, entry, labels, device if kind == "distilbert" else "cpu")
        score = candidate.score(june).astype(float)
        temperature = None if kind == "svm" else fit_temperature(score[fit], june_y[fit])
        calibration = None if temperature is None else {
            key: probability_metrics(softmax(score[assess] / value, axis=1), june_y[assess])
            for key, value in (("uncalibrated", 1), ("calibrated", temperature))
        }
        rank = review_scores(score[assess], temperature)
        correct = score[assess].argmax(axis=1) == june_y[assess]
        curve = [tradeoff(rank, correct, cov) for cov in (1, .9, .8, .7, .5)]
        policy["models"][kind] = {
            "temperature": temperature, "threshold": curve[2]["threshold"],
            "review_score": "top-two decision margin" if temperature is None else "calibrated max probability",
            "june_calibration": calibration, "june_tradeoffs": curve,
        }
        candidate.entry = {**entry, **policy["models"][kind]}
        if kind == "distilbert":
            candidate.model.to("cpu")
            candidate.device = "cpu"
        with threadpool_limits(limits=1):
            for i in indices[:8]:
                candidate.predict(june[i])
            elapsed = []
            for i in indices:
                start = perf_counter()
                candidate.predict(june[i])
                elapsed.append((perf_counter() - start) * 1000)
        latencies[kind] = dict(zip(("median_ms", "p95_ms"), np.percentile(elapsed, [50, 95]).tolist()))
        del candidate
    write_json(args.output / "policy.json", policy)
    (args.output / "policy.sha256").write_text(file_hash(args.output / "policy.json") + "\n", encoding="ascii")
    print("Policies locked; starting July evaluation", flush=True)
    july, targets, days = read_period(args.dataset, manifest, "test")
    y = np.array([label_ids[label] for label in targets])
    results, predictions = {}, {}
    for kind in frozen["models"]:
        candidate = load_candidate(args.output, kind, device=device if kind == "distilbert" else "cpu")
        score = candidate.score(july).astype(float)
        pred = score.argmax(axis=1)
        predictions[kind] = pred
        metrics = evaluate(targets, [labels[i] for i in pred], labels)
        selected = policy["models"][kind]
        metrics["july_abstention"] = selective_metrics(
            review_scores(score, selected["temperature"]), pred == y, selected["threshold"]
        )
        if selected["temperature"] is not None:
            metrics["july_calibration"] = probability_metrics(softmax(score / selected["temperature"], axis=1), y)
        metrics["cpu_latency"] = latencies[kind]
        metrics["artifact_bytes"] = frozen["models"][kind]["bytes"]
        results[kind] = metrics
        del candidate
    report = {"models": results, "holdout_rows": len(y), "holdout_days": len(set(days)),
              "paired_95pct_intervals": paired_intervals(y, predictions, days, len(labels)),
              "latency_protocol": "48 identical seeded June inputs, batch 1 FP32 CPU, one native thread, "
                                  "8 warmups, includes normalization, tokenization and review decision",
              "hardware": os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
              "torch": torch.__version__, "batch_scoring_device": device,
              "policy_sha256": file_hash(args.output / "policy.json")}
    write_json(args.output / "report.json", report)
    name = "ComplaintIQ Frozen Holdout"
    experiment = client.get_experiment_by_name(name)
    location = (args.tracking / "artifacts").resolve().as_uri()
    if experiment and experiment.artifact_location != location:
        raise ValueError("Holdout MLflow experiment must use the expected local artifact directory")
    experiment_id = experiment.experiment_id if experiment else client.create_experiment(name, artifact_location=location)
    for kind, entry in frozen["models"].items():
        run_id = client.create_run(experiment_id, run_name=entry["version"]).info.run_id
        try:
            client.log_param(run_id, "source_run", entry["source_run"])
            client.log_param(run_id, "dataset_sha256", frozen["dataset_sha256"])
            client.log_param(run_id, "policy_sha256", report["policy_sha256"])
            for key, value in results[kind]["metrics"].items():
                client.log_metric(run_id, f"july_{key}", value)
            for file in ("frozen.json", "policy.json", "report.json"):
                client.log_artifact(run_id, str(args.output / file))
            client.set_terminated(run_id)
        except BaseException:
            client.set_terminated(run_id, status="FAILED")
            raise
    print(f"Saved aggregate report in {args.output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "classical", "transformer", "tracking", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
