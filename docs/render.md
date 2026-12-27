# Render handoff

This handoff is for a public portfolio demo. The public Docker target embeds exactly the approved 4,362-byte `public-data/aggregate.json`, SHA-256 `40078113ee06224287e73572ea3b20efac208802c891b0f037dc84e9188d5499`. The build generates its verification manifest and checks both disclosure schema and KPI reconciliation. The release contains fixed May–July 2026 aggregates derived from the verified CFPB metadata-only snapshot. It exposes monthly trends and separate full-period product, Census region and submission-channel distributions. It excludes row identifiers and text, daily cells, and joint breakdowns. [Disclosure review](release.md)

## Manual deployment settings

When authorized to create a service, open the Render dashboard and choose **New → Web Service → Public Git Repository**. Use the public URL directly, with no GitHub credential or private repository access. Confirm these settings before creating the service.

| Setting | Value |
| --- | --- |
| Repository | `https://github.com/Debjyoti-G77/ComplaintIQ` |
| Branch | `main` |
| Name | `complaintiq` or an available variation |
| Runtime | Docker |
| Region | Oregon, if available |
| Root directory and Docker build context | Repository root |
| Dockerfile path | `./Dockerfile` |
| Docker command | Leave blank to use the Dockerfile command |
| Instance | **Free**, 512 MB. Confirm $0 before creating. |
| Port | Render supplies `PORT`, normally `10000`. No override needed. |
| Health Check Path | `/ready` |
| Auto-Deploy | **Off**. The public Git URL method is manual. |
| Environment variables, secrets, disks, databases | Leave empty |

After approval, choose the CI-verified commit and use the manual deploy flow. Check `/health`, `/ready`, the dashboard and `/v1/analytics/kpis`. Expected public totals are 1,912,770 complaints, 8,446 untimely responses, 99.56% timely and 2,339 missing states. Filtered requests and daily trends are rejected. Classification and assistant requests return HTTP 503 in public mode. Platform logs should show a single worker with no model or database startup. Observe memory and real first-request latency before sharing the service URL. [Render web services](https://render.com/docs/web-services) · [Docker on Render](https://render.com/docs/docker) · [Health checks](https://render.com/docs/health-checks) · [Manual deploys](https://render.com/docs/deploys)

Use an account or workspace without a payment method. If Render requests a payment method, paid plan or trial, stop. Leave quotas in place and accept suspension if free allowances run out. Free web services have workspace-level limits and can spin down after 15 minutes idle. The next request can take around a minute. CI startup and memory cover the Linux image, with different CPU and platform conditions from Render. [Free service limits](https://render.com/docs/free) · [Compute plans](https://render.com/docs/compute-plans)

## Public request controls

One non-root worker binds to `0.0.0.0:$PORT`. Public requests have a concurrency ceiling, bounded backlog, short keep-alive, a 2 KiB query-string cap, and a bounded incomplete HTTP event buffer. Disabled POST handlers return before reading their bodies. Responses come from a small fixed artifact, with no inference or database calls. These measures bound app work. They do not enforce per-client quotas or replace platform-level traffic controls. Verify actual host behavior under a small bounded load during the authorized deployment.
