"""Local DistilBERT fine-tuning with a measured runtime gate."""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
from collections import defaultdict
from contextlib import nullcontext
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

from .classical import evaluate, load_benchmark

MODEL = "distilbert/distilbert-base-uncased"
REVISION = "12040accade4e8a0f71eabdb258fecc2e7e948be"
WEIGHTS_SHA256 = "5e3f1108e3cb34ee048634875d8482665b65ac713291a7e32396fb18f6ff0063"


def encode_ids(ids, tokenizer, length, policy):
    budget = length - tokenizer.num_special_tokens_to_add(pair=False)
    if budget < 2 or policy not in {"head", "head-tail"}:
        raise ValueError("Invalid truncation configuration")
    if len(ids) > budget:
        tail = budget // 2
        ids = ids[:budget] if policy == "head" else ids[:budget - tail] + ids[-tail:]
    return tokenizer.build_inputs_with_special_tokens(ids)


def tokenize(text, targets, labels, tokenizer, length, policy):
    indices = {label: i for i, label in enumerate(labels)}
    features, by_class = [], defaultdict(list)
    extra = tokenizer.num_special_tokens_to_add(pair=False)
    for begin in range(0, len(text), 256):
        encoded = tokenizer(text[begin:begin + 256], add_special_tokens=False, verbose=False)["input_ids"]
        for ids, target in zip(encoded, targets[begin:begin + 256], strict=True):
            by_class[target].append(len(ids) + extra)
            features.append({
                "input_ids": encode_ids(ids, tokenizer, length, policy),
                "labels": indices[target],
            })
    lengths = [n for values in by_class.values() for n in values]
    return features, {
        "length_percentiles": dict(zip(("p50", "p90", "p95", "p99", "max"),
                                      np.percentile(lengths, [50, 90, 95, 99, 100]).tolist())),
        "truncated_pct_by_limit": {
            limit: 100 * sum(n > limit for n in lengths) / len(lengths)
            for limit in sorted({128, 256, 384, 512, length})
        },
        "truncated_pct_by_class": {
            label: 100 * sum(n > length for n in values) / len(values)
            for label, values in by_class.items()
        },
    }


def make_loader(rows, tokenizer, batch, *, seed=None):
    def collate(items):
        out = tokenizer.pad([{"input_ids": row["input_ids"]} for row in items],
                            padding=True, pad_to_multiple_of=8, return_tensors="pt")
        out["labels"] = torch.tensor([row["labels"] for row in items])
        return out
    generator = torch.Generator().manual_seed(seed) if seed is not None else None
    return DataLoader(rows, batch_size=batch, shuffle=seed is not None,
                      generator=generator, collate_fn=collate)


def load_local(path, labels=None):
    options = {"local_files_only": True, "trust_remote_code": False}
    if labels is not None:
        options.update(num_labels=len(labels), id2label=dict(enumerate(labels)),
                       label2id={label: index for index, label in enumerate(labels)})
    model = AutoModelForSequenceClassification.from_pretrained(path, use_safetensors=True, **options)
    return model


def forward(model, batch, device, amp):
    with torch.autocast("cuda", dtype=torch.bfloat16) if amp else nullcontext():
        return model(**{key: tensor.to(device) for key, tensor in batch.items() if key != "labels"}).logits


@torch.inference_mode()
def infer(model, loader, device, amp):
    model.eval()
    return torch.cat([forward(model, batch, device, amp).float().cpu() for batch in loader])


def train_epoch(model, loader, optimizer, scheduler, device, amp, accum, weights=None, *, progress=False):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    total = torch.zeros((), device=device)
    for step, batch in enumerate(loader, 1):
        logits = forward(model, batch, device, amp)
        targets = batch["labels"].to(device)
        loss = F.cross_entropy(logits.float(), targets, weight=weights)
        group = min(accum, len(loader) - ((step - 1) // accum) * accum)
        (loss / group).backward()
        if step % accum == 0 or step == len(loader):
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad(set_to_none=True)
        total += loss.detach() * len(targets)
        if progress and step % 250 == 0:
            print(f"Training batch {step}/{len(loader)}", flush=True)
    return total.item() / len(loader.dataset)


def seed_all(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True, warn_only=True)


def predictions(logits, labels):
    return [labels[i] for i in logits.argmax(dim=1).tolist()]


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def early_stop_step(score, reference, waiting, min_delta):
    if reference is None or (score > reference and score >= reference + min_delta):
        return score, 0
    return reference, waiting + 1


def save_training_state(path, model, optimizer, scheduler, generator, progress):
    algorithm, keys, position, gaussian, cached = np.random.get_state()
    scalars = {key: value for key, value in progress.items() if key != "best_logits"}
    state = {
        "model": model.state_dict(), "optimizer": optimizer.state_dict(),
        "scheduler": scheduler.state_dict(), "progress": {
            **json.loads(json.dumps(scalars)), "best_logits": progress["best_logits"],
        },
        "python_rng": random.getstate(),
        "numpy_rng": (algorithm, keys.tolist(), position, gaussian, cached),
        "torch_rng": torch.get_rng_state(),
        "cuda_rng": torch.cuda.get_rng_state_all() if next(model.parameters()).is_cuda else [],
        "shuffle_rng": generator.get_state(),
    }
    temporary = path.with_suffix(".tmp")
    try:
        torch.save(state, temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def restore_training_state(state, model, optimizer, scheduler, generator):
    model.load_state_dict(state["model"])
    optimizer.load_state_dict(state["optimizer"])
    scheduler.load_state_dict(state["scheduler"])
    random.setstate(state["python_rng"])
    algorithm, keys, position, gaussian, cached = state["numpy_rng"]
    np.random.set_state((algorithm, np.array(keys, dtype=np.uint32), position, gaussian, cached))
    torch.set_rng_state(state["torch_rng"])
    if state["cuda_rng"]:
        torch.cuda.set_rng_state_all(state["cuda_rng"])
    generator.set_state(state["shuffle_rng"])
    return state["progress"]


def save_best(path, model, tokenizer, args):
    from safetensors.torch import save_model

    if path.is_dir():
        temporary = path / "model.tmp"
        try:
            save_model(model, str(temporary), metadata={"format": "pt"})
            temporary.replace(path / "model.safetensors")
        finally:
            temporary.unlink(missing_ok=True)
        return

    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix=".best-", dir=path.parent) as folder:
        staging = Path(folder) / "checkpoint"
        model.save_pretrained(staging, safe_serialization=True)
        tokenizer.save_pretrained(staging)
        shutil.copyfile(args.pretrained / "LICENSE", staging / "LICENSE")
        save_json(staging / "complaintiq.json", {"length": args.length, "policy": args.policy,
                                                 "model": MODEL, "revision": REVISION})
        staging.rename(path)


def measure_pilot(args, data, train, validation, tokenizer, device, amp, weights):
    seed_all(args.seed)
    chooser = random.Random(args.seed)
    train_sample = chooser.sample(train, min(len(train), args.batch * 32))
    val_sample = chooser.sample(validation, min(len(validation), args.eval_batch * 24))
    model = load_local(args.pretrained, data.labels).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=.01)
    schedule = get_linear_schedule_with_warmup(opt, 0, 32)
    train_epoch(model, make_loader(train_sample[:args.batch * 2], tokenizer, args.batch),
                opt, schedule, device, amp, args.accum, weights)
    start = perf_counter()
    train_epoch(model, make_loader(train_sample, tokenizer, args.batch), opt,
                schedule, device, amp, args.accum, weights)
    training = perf_counter() - start
    loader = make_loader(val_sample, tokenizer, args.eval_batch)
    infer(model, make_loader(val_sample[:args.eval_batch], tokenizer, args.eval_batch), device, amp)
    start = perf_counter()
    infer(model, loader, device, amp)
    evaluation = perf_counter() - start
    return {
        "training_rows": len(train_sample), "validation_rows": len(val_sample),
        "training_seconds": training, "validation_seconds": evaluation,
        "training_rows_per_second": len(train_sample) / training,
        "validation_rows_per_second": len(val_sample) / evaluation,
        "projected_training_seconds_per_epoch": training * len(train) / len(train_sample),
        "projected_validation_seconds_per_epoch": evaluation * len(validation) / len(val_sample),
        "projected_seconds_with_20pct_margin": 1.2 * (
            args.epochs * (training * len(train) / len(train_sample)
                           + evaluation * len(validation) / len(val_sample))
            + evaluation * len(validation) / len(val_sample)
        ),
        "peak_allocated_bytes": torch.cuda.max_memory_allocated() if device == "cuda" else None,
    }


def run(args):
    from mlflow import MlflowClient
    from sqlalchemy import URL

    data = load_benchmark(args.dataset)
    if len(data.labels) != 11:
        raise ValueError("The transformer benchmark requires the 11-class dataset")
    with (args.pretrained / "model.safetensors").open("rb") as stream:
        pretrained_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if pretrained_hash != WEIGHTS_SHA256:
        raise ValueError("Local pretrained weights do not match the pinned DistilBERT revision")
    recovering = args.recover_epoch_one is not None
    resuming = args.resume
    source = args.recover_epoch_one / "checkpoint" if recovering else args.pretrained
    if recovering and (args.epochs != 2 or args.pilot_only or not args.parent_run):
        raise ValueError("Recovery requires --epochs 2 and --parent-run without --pilot-only")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    amp = device == "cuda" and torch.cuda.is_bf16_supported()
    torch.set_num_threads(4)
    tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=True, trust_remote_code=False)
    train, train_stats = tokenize(data.train_text, data.train_targets, data.labels,
                                  tokenizer, args.length, args.policy)
    val, val_stats = tokenize(data.validation_text, data.validation_targets, data.labels,
                              tokenizer, args.length, args.policy)
    weights = None
    if args.class_weight:
        counts = data.identity["splits_used"]["train"]["class_counts"]
        weights = torch.tensor([len(train) / (len(counts) * counts[k]) for k in data.labels], device=device)
    if not resuming:
        args.output.mkdir(parents=True)
    config = {
        "model": MODEL, "revision": REVISION, "pretrained_sha256": pretrained_hash, "license": "Apache-2.0",
        "dataset": data.identity, "seed": args.seed, "length": args.length, "policy": args.policy,
        "batch": args.batch, "eval_batch": args.eval_batch, "accum": args.accum,
        "epochs": args.epochs, "learning_rate": args.lr, "class_weight": args.class_weight,
        "patience": args.patience, "min_delta": args.min_delta, "warmup_fraction": .06,
        "hardware": {"platform": platform.platform(), "cpu": os.environ.get("PROCESSOR_IDENTIFIER"),
                     "logical_cpus": os.cpu_count(), "device": device,
                     "gpu": torch.cuda.get_device_name() if device == "cuda" else None,
                     "vram_bytes": torch.cuda.get_device_properties(0).total_memory if device == "cuda" else None,
                     "cuda": torch.version.cuda, "bf16": amp},
        "dependencies": {name: version(name) for name in
                         ("torch", "transformers", "safetensors", "tokenizers", "numpy",
                          "scikit-learn", "mlflow-skinny", "huggingface-hub")},
        "tokenization": {"train": train_stats, "validation": val_stats},
    }
    if resuming:
        original = json.loads((args.output / "configuration.json").read_text(encoding="utf-8"))
        if config != original:
            raise ValueError("Resume requires the original run configuration, runtime and dataset")
        pilot = json.loads((args.output / "pilot.json").read_text(encoding="utf-8"))
    elif recovering:
        original = json.loads((args.recover_epoch_one / "configuration.json").read_text(encoding="utf-8"))
        keys = ("model", "revision", "pretrained_sha256", "dataset", "seed", "length", "policy",
                "batch", "eval_batch", "accum", "epochs", "learning_rate", "class_weight")
        if any(config[key] != original[key] for key in keys):
            raise ValueError("Recovery configuration differs from the interrupted run")
        checkpoint_config = json.loads((source / "complaintiq.json").read_text(encoding="utf-8"))
        if any(checkpoint_config[key] != config[key] for key in ("model", "revision", "length", "policy")):
            raise ValueError("Recovery checkpoint settings differ from the interrupted run")
        with (source / "model.safetensors").open("rb") as stream:
            config["recovery_weights_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        config["recovery_mode"] = "Epoch 1 weights, fresh AdamW and shuffle, original epoch 2 LR position"
        config["parent_run"] = args.parent_run
        config["recovery_shuffle_seed"] = args.seed + 1
        pilot = json.loads((args.recover_epoch_one / "pilot.json").read_text(encoding="utf-8"))
    else:
        pilot = measure_pilot(args, data, train, val, tokenizer, device, amp, weights)
    if not resuming:
        save_json(args.output / "configuration.json", config)
        save_json(args.output / "pilot.json", pilot)
    print(json.dumps(pilot), flush=True)
    if args.pilot_only or (not resuming and not args.allow_long_run
                           and pilot["projected_seconds_with_20pct_margin"] > 3600):
        return
    if device == "cuda":
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
    seed_all(args.seed)
    model = (load_local(source) if recovering else load_local(source, data.labels)).to(device)
    if model.config.id2label != dict(enumerate(data.labels)):
        raise ValueError("Checkpoint label mapping differs from the dataset")
    train_loader = make_loader(train, tokenizer, args.batch, seed=args.seed + int(recovering))
    val_loader = make_loader(val, tokenizer, args.eval_batch)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=.01)
    steps = math.ceil(len(train_loader) / args.accum) * args.epochs
    completed_updates = math.ceil(len(train_loader) / args.accum) if recovering else 0
    for group in opt.param_groups:
        group["initial_lr"] = args.lr
    schedule = get_linear_schedule_with_warmup(opt, int(.06 * steps), steps,
                                               last_epoch=completed_updates - 1)
    latest = args.output / "latest.pt"
    checkpoint = args.output / "checkpoint"
    state = torch.load(latest, map_location="cpu", weights_only=True) if resuming else None
    saved = state["progress"] if state is not None else None
    tracking = args.tracking.resolve()
    tracking.mkdir(parents=True, exist_ok=True)
    backend = str(URL.create("sqlite", database=(tracking / "tracking.sqlite").as_posix()))
    local = (tracking / "artifacts").as_uri()
    client = MlflowClient(tracking_uri=backend, registry_uri=backend)
    name = "ComplaintIQ Transformer NLP"
    experiment = client.get_experiment_by_name(name)
    if experiment and experiment.artifact_location != local:
        raise ValueError("MLflow experiment points outside the expected local artifact directory")
    exp_id = experiment.experiment_id if experiment else client.create_experiment(name, artifact_location=local)
    tags = {}
    if resuming:
        parent = client.get_run(saved["run_id"])
        if parent.info.experiment_id != exp_id or parent.info.status == "FINISHED":
            raise ValueError("Resume requires an unfinished run in the original MLflow experiment")
        if parent.info.status == "RUNNING":
            client.set_terminated(saved["run_id"], status="KILLED")
        tags = {"mlflow.parentRunId": saved["run_id"], "complaintiq.recovery": "epoch-state"}
    elif recovering:
        parent = client.get_run(args.parent_run)
        if (parent.info.experiment_id != exp_id or parent.info.status != "KILLED"
                or parent.data.params.get("manifest_sha256") != data.identity["manifest_sha256"]
                or not any(metric.step == 1 for metric in client.get_metric_history(args.parent_run, "macro_f1"))):
            raise ValueError("Parent run must be the interrupted epoch 1 run for this dataset")
        tags = {"mlflow.parentRunId": args.parent_run, "complaintiq.recovery": "weights-only"}
    run_id = client.create_run(exp_id, tags=tags, run_name=(
        "distilbert-resume" if resuming else
        "distilbert-epoch-2-recovery" if recovering else "distilbert-june-selection"
    )).info.run_id
    best_score = saved["best_score"] if saved else -1.0
    history = saved["history"] if saved else []
    reference = saved["reference"] if saved else None
    waiting = saved["waiting"] if saved else 0
    try:
        for key, value in config.items():
            if isinstance(value, (int, str, float)):
                client.log_param(run_id, key, value)
        client.log_param(run_id, "dataset_version", data.identity["dataset_version"])
        client.log_param(run_id, "manifest_sha256", data.identity["manifest_sha256"])
        if saved:
            restore_training_state(state, model, opt, schedule, train_loader.generator)
            del state
            best_epoch, best_metrics = saved["best_epoch"], saved["best_metrics"]
            best_logits = saved["best_logits"]
            if saved["epoch"] == best_epoch:
                save_best(checkpoint, model, tokenizer, args)
        elif recovering:
            shutil.copytree(source, checkpoint)
            best_epoch = 1
            best_logits = infer(model, val_loader, device, amp)
            best_metrics = evaluate(data.validation_targets, predictions(best_logits, data.labels), data.labels)
            best_score = best_metrics["metrics"]["macro_f1"]
            client.log_metric(run_id, "recovered_epoch_1_macro_f1", best_score)
            reference = best_score
        start_epoch = saved["epoch"] + 1 if saved else 2 if recovering else 1
        stop_reason = "patience" if waiting >= args.patience else "epoch_limit"
        for epoch in range(start_epoch, args.epochs + 1):
            if waiting >= args.patience:
                break
            start = perf_counter()
            loss = train_epoch(model, train_loader, opt, schedule, device, amp, args.accum,
                               weights, progress=True)
            fit_seconds = perf_counter() - start
            start = perf_counter()
            logits = infer(model, val_loader, device, amp)
            val_seconds = perf_counter() - start
            metrics = evaluate(data.validation_targets, predictions(logits, data.labels), data.labels)
            metrics["metrics"]["validation_loss"] = F.cross_entropy(
                logits, torch.tensor([model.config.label2id[label] for label in data.validation_targets])
            ).item()
            entry = {"epoch": epoch, "training_loss": loss, "training_seconds": fit_seconds,
                     "validation_seconds": val_seconds, **metrics["metrics"]}
            history.append(entry)
            print(json.dumps(entry), flush=True)
            for key, value in entry.items():
                client.log_metric(run_id, key, value, step=epoch)
            score = metrics["metrics"]["macro_f1"]
            if not math.isfinite(score):
                raise RuntimeError("June macro-F1 is not finite")
            reference, waiting = early_stop_step(score, reference, waiting, args.min_delta)
            improved = score > best_score
            if improved:
                best_score, best_epoch, best_metrics, best_logits = score, epoch, metrics, logits
            save_training_state(latest, model, opt, schedule, train_loader.generator, {
                "run_id": run_id, "epoch": epoch, "history": history, "reference": reference,
                "waiting": waiting, "best_score": best_score, "best_epoch": best_epoch,
                "best_metrics": best_metrics, "best_logits": best_logits,
            })
            if improved:
                save_best(checkpoint, model, tokenizer, args)
            if waiting >= args.patience:
                stop_reason = "patience"
                break
        del opt, schedule, model
        if device == "cuda":
            torch.cuda.empty_cache()
        reloaded = load_local(checkpoint).to(device)
        reloaded_tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True,
                                                            trust_remote_code=False)
        reloaded_rows, _ = tokenize(data.validation_text, data.validation_targets, data.labels,
                                   reloaded_tokenizer, args.length, args.policy)
        replay = infer(reloaded, make_loader(reloaded_rows, reloaded_tokenizer, args.eval_batch), device, amp)
        exact = predictions(best_logits, data.labels) == predictions(replay, data.labels)
        max_diff = (best_logits - replay).abs().max().item()
        if not exact or not torch.allclose(best_logits, replay, atol=.002, rtol=.002):
            raise RuntimeError("Reloaded checkpoint failed validation equivalence")
        rng = random.Random(args.seed)
        sample = rng.sample(range(len(val)), 128)
        def predict_one(i):
            ids = tokenizer(data.validation_text[i], add_special_tokens=False, verbose=False)["input_ids"]
            item = {"input_ids": encode_ids(ids, tokenizer, args.length, args.policy)}
            batch = tokenizer.pad([item], pad_to_multiple_of=8, return_tensors="pt")
            with torch.inference_mode():
                return forward(reloaded, batch, device, amp).argmax(dim=1).cpu()

        for i in sample[:8]:
            predict_one(i)
        latency = []
        for i in sample:
            start = perf_counter()
            predict_one(i)
            latency.append((perf_counter() - start) * 1000)
        report = {"run_id": run_id, "best_epoch": best_epoch, "history": history,
                  "stop_reason": stop_reason, "epochs_without_significant_gain": waiting,
                  "evaluation": best_metrics, "training_seconds": sum(e["training_seconds"] for e in history),
                  "artifact_bytes": sum(p.stat().st_size for p in checkpoint.iterdir()),
                  "latency_median_ms": statistics.median(latency), "latency_p95_ms": sorted(latency)[121],
                  "peak_allocated_bytes": torch.cuda.max_memory_allocated() if device == "cuda" else None,
                  "reload": {"exact_predictions": exact, "max_logit_difference": max_diff,
                             "atol": .002, "rtol": .002}}
        if recovering:
            report["parent_run"] = args.parent_run
            report["recovery_mode"] = config["recovery_mode"]
        if args.classical_report:
            reference = json.loads(args.classical_report.read_text(encoding="utf-8"))
            if reference["dataset"]["manifest_sha256"] != data.identity["manifest_sha256"]:
                raise ValueError("Classical and transformer reports use different datasets")
            report["june_comparison"] = {
                "distilbert": best_metrics["metrics"],
                **{candidate["candidate"]: {key: candidate["metrics"][key] for key in
                   ("macro_f1", "accuracy", "balanced_accuracy", "weighted_f1")}
                   for candidate in reference["candidates"]},
            }
        save_json(args.output / "evaluation.json", report)
        for path in ("configuration.json", "pilot.json", "evaluation.json"):
            client.log_artifact(run_id, str(args.output / path))
        client.log_artifacts(run_id, str(checkpoint), artifact_path="checkpoint")
        for key in ("training_seconds", "artifact_bytes", "latency_median_ms", "latency_p95_ms"):
            client.log_metric(run_id, key, report[key])
        client.log_metric(run_id, "selected_macro_f1", best_score)
        client.set_tag(run_id, "selected_epoch", best_epoch)
        client.set_tag(run_id, "stop_reason", stop_reason)
        client.set_terminated(run_id, status="FINISHED")
        print(json.dumps(report), flush=True)
    except BaseException:
        client.set_terminated(run_id, status="FAILED")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "pretrained", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--tracking", type=Path, default=Path("output/mlflow"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--length", type=int, choices=(128, 256, 384, 512), default=256)
    parser.add_argument("--policy", choices=("head", "head-tail"), default="head-tail")
    parser.add_argument("--epochs", type=int, choices=range(1, 21), default=2)
    parser.add_argument("--patience", type=int, default=3)
    parser.add_argument("--min-delta", type=float, default=.001)
    parser.add_argument("--batch", type=int, choices=(4, 8, 16, 24), default=16)
    parser.add_argument("--eval-batch", type=int, choices=(8, 16, 32), default=32)
    parser.add_argument("--accum", type=int, choices=(1, 2, 4, 8), default=2)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--class-weight", action="store_true")
    parser.add_argument("--pilot-only", action="store_true")
    parser.add_argument("--allow-long-run", action="store_true", help="Proceed after the runtime pilot.")
    parser.add_argument("--resume", action="store_true", help="Resume from latest.pt in --output.")
    parser.add_argument("--recover-epoch-one", type=Path, help="Directory of interrupted epoch 1 run")
    parser.add_argument("--parent-run", help="Interrupted local MLflow run ID")
    parser.add_argument("--classical-report", type=Path, help="Classical benchmark JSON for comparison")
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
    args = parser.parse_args()
    if args.patience < 1 or not math.isfinite(args.min_delta) or args.min_delta < 0:
        parser.error("patience must be positive and min-delta must be finite and nonnegative")
    if args.resume and (args.recover_epoch_one or args.parent_run or args.pilot_only):
        parser.error("--resume cannot be combined with recovery or pilot-only flags")
    run(args)


if __name__ == "__main__":
    main()
