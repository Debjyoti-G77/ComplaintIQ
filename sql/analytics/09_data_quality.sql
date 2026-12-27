-- Missing receipt dates are counted across the source because they cannot be assigned to a window.
WITH date_window AS (
  SELECT complaint_id, date_received, product, state, submission_channel, timely_response
  FROM `__PROJECT_ID__.__DATASET_ID__.complaints_snapshot`
  WHERE date_received >= @start_date AND date_received < @end_date
)
SELECT
  COUNT(*) AS source_row_count,
  COUNT(DISTINCT complaint_id) AS distinct_complaint_id_count,
  COUNT(complaint_id) - COUNT(DISTINCT complaint_id) AS duplicate_complaint_id_count,
  COUNT(CASE WHEN complaint_id IS NULL THEN 1 END) AS missing_complaint_id_count,
  COUNT(CASE WHEN complaint_id <= 0 THEN 1 END) AS invalid_complaint_id_count,
  COUNT(CASE WHEN product IS NULL OR TRIM(product) = '' THEN 1 END) AS missing_product_count,
  COUNT(CASE WHEN state IS NULL THEN 1 END) AS missing_state_count,
  COUNT(CASE WHEN submission_channel IS NULL THEN 1 END) AS missing_submission_channel_count,
  COUNT(CASE WHEN timely_response IS TRUE THEN 1 END) AS timely_response_count,
  COUNT(CASE WHEN timely_response IS FALSE THEN 1 END) AS untimely_response_count,
  COUNT(CASE WHEN timely_response IS NULL THEN 1 END) AS unknown_response_count,
  MIN(date_received) AS first_receipt_date,
  MAX(date_received) AS last_receipt_date,
  COUNT(DISTINCT date_received) AS observed_receipt_day_count,
  (SELECT COUNT(*) FROM `__PROJECT_ID__.__DATASET_ID__.complaints_snapshot` WHERE date_received IS NULL)
    AS snapshot_missing_receipt_date_count
FROM date_window;
