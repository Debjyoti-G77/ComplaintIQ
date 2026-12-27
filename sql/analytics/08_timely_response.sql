WITH by_product AS (
  SELECT
    product,
    SUM(complaint_count) AS complaint_count,
    SUM(timely_response_count) AS timely_response_count,
    SUM(untimely_response_count) AS untimely_response_count,
    SUM(unknown_response_count) AS unknown_response_count
  FROM `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily`
  WHERE date_received >= @start_date AND date_received < @end_date
  GROUP BY product
)
SELECT
  *,
  timely_response_count + untimely_response_count AS known_response_count,
  1.0 * timely_response_count / NULLIF(timely_response_count + untimely_response_count, 0)
    AS timely_response_rate
FROM by_product
ORDER BY product;
