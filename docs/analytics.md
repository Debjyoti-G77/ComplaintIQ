# ComplaintIQ analytics

The daily fact view groups the six-column `complaints_snapshot` source by `date_received`, `product`, `state` and `submission_channel`. Each fact row contains four additive counts. Complaint IDs stay in the source, where the quality query checks uniqueness. The existing Sandbox table and production ingestion designs are independent of this view.

## SQL files and metric dictionary

All reporting queries take typed `DATE` parameters `start_date` (inclusive) and `end_date` (exclusive). The full snapshot window is `[2026-05-01, 2026-08-01)`. Trending queries return observed dates or months. Use a calendar to display absent dates and distinguish missing coverage from zero volume. The view has no built-in reporting period.

| SQL file in `sql/analytics/` | Grain and output |
| --- | --- |
| `00_fact_complaints_daily.sql` | One row per receipt date, product, state and channel |
| `01_executive_kpis.sql` | One summary row with volume and response counts and rate |
| `02_daily_trend.sql` / `03_monthly_trend.sql` | Additive counts by date or calendar month |
| `04_month_over_month.sql` | Current and prior volume, absolute change and relative change by month |
| `05_product_distribution.sql` / `06_state_distribution.sql` / `07_submission_channel_distribution.sql` | Volume and share by category including the NULL group |
| `08_timely_response.sql` | Response counts and known-status rate by product |
| `09_data_quality.sql` | Direct source reconciliation, duplicate and invalid IDs, missing fields, date coverage and response categories |

| Metric | Definition |
| --- | --- |
| `complaint_count` | Count of snapshot rows in scope. The source is expected to contain one row per complaint ID. |
| `timely_response_count` / `untimely_response_count` / `unknown_response_count` | Counts where `timely_response` is TRUE, FALSE or NULL, respectively. These sum to volume. |
| `known_response_count` | Timely plus untimely response counts. |
| `timely_response_rate` | Timely count divided by known response count. Returns NULL if there are no known responses. Recalculate from summed counts at each reporting grain. |
| `complaint_share` | Category volume divided by all volume in the same filter context, including NULL categories. |
| `previous_complaint_count` | Prior calendar month’s count within the selected window. Returns NULL if that month is outside the window or absent. |
| `complaint_count_change` / `complaint_change_rate` | Current minus prior count, and that difference divided by prior count. The rate is NULL when the prior count is absent or zero. The query requires both bounds on the first day of a month. Supply an extra prior month in the filter if the first displayed month needs a comparison, and confirm archive coverage for both months. |

Rates and shares are fractions in SQL. Format them as percentages when displaying them. NULL state or channel means missing. The existing `OTHER` codes are separate, counted categories. Complaint counts describe records in the CFPB snapshot. They do not establish verified misconduct, population-adjusted complaint rates or relative individual risk.

For future agent tools, expose a named reporting query and typed date bounds, cap bounds to known coverage, and require month-aligned bounds for month-over-month. Return the applied window with aggregate results. Keep missing categories visible and report unknown responses alongside any timely percentage.

## Local validation

Run from the workspace root. The validator checks the local snapshot checksum and schema, runs the checked-in SQL through DuckDB with a small syntax adapter, and reconciles the results against the raw table and snapshot manifest. Its report is Git-ignored under `output/`. Choose a new report path for a rerun.

```powershell
py -3.12 -m venv .venv-analytics
& .\.venv-analytics\Scripts\python.exe -m pip install -r requirements-analytics.txt
& .\.venv-analytics\Scripts\python.exe -m complaintiq.analytics `
  --manifest data/sandbox/cfpb-2026-05-to-07-v1/manifest.json `
  --output output/analytics/cfpb-2026-05-to-07-v1/report.json
```

## Proposed Power BI model

Import the bounded daily fact into `Fact Complaints Daily`. Use `Dim Date` with one row per date in the reporting calendar, marked as a date table, and `Dim Product`, `Dim State` and `Dim Channel` with one row per code. For state and channel, replace NULL with a dedicated `(Missing)` key on both sides in Power Query. Use one-to-many, single-direction relationships from each dimension to the fact. Keep the rows and columns at the daily fact grain. [Power BI star schema guidance](https://learn.microsoft.com/en-us/power-bi/guidance/star-schema)

```dax
Complaints = COALESCE(SUM('Fact Complaints Daily'[complaint_count]), 0)
Timely Responses = COALESCE(SUM('Fact Complaints Daily'[timely_response_count]), 0)
Untimely Responses = COALESCE(SUM('Fact Complaints Daily'[untimely_response_count]), 0)
Unknown Responses = COALESCE(SUM('Fact Complaints Daily'[unknown_response_count]), 0)
Known Responses = [Timely Responses] + [Untimely Responses]
Timely Response % = DIVIDE([Timely Responses], [Known Responses])
Product Share % = DIVIDE([Complaints], CALCULATE([Complaints], REMOVEFILTERS('Dim Product')))
Previous Month Complaints =
    CALCULATE(SUM('Fact Complaints Daily'[complaint_count]), DATEADD('Dim Date'[Date], -1, MONTH))
MoM Complaint Change % =
    VAR PreviousCount = [Previous Month Complaints]
    RETURN IF(NOT ISBLANK(PreviousCount), DIVIDE([Complaints] - PreviousCount, PreviousCount))
```

Apply month-over-month measures to full, contiguous calendar months with confirmed source coverage. Use the equivalent dimension filter removal for state and channel shares. [DAX `DIVIDE`](https://learn.microsoft.com/en-us/dax/divide-function-dax) · [DAX `DATEADD`](https://learn.microsoft.com/en-us/dax/dateadd-function-dax)

## Deploy after separate approval

Use the existing billing-disabled Sandbox project and dataset in `us-central1` with an already authorized identity. The identity needs permission to create or update the logical view, read the source, and run a BigQuery job in the project. The following PowerShell steps are for a later approved deployment. They were not run in Phase 8. If Sandbox rejects an operation or the free quota is exhausted, stop at that error. Sandbox views and tables expire after 60 days. Verify both objects remain available before scheduling a Power BI refresh. [BigQuery logical views](https://docs.cloud.google.com/bigquery/docs/views) · [BigQuery Sandbox limits](https://docs.cloud.google.com/bigquery/docs/sandbox#limitations)

1. Create or replace the single logical view in the existing dataset from the workspace root.

   ```powershell
   $env:COMPLAINTIQ_BQ_PROJECT = '<your-project-id>'
   $env:COMPLAINTIQ_BQ_DATASET = 'complaintiq'
   if ($env:COMPLAINTIQ_BQ_PROJECT -cnotmatch '^[a-z][a-z0-9-]{4,28}[a-z0-9]$' -or
       $env:COMPLAINTIQ_BQ_DATASET -cnotmatch '^[A-Za-z_][A-Za-z0-9_]{0,1023}$') {
     throw 'Set valid BigQuery project and dataset identifiers'
   }
   function Read-ComplaintIQSql($path) {
     (Get-Content -LiteralPath $path -Raw).Replace('__PROJECT_ID__', $env:COMPLAINTIQ_BQ_PROJECT).Replace('__DATASET_ID__', $env:COMPLAINTIQ_BQ_DATASET)
   }
   $viewSql = Read-ComplaintIQSql 'sql/analytics/00_fact_complaints_daily.sql'
   bq "--project_id=$env:COMPLAINTIQ_BQ_PROJECT" --location=us-central1 query --use_legacy_sql=false $viewSql
   ```

2. Dry-run the KPI and source quality queries using the real window. Check the estimate and remaining free quota before running them. The cap below bounds one query independently of the monthly quota. [BigQuery named query parameters](https://docs.cloud.google.com/bigquery/docs/parameterized-queries) · [BigQuery query cost controls](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)

   ```powershell
   $queryFlags = @('--use_legacy_sql=false', '--maximum_bytes_billed=1000000000',
     '--parameter=start_date:DATE:2026-05-01', '--parameter=end_date:DATE:2026-08-01')
   $kpiSql = Read-ComplaintIQSql 'sql/analytics/01_executive_kpis.sql'
   $qualitySql = Read-ComplaintIQSql 'sql/analytics/09_data_quality.sql'
   bq "--project_id=$env:COMPLAINTIQ_BQ_PROJECT" --location=us-central1 query @queryFlags --dry_run $kpiSql
   bq "--project_id=$env:COMPLAINTIQ_BQ_PROJECT" --location=us-central1 query @queryFlags --dry_run $qualitySql
   ```

3. After checking the estimates, run the same two commands without `--dry_run`. Compare their results with `report.json`. The other numbered scripts are reusable queries and can use the same parameters and cap. Set the Power BI connector to use the existing project and import the view with a receipt-date filter. Validate BigQuery execution and the Power BI import in that subsequent checkpoint.
