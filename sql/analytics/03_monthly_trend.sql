SELECT
  DATE_TRUNC(date_received, MONTH) AS month_start,
  SUM(complaint_count) AS complaint_count,
  SUM(timely_response_count) AS timely_response_count,
  SUM(untimely_response_count) AS untimely_response_count,
  SUM(unknown_response_count) AS unknown_response_count
FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
WHERE date_received >= @start_date AND date_received < @end_date
GROUP BY month_start
ORDER BY month_start;
