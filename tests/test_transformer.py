import importlib.util
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

HAS_TRANSFORMER = all(importlib.util.find_spec(name) is not None for name in ("torch", "transformers"))
if HAS_TRANSFORMER:
    import numpy as np
    import torch
    from transformers import AutoTokenizer, BertTokenizerFast, DistilBertConfig, DistilBertForSequenceClassification

    from complaintiq.classical import evaluate
    from complaintiq.transformer import encode_ids, infer, load_local, make_loader, predictions, tokenize
    from complaintiq.transformer import early_stop_step, restore_training_state, save_training_state


@unittest.skipUnless(HAS_TRANSFORMER, "Install the transformer dependencies")
class TransformerTests(unittest.TestCase):
    def test_early_stop_patience_and_min_delta(self):
        reference, waiting = early_stop_step(.700, None, 0, .001)
        for count, score in enumerate((.7005, .7009, .699), 1):
            reference, waiting = early_stop_step(score, reference, waiting, .001)
            self.assertEqual(waiting, count)
        self.assertEqual(reference, .700)
        self.assertEqual(early_stop_step(.701, reference, waiting, .001), (.701, 0))
        self.assertEqual(early_stop_step(.701, .701, 0, 0), (.701, 1))

    def test_epoch_resume_replays_next_update_and_rng(self):
        from transformers import get_linear_schedule_with_warmup

        def initialize():
            model = torch.nn.Sequential(torch.nn.Linear(4, 2), torch.nn.Dropout(.25))
            opt = torch.optim.AdamW(model.parameters(), lr=.01)
            scheduler = get_linear_schedule_with_warmup(opt, 1, 4)
            return model, opt, scheduler

        def step(model, opt, scheduler):
            sample = torch.randn(3, 4)
            result = model(sample).square().mean()
            opt.zero_grad()
            result.backward()
            opt.step()
            scheduler.step()
            return result.detach()

        model, opt, scheduler = initialize()
        generator = torch.Generator().manual_seed(42)
        step(model, opt, scheduler)
        progress = {"epoch": 1, "best_logits": torch.tensor([.25]), "waiting": 2}
        latest = self.path / "latest.pt"
        latest.mkdir()
        with self.assertRaises(OSError):
            save_training_state(latest, model, opt, scheduler, generator, progress)
        self.assertFalse(latest.with_suffix(".tmp").exists())
        latest.rmdir()
        save_training_state(latest, model, opt, scheduler, generator, progress)
        expected_rng = (random.random(), np.random.random(), torch.randperm(12, generator=generator))
        expected_loss = step(model, opt, scheduler)

        loaded, loaded_opt, loaded_scheduler = initialize()
        loaded_generator = torch.Generator()
        state = torch.load(latest, map_location="cpu", weights_only=True)
        restored = restore_training_state(state, loaded, loaded_opt, loaded_scheduler, loaded_generator)
        self.assertEqual((restored["epoch"], restored["waiting"]), (1, 2))
        self.assertEqual((random.random(), np.random.random()), expected_rng[:2])
        torch.testing.assert_close(torch.randperm(12, generator=loaded_generator), expected_rng[2])
        torch.testing.assert_close(step(loaded, loaded_opt, loaded_scheduler), expected_loss, rtol=0, atol=0)
        self.assertEqual(loaded_scheduler.state_dict(), scheduler.state_dict())
        for actual, expected in zip(loaded.parameters(), model.parameters(), strict=True):
            torch.testing.assert_close(actual, expected, rtol=0, atol=0)

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        vocab = self.path / "vocab.txt"
        vocab.write_text("[PAD]\n[UNK]\n[CLS]\n[SEP]\n[MASK]\ncard\nloan\nfee\n", encoding="utf-8")
        self.tokenizer = BertTokenizerFast(vocab_file=str(vocab), do_lower_case=True)

    def test_head_tail_and_special_tokens(self):
        ids = [5, 5, 5, 5, 6, 7]
        self.assertEqual(encode_ids(ids, self.tokenizer, 6, "head-tail"), [2, 5, 5, 6, 7, 3])
        self.assertEqual(encode_ids(ids, self.tokenizer, 6, "head"), [2, 5, 5, 5, 5, 3])

    def test_tokenization_lengths_mappings_and_dynamic_padding(self):
        rows, stats = tokenize(["card", "loan " * 12], ["Card", "Loan"], ["Card", "Loan"],
                               self.tokenizer, 8, "head-tail")
        self.assertEqual([row["labels"] for row in rows], [0, 1])
        self.assertEqual(stats["truncated_pct_by_class"], {"Card": 0.0, "Loan": 100.0})
        batch = next(iter(make_loader(rows, self.tokenizer, 2)))
        self.assertEqual(tuple(batch["input_ids"].shape), (2, 8))
        self.assertEqual(batch["attention_mask"].sum(dim=1).tolist(), [3, 8])

    def test_local_artifact_round_trip_and_evaluation(self):
        torch.manual_seed(12)
        labels = ["Card", "Loan"]
        model = DistilBertForSequenceClassification(DistilBertConfig(
            vocab_size=8, dim=16, hidden_dim=32, n_heads=2, n_layers=1, num_labels=2,
            id2label=dict(enumerate(labels)), label2id={label: i for i, label in enumerate(labels)},
        ))
        rows, _ = tokenize(["card fee", "loan fee"], labels, labels, self.tokenizer, 8, "head-tail")
        loader = make_loader(rows, self.tokenizer, 2)
        before = infer(model, loader, "cpu", False)
        model.save_pretrained(self.path, safe_serialization=True)
        self.tokenizer.save_pretrained(self.path)
        loaded = load_local(self.path)
        self.assertEqual(loaded.config.id2label, dict(enumerate(labels)))
        restored_tokenizer = AutoTokenizer.from_pretrained(
            self.path, local_files_only=True, trust_remote_code=False
        )
        restored_rows, _ = tokenize(["card fee", "loan fee"], labels, labels,
                                     restored_tokenizer, 8, "head-tail")
        self.assertEqual(rows, restored_rows)
        after = infer(loaded, make_loader(restored_rows, restored_tokenizer, 2), "cpu", False)
        torch.testing.assert_close(before, after, atol=1e-7, rtol=1e-6)
        self.assertEqual(predictions(before, labels), predictions(after, labels))
        report = evaluate(labels, predictions(after, labels), labels)
        self.assertEqual(sum(row["support"] for row in report["per_class"].values()), 2)
