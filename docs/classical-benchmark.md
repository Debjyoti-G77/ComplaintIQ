# Classical NLP benchmark

Phase 4 predicts the consumer-selected CFPB product category from the complaint narrative. The 11-class dataset includes every product with eligible examples in all three periods. The eight-class Phase 3 dataset is preserved. No additional CFPB archives were needed.

## Reproduce locally

Use a full Python 3.12 installation. The ML dependency lock was verified on Windows x86-64. The original data extraction and archive tools continue to use the standard library.

```powershell
python -m venv .venv-ml
.\.venv-ml\Scripts\python.exe -m pip install -r requirements-ml.lock.txt
.\.venv-ml\Scripts\python.exe -m unittest discover -s tests -v
.\.venv-ml\Scripts\python.exe -m complaintiq.dataset --all-products --train data/historical/CCDB_Export_18_May_2026.zip --validation data/historical/CCDB_Export_19_June_2026.zip --test data/historical/CCDB_Export_20_July_2026.zip --output data/processed/cfpb-2026-05-to-07-v2-all11
.\.venv-ml\Scripts\python.exe -m complaintiq.classical --dataset data/processed/cfpb-2026-05-to-07-v2-all11 --output output/classical-v2 --tracking output/mlflow --seed 42
```

Use new output paths when rebuilding a dataset or rerunning the benchmark. Runs can share the same local MLflow tracking directory.

## Method

May contributes 15,789 training rows, June contributes 15,222 validation rows, and July contains 9,250 reserved test rows. The 40,261-row build removed 4,010 duplicates and quarantined 79 rows in 17 conflicting narrative groups before scope selection. Saved files were checked again for zero within-split duplicates and zero cross-split overlaps in complaint ID or exact normalized text. The training entry point verifies the May and June hashes and class counts. It opens only those two model files.

The comparison uses a majority-class dummy and ordinary and balanced-weight variants of logistic regression and linear SVM. The TF–IDF configurations share word unigrams and bigrams, lowercasing, sublinear term frequency, minimum document frequency 2, L2 normalization and a 75,000-feature cap. Logistic regression uses L-BFGS with C=4 and LinearSVC uses C=1. Model choice uses June macro-F1 with fixed candidate order breaking exact ties. Class weighting affects fitting only. June and July keep their natural distributions.

Training duration is end-to-end Pipeline.fit wall time, including train-only TF–IDF. Latency is median and p95 wall time for warmed batch-size-one Pipeline.predict calls on the same 128 seeded in-memory June rows, with eight warmup calls, one native thread and no disk I/O in the timed call.

## June validation results

| Candidate | Macro-F1 | Accuracy | Balanced accuracy | Weighted F1 | Fit (s) | Median / p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Majority dummy | .0370 | .2557 | .0909 | .1042 | 0.02 | 0.28 / 0.67 |
| Logistic regression | .6752 | .8070 | .6431 | .7983 | 57.34 | 5.00 / 6.97 |
| Linear SVM | .7021 | .8113 | .6723 | .8052 | 17.83 | 1.01 / 2.27 |
| **Balanced logistic regression** | **.7101** | .8065 | **.7081** | .8068 | 48.66 | 4.59 / 6.54 |
| Balanced linear SVM | .7087 | .8102 | .6981 | .8078 | 19.20 | 1.38 / 2.90 |

Balanced logistic regression led on the predeclared selection metric. Its macro-F1 margin over balanced SVM was .00134 on this single validation month. Balanced SVM had slightly higher accuracy and lower measured latency. With weighting, logistic regression recall rose from 61.0% to 78.5% for credit reporting, from 8.3% to 18.8% for debt or credit management, and from 13.1% to 33.0% for prepaid cards. Its accuracy fell by 0.05 percentage points. The same three recalls also increased with SVM weighting.

| Product | May / June / July support | June precision | June recall | June F1 |
| --- | ---: | ---: | ---: | ---: |
| Checking or savings account | 3,042 / 3,269 / 2,024 | .798 | .797 | .798 |
| Credit card | 2,976 / 2,811 / 1,809 | .830 | .824 | .827 |
| Credit reporting or other personal consumer reports | 424 / 400 / 280 | .493 | .785 | .606 |
| Debt collection | 4,377 / 3,893 / 2,180 | .900 | .854 | .876 |
| Debt or credit management | 150 / 144 / 91 | .692 | .188 | .295 |
| Money transfer, virtual currency, or money service | 1,430 / 1,330 / 779 | .633 | .730 | .678 |
| Mortgage | 1,133 / 1,151 / 728 | .934 | .928 | .931 |
| Payday loan, title loan, personal loan, or advance loan | 648 / 635 / 406 | .614 | .657 | .635 |
| Prepaid card | 207 / 221 / 134 | .608 | .330 | .428 |
| Student loan | 549 / 576 / 310 | .952 | .865 | .906 |
| Vehicle loan or lease | 853 / 792 / 509 | .830 | .831 | .830 |

The largest two off-diagonal counts were checking or savings accounts predicted as money transfer (395), then the reverse (281). The selected pipeline correctly classified 27 of 144 debt or credit management examples and 73 of 221 prepaid card examples. These classes need particular attention in the transformer comparison. Source product labels can overlap in meaning and are consumer selections.

## Tracking and model artifacts

The MLflow client writes to `output/mlflow/tracking.sqlite` and a local `output/mlflow/artifacts/` directory without starting a server. It records one run per candidate, including the manifest and input checksums, training configuration, seed, dependencies, fit times, June metrics, confusion matrix CSV, and serialized pipeline. The selected local pipeline is copied to `output/classical-v2/best-model.joblib`, with its hash and run ID in `benchmark.json`. Run `2ef6c0da8103449c9c69cb55489ba9ac` was selected. The saved model's hash and June metrics were independently verified after reload. Load joblib artifacts only from trusted local runs.

The model files and fitted vocabularies stay in ignored output paths. No individual predictions are persisted. Scores from SVM decision functions and logistic regression probabilities have not been calibrated.

## Limits and transformer comparison

The target is a consumer-selected category, and the archive covers previously published narratives from three months. Some complaints describe more than one financial product. Exact normalization catches repeated text and cosmetic variants. Near-duplicate templates and paraphrases may still remain.

For the transformer comparison, keep the 11-class split manifest fixed and preserve the classical candidate as trained on May. Start with locally fine-tuned DistilBERT, compare token-length and class-weight settings on June, and record truncation rates and per-class metrics alongside macro-F1. Use the same June labels and latency protocol where feasible, with any hardware differences reported. Evaluate the frozen classical and transformer candidates on July only after both selections are finalized.
