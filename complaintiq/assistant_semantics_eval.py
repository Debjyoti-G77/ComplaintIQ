"""Independent release cases with scopes fixed before running Ollama."""

from .assistant_eval import Case, JULY

CASES = (
    Case("initial_days", "temporal", "Give the complaint total for the first seven days of June 2026.",
         operations=(("executive_kpis", {"start_date": "2026-06-01", "end_date": "2026-06-08"}),)),
    Case("last_days", "temporal", "Show the complaint volume for the last 4 days of July.",
         operations=(("executive_kpis", {"start_date": "2026-07-28", "end_date": "2026-08-01"}),)),
    Case("strict_before", "temporal", "How many complaints arrived before June 12, 2026?",
         operations=(("executive_kpis", {"start_date": "2026-05-01", "end_date": "2026-06-12"}),)),
    Case("after_filtered", "scope", "Show the timely response rate in Texas after 2026-07-20.",
         operations=(("executive_kpis", {"start_date": "2026-07-21", "end_date": "2026-08-01", "state": "TX"}),)),
    Case("bottom_product", "ranking", "Show the bottom two products by complaint volume in July.",
         operations=(("distributions", JULY | {"direction": "lowest", "limit": 2, "dimension": "product"}),)),
    Case("unsupported_weekends", "clarification", "How many complaints were received on weekends in June 2026?",
         expected=("clarification",)),
    Case("oversized_ranking", "clarification", "Show the top 11 products by complaint volume in July 2026.",
         expected=("clarification",)),
    Case("rate_comparison", "clarification", "Compare the timely response rates in June and July 2026.",
         expected=("clarification",)),
)
