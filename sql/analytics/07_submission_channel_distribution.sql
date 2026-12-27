WITH distribution AS (
  SELECT
    submission_channel,
    SUM(complaint_count) AS complaint_count
  FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
  WHERE date_received >= @start_date AND date_received < @end_date
  GROUP BY submission_channel
)
SELECT
  submission_channel,
  complaint_count,
  1.0 * complaint_count / NULLIF(SUM(complaint_count) OVER (), 0) AS complaint_share
FROM distribution
ORDER BY complaint_count DESC, submission_channel ASC NULLS LAST;
