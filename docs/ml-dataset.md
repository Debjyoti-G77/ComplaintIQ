# May–July 2026 narrative classification benchmark

The target is the CFPB `product` label, which records the consumer's original selection. The benchmark measures agreement with that selection. It does not establish independently verified products or complaint outcomes. The only model feature is `complaint_what_happened`. Each split has a two-column NDJSON model file and a separate metadata file aligned by zero-based row index. The metadata retains complaint IDs, original source row positions, receipt dates, and other structured fields. Load only the narrative column as model input and pass the product column separately as the target. [CFPB product and issue field history](https://www.consumerfinance.gov/data-research/consumer-complaints/#past-product-and-issue-updates)

## Full archive scan

| Archive and split | Compressed bytes | Rows scanned through EOF | Narratives present | Narrative rate |
| --- | ---: | ---: | ---: | ---: |
| [May 2026](https://files.consumerfinance.gov/f/documents/CCDB_Export_18_May_2026.zip), train | 21,033,928 | 619,940 | 17,528 | 2.83% |
| [June 2026](https://files.consumerfinance.gov/f/documents/CCDB_Export_19_June_2026.zip), validation | 19,624,767 | 620,794 | 16,820 | 2.71% |
| [July 2026](https://files.consumerfinance.gov/f/documents/CCDB_Export_20_July_2026.zip), test | 16,958,404 | 672,036 | 10,002 | 1.49% |
| **Total** | **57,617,099** | **1,912,770** | **44,350** | **2.32%** |

The additional May and June downloads totaled 40,658,695 bytes. All three archives had the same 16 CSV headers and the same 11 exact product labels. No renamed, merged, or discontinued product labels were observed across these files. CFPB's October 29, 2026 update added a debanking issue under two products after this benchmark period. The build applied no label mappings. Credit reporting represented 91.11%, 91.15%, and 91.99% of all complaints by month. Its shares among narrative-bearing rows were 4.26%, 4.46%, and 4.63%. The manifest includes full product and issue counts with and without the narrative filter, missingness, length statistics, and counts by receipt date. The decline in narrative availability describes these releases. Publication timing and selection can affect that rate. [CFPB October 2026 form update](https://files.consumerfinance.gov/f/documents/cfpb_consumer-complaint-form-product-issue-options_2026.pdf)

The complete July scan found 85 issues, 31 receipt dates, zero duplicate ID rows within the source, and no invalid or out-of-window rows. Among its 10,002 narratives, the mean was 1,482 characters, the median 1,092.5, and the 95th percentile 3,994.

Eighty-five issue labels appeared in every month. Two were observed only in May: “Incorrect exchange rate” (3) and “Lost or stolen refund” (1). Their absence in the later files does not establish a taxonomy change. “Incorrect information on your report” was the most frequent issue in each month, with 337,210, 344,483, and 367,250 records respectively.

## Chronological class support

Counts are after deduplication and before class filtering. This benchmark uses the 500/100/100 planning targets to choose a well-supported initial scope. Every eligible example in the eight modeled classes contributes to its original chronological split.

| Product | May train | June validation | July test | Scope |
| --- | ---: | ---: | ---: | --- |
| Checking or savings account | 3,042 | 3,269 | 2,024 | Included |
| Credit card | 2,976 | 2,811 | 1,809 | Included |
| Debt collection | 4,377 | 3,893 | 2,180 | Included |
| Money transfer, virtual currency, or money service | 1,430 | 1,330 | 779 | Included |
| Mortgage | 1,133 | 1,151 | 728 | Included |
| Payday loan, title loan, personal loan, or advance loan | 648 | 635 | 406 | Included |
| Student loan | 549 | 576 | 310 | Included |
| Vehicle loan or lease | 853 | 792 | 509 | Included |
| Credit reporting or other personal consumer reports | 424 | 400 | 280 | Below train minimum |
| Debt or credit management | 150 | 144 | 91 | Below train and test minimums |
| Prepaid card | 207 | 221 | 134 | Below train minimum |
| **Final benchmark** | **15,008** | **14,457** | **8,745** | **38,210 rows** |

This eight-class benchmark preserves the requested three calendar months and has ample held-out support for its scope. Retain the three excluded classes in the archive profiles. For a broader benchmark, first measure added support from earlier archives for the training shortfalls, and consider the August 1–14 archive for the debt or credit management test shortfall. Make that an explicitly versioned benchmark with dates fixed before training or reviewing model performance.

## Deduplication and verification

The build excludes rows with unusable text, missing labels, invalid schema values, or receipt dates outside their source window. It normalizes narrative text with Unicode NFKC and collapses whitespace. Duplicate identity additionally case-folds the text and hashes its UTF-8 form. Conflict detection runs globally across eligible examples before same-label duplicate removal. It removed 79 rows in 17 conflicting narrative groups and found no conflicting complaint-ID groups. Deduplication removed 4,010 additional narrative rows and zero duplicate-ID rows. Class filtering removed 2,051 rows. The build retains the earliest same-label occurrence and reserves the identifier and text aliases of discarded duplicates.

The saved files have zero shared complaint IDs or exact normalized narratives across any split, zero such duplicates within each split, and no metadata fields in model inputs. The split manifest records source dates and checksums, preprocessing rules, support counts, exclusion counts, and checksums for the seven output files. The conflict report records aggregate label combinations.

## Reproduce locally

Keep the three ZIPs and their verified `.zip.provenance.json` sidecars in `data/historical/`. Run from the project root with a new local output directory.

```powershell
python -m complaintiq.dataset --train data/historical/CCDB_Export_18_May_2026.zip --validation data/historical/CCDB_Export_19_June_2026.zip --test data/historical/CCDB_Export_20_July_2026.zip --output data/processed/cfpb-2026-05-to-07-v1
```

Use the saved June split to choose settings and the July split for the final evaluation. July labels were used only to check class support when defining the benchmark scope. The data represents historical complaints with published narratives, and the benchmark excludes three source classes. Exact deduplication leaves possible paraphrases and near-duplicate templates. The punctuation and wording in the narratives are preserved, including references to products that consumers chose to mention.

## Recommended baselines

1. Run a majority-class baseline that predicts May's most frequent label, debt collection.
2. On a local CPU, fit a sparse word unigram/bigram TF–IDF pipeline on May and compare logistic regression with a linear SVM. Tune regularization on June.
3. Compare a pretrained DistilBERT sequence classifier locally. A local GPU is preferable for full fine-tuning. Start with a small batch and a 256-token input cap, measure truncation on June, and compare a longer input cap if the local hardware can support it. A frozen encoder with a trained classification head is a CPU-friendly comparison when full fine-tuning is too slow. Collect runtime and peak memory when the training phase begins. Use local Jupyter for the real data. A hosted free Colab session is suitable for synthetic smoke tests under the current local-data constraint.

Use macro-F1 as the primary comparison metric. Also report balanced accuracy, per-class precision, recall, F1 and support, and a confusion matrix. Preserve the natural June and July class distributions and use July once for final evaluation. [scikit-learn text feature extraction](https://scikit-learn.org/stable/modules/feature_extraction.html#text-feature-extraction) · [Hugging Face sequence classification](https://huggingface.co/docs/transformers/tasks/sequence_classification) · [Colab resource limits](https://research.google.com/colaboratory/faq.html#resource-limits)
