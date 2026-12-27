# Frozen ComplaintIQ benchmark

The final benchmark freezes three previously trained 11-class models. May was used for model fitting and June for model selection. July is the final holdout. The local bundle's frozen.json, policy.json, and report.json contain checksums, thresholds, full per-class metrics and confusion matrices. The report stores aggregate results.

## Calibration and review policy

- DistilBERT temperature scales its logits. Logistic regression temperature scales its log probabilities. Each fits one positive scalar by minimizing multiclass negative log loss on June 1–15. Scaling preserves the predicted class.
- Calibration diagnostics use June 16–30. The multiclass Brier score is the mean sum of squared class probability errors. ECE uses top-label confidence and 15 equal-width bins.
- Review uses maximum calibrated probability for DistilBERT and logistic regression. Linear SVM uses its raw top-two decision margin and returns null confidence. Thresholds target at least 80% acceptance on June 16–30 with threshold ties accepted. The policy also reports 100%, 90%, 80%, 70%, and 50% operating points.
- July is read after the model manifest and threshold policy are written. The report separates metrics on all July predictions from the coverage and accuracy of the fixed review policy. Paired percentile intervals resample the 28 represented July receipt days with replacement 2,000 times and quantify differences against logistic regression on identical resamples.

Temperature fitting used 7,528 rows. The later-June diagnostics used 7,694 rows. Each pair below shows raw and calibrated values.

| Model | Temperature | Brier | Log loss | ECE |
| --- | ---: | ---: | ---: | ---: |
| Logistic regression | 0.688 | .3145 → .2919 | .7022 → .6383 | .1186 → .0291 |
| DistilBERT | 1.991 | .3559 → .3103 | 1.0788 → .7186 | .1583 → .0411 |

| Model | Accuracy at 100% June coverage | At 90% | At 80% | At 70% | At 50% | Fixed threshold |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Logistic regression | 80.44% | 84.55% | 87.87% | 90.64% | 94.10% | .59529 |
| Linear SVM | 80.87% | 85.31% | 88.56% | 91.03% | 95.06% | .35178 margin |
| DistilBERT | 79.79% | 84.09% | 87.77% | 90.55% | 94.20% | .75977 |

June previously informed model selection, so these diagnostics should not be interpreted as independent estimates of deployment calibration.

## July results and deployment choice

| Model | Macro-F1 | Accuracy | Balanced accuracy | Weighted F1 | Fixed coverage | Accepted accuracy | CPU p50 / p95 | Artifact |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Logistic regression | .7204 | .8102 | .7142 | .8097 | 80.56% | 87.86% | 3.39 / 4.73 ms | 7.25 MB |
| Linear SVM | .7182 | .8109 | .7048 | .8081 | 80.18% | 88.94% | .73 / 1.27 ms | 6.81 MB |
| DistilBERT | .7162 | .8011 | .7119 | .8010 | 80.44% | 88.27% | 353.33 / 687.85 ms | 268.82 MB |

The 9,250-example holdout represents 28 receipt days. The paired 95% macro-F1 difference intervals against logistic regression were [−.0086, .0033] for SVM and [−.0208, .0139] for DistilBERT. These are conditional on the frozen models and this holdout month. Bank account and money transfer complaints remained a common confusion across all three candidates. DistilBERT had higher July recall for prepaid cards and debt or credit management, both small classes. Logistic regression had higher credit-reporting recall.

Use balanced logistic regression as the CPU deployment default. Its full-June macro-F1 was .7101, within .0059 of the transformer, and it supplies calibrated probabilities within the small CPU footprint. SVM is the fastest choice when a decision margin suffices. DistilBERT remains the alternative for further evaluation of minority classes. Its roughly 269 MB checkpoint and dense attention make CPU serving substantially more expensive on this benchmark.

Latency was measured with the same 48 seeded June inputs, one native CPU thread, FP32, batch size one, and eight warmups. It includes local preprocessing and review logic. Bulk DistilBERT scoring used CUDA FP32. Latency is a local measurement and does not characterize cloud concurrency or memory limits. The local MLflow experiment `ComplaintIQ Frozen Holdout` contains three finished runs with their source run IDs and the frozen manifest, policy, and report.

## Model cards

### Balanced TF–IDF logistic regression

This CPU classifier predicts one of 11 consumer-selected CFPB product categories from complaint text. Load it as `logistic`. The artifact contains the fitted TF–IDF vocabulary and classifier. It returns a June-calibrated probability and supports human-assisted routing.

### Balanced TF–IDF Linear SVM

This CPU classifier uses the same inputs and label space. Load it as `svm`. Its top-two decision margin controls review. The served calibrated confidence is null.

### DistilBERT

This sequence classifier uses 512-token head-tail preprocessing and the frozen epoch 11 checkpoint from the experiment that stopped at epoch 14. Load it as `distilbert`. It retains the upstream license and local tokenizer. Long inputs can lose middle context.

All three assume the historical 11-class taxonomy and reflect consumer selections. The review policy was set on published narratives and its coverage can shift with production inputs. An empty input routes to review.

## Shared local inference

```python
from complaintiq.inference import load_candidate

predictor = load_candidate("output/final-benchmark-v2", model="logistic")
result = predictor.predict("Example complaint narrative")
```

The response contains `predicted_category`, `calibrated_confidence`, `model_version`, and `human_review`. Artifact and policy checksums are verified on load. Use trusted local bundles.
