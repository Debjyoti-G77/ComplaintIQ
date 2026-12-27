import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

HAS_ML = importlib.util.find_spec("scipy") is not None
if HAS_ML:
    import numpy as np
    from scipy.special import softmax

    from complaintiq.final_benchmark import (
        fit_temperature, paired_intervals, probability_metrics, tradeoff,
    )
    from complaintiq.inference import Candidate, decisions, load_candidate


@unittest.skipUnless(HAS_ML, "Install the ML requirements")
class FinalBenchmarkTests(unittest.TestCase):
    def test_calibration_lowers_fit_log_loss_without_changing_argmax(self):
        scores = np.tile([[9., 0.], [0., 9.]], (4, 1))
        labels = np.array([0, 1, 0, 0, 0, 1, 1, 1])
        temp = fit_temperature(scores, labels)
        probs = softmax(scores / temp, axis=1)
        self.assertGreater(temp, 1)
        self.assertLess(probability_metrics(probs, labels)["log_loss"],
                        probability_metrics(softmax(scores, axis=1), labels)["log_loss"])
        np.testing.assert_array_equal(probs.argmax(axis=1), scores.argmax(axis=1))

    def test_probability_metrics_and_threshold_ties(self):
        self.assertEqual(probability_metrics(np.eye(2), np.array([0, 1])),
                         {"brier": 0., "log_loss": 0., "ece_15": 0.})
        self.assertEqual(tradeoff(np.array([.2, .8, .8, .9]),
                                  np.array([False, True, True, True]), .5)["coverage"], .75)

    def test_common_schema_and_unavailable_confidence(self):
        row = decisions(np.array([[2., 1.]]), ["Card", "Loan"], None, 1.5, "svm-v1")[0]
        self.assertEqual(row, {"predicted_category": "Card", "calibrated_confidence": None,
                               "model_version": "svm-v1", "human_review": True})
        self.assertGreater(decisions(np.array([[2., 1.]]), ["Card", "Loan"], 2., .5, "lr-v1")[0]
                           ["calibrated_confidence"], .5)
        candidate = Candidate.__new__(Candidate)
        candidate.entry = {"version": "svm-v1"}
        self.assertTrue(candidate.predict("  ")["human_review"])

    def test_paired_resampling_identical_predictions(self):
        y = np.array([0, 1, 0, 1])
        result = paired_intervals(y, {"logistic": y, "svm": y}, [1, 1, 2, 2], 2)
        self.assertEqual(result["svm_minus_logistic"],
                         {"macro_f1": [0., 0.], "accuracy": [0., 0.]})

    def test_policy_tampering_is_rejected_before_loading_any_model(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "frozen.json").write_text("{}", encoding="utf-8")
            (root / "policy.json").write_text("{}", encoding="utf-8")
            (root / "policy.sha256").write_text("bad digest", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "policy checksum"):
                load_candidate(root)
