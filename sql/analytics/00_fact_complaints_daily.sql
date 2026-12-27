CREATE OR REPLACE VIEW `__PROJECT_ID__.__DATASET_ID__.fact_complaints_daily` AS
SELECT
  date_received,
  product,
  state,
  submission_channel,
  COUNT(*) AS complaint_count,
  COUNT(CASE WHEN timely_response IS TRUE THEN 1 END) AS timely_response_count,
  COUNT(CASE WHEN timely_response IS FALSE THEN 1 END) AS untimely_response_count,
  COUNT(CASE WHEN timely_response IS NULL THEN 1 END) AS unknown_response_count
FROM `__PROJECT_ID__.__DATASET_ID__.complaints_snapshot`
GROUP BY date_received, product, state, submission_channel;
