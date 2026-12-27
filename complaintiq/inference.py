"""Local inference over the frozen ComplaintIQ benchmark bundle."""

import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.special import softmax

from .dataset import normalize_text


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def decisions(scores, labels, temperature, threshold, version):
    indices = scores.argmax(axis=1)
    confidence = softmax(scores / temperature, axis=1).max(axis=1) if temperature else None
    rank = review_scores(scores, temperature, confidence)
    return [{
        "predicted_category": labels[index],
        "calibrated_confidence": None if confidence is None else float(confidence[i]),
        "model_version": version,
        "human_review": bool(rank[i] < threshold),
    } for i, index in enumerate(indices)]


def review_scores(scores, temperature, confidence=None):
    if temperature is not None:
        return softmax(scores / temperature, axis=1).max(axis=1) if confidence is None else confidence
    top = np.partition(scores, -2, axis=1)[:, -2:]
    return top[:, 1] - top[:, 0]


class Candidate:
    def __init__(self, root, entry, labels, device="cpu"):
        self.entry, self.labels, self.device = entry, labels, device
        self.kind = entry["kind"]
        path = root / entry["artifact"]
        if self.kind == "distilbert":
            from transformers import AutoTokenizer

            from .transformer import load_local

            self.model = load_local(path).to(device).eval()
            self.tokenizer = AutoTokenizer.from_pretrained(
                path, local_files_only=True, trust_remote_code=False
            )
            self.settings = json.loads((path / "complaintiq.json").read_text(encoding="utf-8"))
            actual = [self.model.config.id2label[i] for i in range(len(labels))]
        else:
            from joblib import load

            self.model = load(path)
            actual = list(self.model.classes_)
        if actual != labels:
            raise ValueError("Frozen model label order differs from its manifest")

    def score(self, texts, batch=32):
        if self.kind == "logistic":
            return self.model.predict_log_proba(texts)
        if self.kind == "svm":
            return self.model.decision_function(texts)
        from .transformer import encode_ids, infer, make_loader

        rows = []
        for start in range(0, len(texts), 256):
            tokens = self.tokenizer(texts[start:start + 256], add_special_tokens=False,
                                    verbose=False)["input_ids"]
            rows.extend({"input_ids": encode_ids(ids, self.tokenizer, self.settings["length"],
                                                self.settings["policy"]), "labels": 0}
                        for ids in tokens)
        return infer(self.model, make_loader(rows, self.tokenizer, batch), self.device, False).numpy()

    def predict(self, narrative):
        if not isinstance(narrative, str):
            raise TypeError("Narrative must be text")
        text = normalize_text(narrative)
        if not text:
            return {"predicted_category": None, "calibrated_confidence": None,
                    "model_version": self.entry["version"], "human_review": True}
        return decisions(self.score([text]), self.labels, self.entry["temperature"],
                         self.entry["threshold"], self.entry["version"])[0]


def load_candidate(bundle, model="logistic", *, device="cpu"):
    """Verify and load a trusted local bundle. Joblib files can execute code when loaded."""
    root = Path(bundle)
    frozen = json.loads((root / "frozen.json").read_text(encoding="utf-8"))
    if file_hash(root / "policy.json") != (root / "policy.sha256").read_text().strip():
        raise ValueError("Frozen policy checksum mismatch")
    policy = json.loads((root / "policy.json").read_text(encoding="utf-8"))
    if file_hash(root / "frozen.json") != policy["freeze_sha256"]:
        raise ValueError("Frozen manifest checksum mismatch")
    entry = frozen["models"][model]
    for relative, digest in entry["sha256"].items():
        if file_hash(root / relative) != digest:
            raise ValueError(f"Artifact checksum mismatch for {model}")
    return Candidate(root, {**entry, **policy["models"][model]}, frozen["labels"], device)
