# Render handoff

## Hosted verification

The [public service](https://complaintiq-ro57.onrender.com/) passed a bounded smoke check. The first observed GET of the overview returned HTTP 200 in 0.629 s. The idle state before this request was unknown, so this is an observed response time rather than a measured cold start.

| Check | Observed |
| --- | --- |
| Health and readiness | Both HTTP 200. Analytics ready, inference disabled. |
| Executive KPIs | 1,912,770 complaints, 1,904,324 timely responses, 8,446 untimely responses, 0 unknown statuses, 99.56% timely among known statuses, and 2,339 records missing state. |
| Monthly counts | May 619,940, June 620,794, July 672,036. |
| Fixed distributions | 11 products, 6 geographic groups, and 4 channels. Each distribution reconciled to 1,912,770. |
| Restricted routes | State filter and daily trend returned HTTP 422. Classifier and assistant returned HTTP 503. |
| Browser | Headless Edge rendered the Overview and Technical Evidence at desktop and 390 px mobile widths. No horizontal page overflow at mobile width. |

The [Linux container check](https://github.com/Debjyoti-G77/ComplaintIQ/actions/runs/52107708212) separately observed 1.43 s to readiness, 56.14 MiB peak including the probe, and 24 successful requests with up to six in flight under a 512 MiB limit. It confirmed a clean shutdown with no OOM. These are CI measurements. The hosted check measured individual HTTP responses only. On Render Free, a request after inactivity can take roughly 50 seconds or more as the service wakes.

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
