WITH totals AS (
  SELECT
    COALESCE(SUM(complaint_count), 0) AS complaint_count,
    COALESCE(SUM(timely_response_count), 0) AS timely_response_count,
    COALESCE(SUM(untimely_response_count), 0) AS untimely_response_count,
    COALESCE(SUM(unknown_response_count), 0) AS unknown_response_count
  FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
  WHERE date_received >= @start_date AND date_received < @end_date
)
SELECT
  complaint_count,
  timely_response_count,
  untimely_response_count,
  unknown_response_count,
  timely_response_count + untimely_response_count AS known_response_count,
  1.0 * timely_response_count / NULLIF(timely_response_count + untimely_response_count, 0)
    AS timely_response_rate
FROM totals;
