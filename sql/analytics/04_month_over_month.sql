-- Supply date bounds on the first of a month for full-month comparisons.
WITH monthly AS (
  SELECT
    DATE_TRUNC(date_received, MONTH) AS month_start,
    SUM(complaint_count) AS complaint_count
  FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
  WHERE date_received >= @start_date AND date_received < @end_date
    AND @start_date = DATE_TRUNC(@start_date, MONTH)
    AND @end_date = DATE_TRUNC(@end_date, MONTH)
  GROUP BY month_start
), indexed AS (
  SELECT
    month_start,
    complaint_count,
    12 * EXTRACT(YEAR FROM month_start) + EXTRACT(MONTH FROM month_start) AS month_index
  FROM monthly
)
SELECT
  current_month.month_start,
  current_month.complaint_count,
  previous_month.complaint_count AS previous_complaint_count,
  current_month.complaint_count - previous_month.complaint_count AS complaint_count_change,
  1.0 * (current_month.complaint_count - previous_month.complaint_count)
    / NULLIF(previous_month.complaint_count, 0) AS complaint_change_rate
FROM indexed AS current_month
LEFT JOIN indexed AS previous_month
  ON previous_month.month_index = current_month.month_index - 1
ORDER BY current_month.month_start;
