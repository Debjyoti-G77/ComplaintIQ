WITH distribution AS (
  SELECT
    product,
    SUM(complaint_count) AS complaint_count
  FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
  WHERE date_received >= @start_date AND date_received < @end_date
  GROUP BY product
)
SELECT
  product,
  complaint_count,
  1.0 * complaint_count / NULLIF(SUM(complaint_count) OVER (), 0) AS complaint_share
FROM distribution
ORDER BY complaint_count DESC, product ASC NULLS LAST;
