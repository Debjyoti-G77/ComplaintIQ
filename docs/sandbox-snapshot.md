# Local BigQuery Sandbox snapshot

The exporter reads the complete May, June and July 2026 CFPB ZIP archives and their verified download sidecars. It checks each archive’s SHA-256, total rows and counts by receipt date against the earlier full-archive profile in the 11-class split manifest. It reads only that manifest from the ML dataset directory. The exporter validates all rows before publishing the output directory and reports dates with no records. Equal warehouse projections for a repeated complaint ID keep the first row in chronological archive and CSV order. Invalid rows, conflicting duplicate IDs and source discrepancies stop publication. The export and its manifest contain no complaint narratives, free-text fields, company names or ZIP codes.

## Reproduce locally

From the repository root in PowerShell, use Python 3.12 and a separate environment for the pinned Parquet dependency.

```powershell
py -3.12 -m venv .venv-parquet
& .\.venv-parquet\Scripts\python.exe -m pip install -r requirements-parquet.txt
& .\.venv-parquet\Scripts\python.exe -m complaintiq.sandbox_snapshot `
  --reference-manifest data/processed/cfpb-2026-05-to-07-v2-all11/split-manifest.json `
  --output data/sandbox/cfpb-2026-05-to-07-v1 `
  data/historical/CCDB_Export_18_May_2026.zip `
  data/historical/CCDB_Export_19_June_2026.zip `
  data/historical/CCDB_Export_20_July_2026.zip
```

Choose a fresh output directory for each rerun. `smoke-100.parquet` contains the first 100 unique validated records in source order and is a subset of `snapshot.parquet`. The full snapshot uses Zstandard compression. `manifest.json` records source and output checksums, coverage, row reconciliation, projected schema and estimated logical storage. Upload candidates are listed under `upload_files`. If the full file reaches 90 MB, the exporter also writes ordered, disjoint `upload-*.parquet` parts. The smoke file and full snapshot should go to separate tables in any later smoke test. Google’s console permits up to 100 MB per local file and expects files individually. [BigQuery batch loading](https://docs.cloud.google.com/bigquery/docs/batch-loading-data)

## Proposed Sandbox table

Use an unpartitioned `YOUR_PROJECT_ID.complaintiq.complaints_snapshot` table in `us-central1`. For mixed product, geographic and complaint ID queries, use `product`, `state`, `complaint_id` as clustering fields in that order. The snapshot is small, so the benefit of clustering should be measured with representative queries. [BigQuery clustered tables](https://docs.cloud.google.com/bigquery/docs/clustered-tables)

| Field | BigQuery type | Mode |
| --- | --- | --- |
| `complaint_id` | `INT64` | Required |
| `date_received` | `DATE` | Required |
| `product` | `STRING` | Required |
| `state` | `STRING` | Nullable |
| `submission_channel` | `STRING` | Nullable |
| `timely_response` | `BOOL` | Nullable |

The logical storage estimate uses the BigQuery type sizes for the retained rows. Google documents a 10 GiB lifetime Sandbox storage quota and automatic 60-day expiration. Check the project’s remaining quota before an approved upload. This checkpoint performed no cloud load, so schema import and project-specific expiration remain unverified. [BigQuery data type sizes](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/data-types#data_type_sizes) · [BigQuery Sandbox limits](https://docs.cloud.google.com/bigquery/docs/sandbox#limitations)
