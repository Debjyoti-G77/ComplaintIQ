# ComplaintIQ data sources

| Source | Role | Narrative coverage |
| --- | --- | --- |
| Live CFPB Consumer Complaint Database API | Structured complaint analytics and future incremental ingestion | CFPB ceased publishing narratives in September 2026. |
| CFPB FOIA narratives archive | Historical text and labels for supervised NLP development and evaluation | Previously published complaints received December 1, 2011 through August 14, 2026. Individual rows can lack text. |

The narrative publication cutoff and the last receipt date covered by the archive refer to different events. The live extractor currently supports bounded date filters. Incremental checkpointing is a later phase. [CFPB December 2026 report](https://files.consumerfinance.gov/f/documents/Annual_report_of_credit_and_consumer_reporting_complaints_December_2026.pdf#page=23) · [Official archive index](https://www.consumerfinance.gov/foia-requests/foia-electronic-reading-room/cfpb-consumer-complaint-database-narratives-archive/) · [Live API specification](https://github.com/cfpb/ccdb5-api/blob/main/swagger-config.yaml)

## Verified July 2026 archive

| Provenance field | Value |
| --- | --- |
| Source | [CCDB Export July 2026](https://files.consumerfinance.gov/f/documents/CCDB_Export_20_July_2026.zip) |
| Receipt dates | July 1–31, 2026 |
| Download completed | December 19, 2026 at 20:29:28 UTC, December 20 at 01:59:28 IST |
| Compressed size | 16,958,404 bytes, verified by HEAD before download and by the local file length afterward |
| SHA-256 | `aafebbaaf0962c3d29532411ac2133c01bae830b7ea6ed1931a6e42278437d18` |
| Source and schema | `cfpb_foia_narrative_archive`, ZIP containing CSV mapped to `complaintiq.complaint.v1` |
| CSV member | `CCDB_Export_20_July_2026.csv`, 216,250,982 uncompressed bytes, 16 columns |

The archive, its `.zip.provenance.json` sidecar, and the aggregate `.profile.json` are stored under ignored `data/historical/`. The inspection read the CSV inside the ZIP and verified the complete member's CRC and strict UTF-8 decoding. The reader validates size, paths, member types, compression, headers, and row structure. It maps the archive's display headers to the existing API field names, keeps dates and identifiers in their canonical forms, preserves masked ZIP codes, and sets the absent `consumer_consent_provided` and `consumer_disputed` fields to null. It keeps rows without narratives.

## Bounded profile

This section records the Phase 2 sample. The [Phase 3 dataset](ml-dataset.md) includes the complete May, June, and July archive profiles.

The systematic sample profiled 20,000 rows by taking every tenth row starting at row one. The reader scanned 199,991 rows to select them. The sample covers all 31 receipt dates and has no out-of-window rows. There were 11 distinct products, 68 distinct issues, and zero duplicate complaint ID rows in the sample.

| Product | All sampled rows | With narratives |
| --- | ---: | ---: |
| Credit reporting or other personal consumer reports | 18,094 | 31 |
| Debt collection | 686 | 173 |
| Checking or savings account | 351 | 156 |
| Credit card | 341 | 137 |
| Mortgage | 134 | 61 |
| Money transfer, virtual currency, or money service | 129 | 58 |
| Vehicle loan or lease | 85 | 41 |
| Payday loan, title loan, personal loan, or advance loan | 85 | 37 |
| Student loan | 58 | 17 |
| Debt or credit management | 21 | 7 |
| Prepaid card | 16 | 10 |
| **Total** | **20,000** | **728** |

Narratives were present in 728 rows (3.64%) and missing in 19,272. Among the 728 narratives, lengths ranged from 49 to 17,371 characters, with a mean of 1,475.94, a median of 1,143, and a 95th percentile of 3,922. Other missing values were tags (19,499), company public response (8,697), sub-issue (274), ZIP code (32), and state (28). Consent and dispute fields were absent from the source, so both normalized fields are null in all 20,000 rows. All remaining normalized fields were populated.

The first 20,000 consecutive rows had 2,414 narratives (12.07%). The difference between the two profiles is evidence that narrative availability varies with file position. Both results describe their samples.

## Model development assessment

Use `product` as the single-label classification target and `complaint_what_happened` as the text input. Issue and sub-product fields encode related taxonomies and should be excluded from a narrative-only baseline. The labeled set differs sharply from the structured population. Credit reporting accounts for 90.47% of sampled complaints and 4.26% of sampled narratives.

| Example chronological split by receipt date | Labeled narratives | Products represented |
| --- | ---: | ---: |
| Train, July 1–21 | 674 | 11 |
| Validation, July 22–26 | 24 | 8 |
| Test, July 27–31 | 30 | 6 |

The archive supports date-based partitioning and has usable examples for all 11 observed products. This sample lacks sufficient validation and test support for an 11-class benchmark. Debt collection, checking or savings accounts, and credit cards are candidates for an initial baseline once each has enough held-out examples. For a broader evaluation, use earlier archives for training and later complete periods for validation and test. Verify class support in each window, reconcile taxonomy changes across periods, and remove duplicate IDs and repeated narratives across splits before training. Compare per-class support and macro F1 alongside aggregate accuracy. [CFPB product and issue taxonomy updates](https://www.consumerfinance.gov/data-research/consumer-complaints/#past-product-and-issue-updates)
