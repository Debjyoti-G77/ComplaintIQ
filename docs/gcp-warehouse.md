# ComplaintIQ GCP warehouse

The pipeline reads CFPB search results or verified historical ZIPs, projects controlled metadata, then stages immutable NDJSON batches in GCS for a BigQuery merge by complaint ID. Dry-run commands work locally without ADC. Cloud commands require explicit `--execute`.

## Run offline

```powershell
python -m complaintiq.warehouse_cli backfill data/historical/CCDB_Export_20_July_2026.zip --dry-run
python -m complaintiq.warehouse_cli incremental --start 2024-05-11 --through 2024-05-12 --dry-run
python -m complaintiq.warehouse_cli quality --dry-run
```

The backfill dry run exhausts the strict archive reader, verifies the provenance sidecar and checksum, checks every row, and reports counts and hashes. Incremental dry run plans a window offline. Supply `--checkpoint-through` to simulate an existing checkpoint. The quality dry run prints the target DDL and the query template. It does not estimate BigQuery bytes.

The raw export contains canonical complaint ID, receipt date, product code, state or territory code, submission-channel code, and a nullable timely-response Boolean. Only fixed categories cross the export boundary. Unknown products become `OTHER`, unknown channels become `OTHER`, and unknown states and timeliness become null. Narratives, issues, response text, company names, ZIP codes, and model artifacts stay local.

## Prerequisites for the deployment checkpoint

1. Approve the GCP project and any required billing link. Enable the Cloud Storage API (`storage.googleapis.com`) and BigQuery API (`bigquery.googleapis.com`).
2. Create two Standard Storage buckets and a BigQuery dataset in **us-central1**. Use uniform bucket-level access and public access prevention. Use one bucket for immutable batches and a separate bucket for mutable checkpoints and writer locks. The state bucket must allow replacing checkpoint objects and deleting writer locks.
3. Create the target using the DDL from `quality --dry-run`. Replace `PROJECT.DATASET.complaints` with the configured fully qualified name. The table is partitioned by receipt day and clustered on product, state, and complaint ID. The application validates this contract before loading.
4. Grant the runtime identity BigQuery Job User on the query project and BigQuery Data Editor on the warehouse dataset. On the raw bucket grant Storage Object Creator and Storage Object Viewer. On the state bucket grant Storage Object User. Also grant `storage.buckets.get` for each bucket using a narrow role. Keep administrative and bucket cleanup privileges separate. [BigQuery IAM](https://docs.cloud.google.com/bigquery/docs/access-control) · [Cloud Storage IAM](https://docs.cloud.google.com/storage/docs/access-control/iam-roles)
5. Install `requirements-gcp.txt` in the environment that will run the warehouse commands. For a local smoke test use `gcloud auth application-default login` with an authorized user or approved impersonation. For a managed runtime, attach its dedicated service identity. Configure its quota project and grant Service Usage Consumer there when needed. [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/application-default-credentials)

```powershell
$env:COMPLAINTIQ_GCP_PROJECT = 'approved-project-id'
$env:COMPLAINTIQ_GCS_BUCKET = 'approved-raw-bucket'
$env:COMPLAINTIQ_STATE_BUCKET = 'approved-state-bucket'
$env:COMPLAINTIQ_GCP_LOCATION = 'us-central1'
$env:COMPLAINTIQ_BQ_DATASET = 'complaintiq'
$env:COMPLAINTIQ_BQ_TABLE = 'complaints'
$env:COMPLAINTIQ_BQ_MAX_BYTES = '1000000000'
```

After approval, start with a one-day API run. Run quality validation, repeat an ingestion over a deliberate overlap, and compare the ID counts and watermark before widening the scope. Use the same initial `--start` value for each incremental run against this target.

```powershell
python -m complaintiq.warehouse_cli incremental --start 2024-05-11 --through 2024-05-11 --advance-days 1 --execute
python -m complaintiq.warehouse_cli quality --execute
python -m complaintiq.warehouse_cli incremental --start 2024-05-11 --through 2024-05-12 --advance-days 1 --overlap-days 1 --execute
```

## Recovery and cost

Incremental processing defaults to three days of overlap and up to seven new receipt days per run, through yesterday UTC. A successful empty search can advance the date watermark. Capped, incomplete, invalid, or failed loads leave the checkpoint in place. The reader splits oversized date ranges and streams the official filtered CSV export for receipt days above the 10,000-row JSON limit. The CSV parser retains only the six source fields needed for the warehouse. It validates headers, row shape, boundaries, IDs, and transport framing, then reconciles unique rows against explicitly exact search counts taken before and after the export. On July 13, 2026, all 21,837 rows passed those checks. [CFPB search API specification](https://github.com/cfpb/ccdb5-api/blob/main/swagger-config.yaml)

The CSV path stops above the CFPB export cap of 100,000 records or when the response breaches the 128 MiB client limit. Counts can detect truncation and changes in cardinality. The live API does not supply a shared snapshot ID across JSON and CSV requests, so equal-count replacements during retrieval are possible. Records arriving later than the overlap need a deliberate historical replay. Archive backfills leave the API watermark unchanged. [CFPB exporter](https://github.com/cfpb/ccdb5-api/blob/main/complaint_search/export.py)

GCS uploads are create-only. Replays check size, CRC32C, SHA-256 metadata, and provenance before reuse. BigQuery loads reject bad records and validate row count, schema, and uniqueness before the atomic merge. Live API rows take precedence over archive rows. Same-source batches are ordered by observation time. The project, dataset, target, and state bucket together define the writer scope. Route every writer through that same lock.

If a run is interrupted or its BigQuery outcome is unknown, read the run ID and generation from the state object's `writer.json`. Confirm that its BigQuery jobs have reached terminal states and that the writer process has exited. Then have an operator remove the lock with a generation-match precondition before retrying. Retrying from the last committed watermark is safe after a merge whose checkpoint write failed. Keep raw object deletion out of the writer identity. The merge matches IDs across receipt-date partitions to handle date corrections, so it can scan historical partitions. All queries use the configured bytes-billed limit and staging expires after one day. [Partitioned MERGE](https://docs.cloud.google.com/bigquery/docs/using-dml-with-partitioned-tables) · [BigQuery byte limits](https://docs.cloud.google.com/bigquery/docs/troubleshoot-queries#query_exceeds_maximum_bytes_billed_limit)

The Free Tier currently includes 5 GB-months of qualifying regional GCS storage and 5,000 Class A and 50,000 Class B operations per month. BigQuery includes 10 GiB of storage and 1 TiB of query processing per month. These are allowances, and usage beyond them can incur charges. Set project-scoped budget alerts before the first write. Alerts send notifications and the query byte cap applies per query. [Free Tier](https://docs.cloud.google.com/free/docs/free-cloud-features) · [Billing budgets](https://docs.cloud.google.com/billing/docs/how-to/budgets)

For cleanup, stop writers, verify no BigQuery jobs are active, and retain any checkpoint and provenance needed for recovery or audit. Remove unneeded raw objects using an administrative identity, account for soft-delete or retention policies, and remove the dataset, buckets, and runtime IAM bindings when the environment is retired.
