# ComplaintIQ visual walkthrough

## Public deployment

![Hosted overview with the complaint total, monthly trend, product distribution and regional breakdown](images/public-analytics.png)

The public site serves the approved May–July 2026 aggregates and the Technical Evidence page. Open the trend and distribution data tables for accessible numerical values. [Live dashboard](https://complaintiq-ro57.onrender.com/) · [Technical Evidence](https://complaintiq-ro57.onrender.com/#evidence)

## Local complaint classification

![Local classifier routing a synthetic duplicate credit-card charge to Credit card, with calibrated confidence and review-policy status](images/local-classifier.png)

This is the built-in synthetic card-charge example. Its displayed confidence applies to the example. The held-out benchmark and human-review policy are documented separately. [Model benchmark and limitations](final-ml-benchmark.md)

## Local analytics assistant

![Local assistant showing overall complaint KPIs, the known-response denominator, cited sources and the two executed read-only tools](images/local-assistant.png)

Local Qwen3 and LangGraph executed the native KPI and knowledge retrieval tools. The featured answer uses the full-period public KPI scope and published interpretation guidance. [Assistant architecture](assistant.md) · [MCP transport](mcp.md)

## Local Power BI report

The Desktop report has an executive overview and a separate response and data-quality page. No Power BI capture is included in this gallery. The SQL measures and model are documented in the analytics guide. [Power BI model and metrics](analytics.md)
