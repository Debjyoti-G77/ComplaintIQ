"""Small invented analytics fixture for the source-only walkthrough."""

from .serving_analytics import Analytics, analytics_connection


def open_demo():
    connection = analytics_connection()
    try:
        connection.execute("""
            CREATE VIEW fact_complaints_daily AS SELECT * FROM (VALUES
              (DATE '2026-05-04', 'CREDIT_CARD', 'CA', 'WEB', 18, 16, 2, 0),
              (DATE '2026-05-18', 'MORTGAGE', 'TX', 'PHONE', 12, 12, 0, 0),
              (DATE '2026-06-08', 'CREDIT_CARD', 'CA', 'WEB', 24, 21, 2, 1),
              (DATE '2026-06-22', 'DEBT_COLLECTION', NULL, 'WEB', 10, 9, 1, 0),
              (DATE '2026-07-06', 'CREDIT_CARD', 'CA', 'WEB', 32, 28, 3, 1),
              (DATE '2026-07-20', 'MORTGAGE', 'TX', 'PHONE', 16, 14, 2, 0)
            ) AS sample(date_received, product, state, submission_channel, complaint_count,
                        timely_response_count, untimely_response_count, unknown_response_count)
        """)
        return Analytics(connection)
    except Exception:
        connection.close()
        raise
