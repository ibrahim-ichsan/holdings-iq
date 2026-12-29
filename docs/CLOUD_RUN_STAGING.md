# HoldingsIQ — Cloud Run Staging & Production Deployment Runbook (Phase 2B)

> **Rollback Baseline:** Phase 2A commit `42ebab3` (lightweight non-FinBERT image, 1 vCPU / 1 GiB)
> is preserved intact in git history as a rollback option.
> **Access Policy:** Private staging deploys with `--no-allow-unauthenticated` and grants
> `roles/run.invoker` ONLY to the owner account. Public access (`allUsers`), DNS changes,
> and GitHub pushes require explicit separate owner approval after staging acceptance.

---

## 1. Recommended Staging & Production Architecture (`<PROJECT_ID>`)

### Measured Container Benchmarks (`holdingsiq-demo:phase2b`, `--network none`, CPU-only `torch==2.15.0+cpu` + baked `ProsusAI/finbert` rev `0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031`)

| Configuration | Portfolio Cold Render (FinBERT unloaded) | Streamlit Ready (`/_stcore/health`) | FinBERT Cold Load + 6 Headlines | FinBERT Warm Uncached (6 Headlines) | FinBERT Warm Cached (6 Headlines) | Peak RSS | Stability Verdict |
|---|---:|---:|---:|---:|---:|---:|---|
| `1 vCPU / 1 GiB` | `1.75 s` | `1.77 s` | `7,925 ms` | `283.0 ms` | `0.06 ms` | `896.0 MB` (`87.5%`) | **Rejected** — only `128 MB` headroom before OOM once live SEC/Yahoo JSON + concurrent WebSockets run |
| **`1 vCPU / 2 GiB` (Owner-approved smallest stable)** | `2.26–4.48 s` (boosted via `--cpu-boost`) | `1.52–3.84 s` | `8,731–12,513 ms` | **`381.2–394.9 ms`** | **`0.07 ms`** | **`895.0–895.1 MB` (`43.7%`)** | **Verified stable** — `>1.15 GiB` RAM headroom, `~45%` lower compute rate than 2 vCPU |
| `2 vCPU / 2 GiB` (Optional performance tier) | `2.06 s` | `1.27 s` | `10,304 ms` | **`171.3 ms`** | **`0.07 ms`** | **`895.2 MB` (`43.7%`)** | **Verified stable** — faster warm inference & cold start; ~1.83× higher vCPU rate under sustained load |

### Cloud Run Resource Configuration

| Setting | Value | Rationale |
|---|---|---|
| **GCP Project** | Dedicated project `<PROJECT_ID>` (`holdingsiq-portfolio`) | Dedicated project separate from Doomscroller. |
| **Region** | `europe-west1` (Belgium, EU) | EU data residency, Tier-1 Cloud Run pricing, co-located Firestore in `europe-west1`. |
| **Container & Provenance** | CPU-only `Dockerfile` (`python:3.14-slim`, non-root `app` user, `torch==2.15.0+cpu`, baked `ProsusAI/finbert`) | Prefer tagging & pushing the locally built & verified image directly to Artifact Registry after confirming git commit provenance. Clean allowlisted `.gcloudignore` protects any optional Cloud Build invocation. |
| **Billing Mode** | Request-based (`--cpu-throttling`) + startup CPU boost (`--cpu-boost`) | Zero idle compute charges when no WebSocket connections are open; `--cpu-boost` accelerates startup. |
| **Scaling** | `--min-instances=0`, `--max-instances=1` | Caps replica count and shares the read-only `market_cache` (Yahoo/SEC/News/FinBERT) across concurrent sessions. |
| **CPU & RAM** | **`--cpu=1`, `--memory=2Gi`** | Smallest verified stable allocation (`>1.15 GiB` margin above `895 MB` FinBERT peak RSS). |
| **Concurrency & WebSockets** | `--concurrency=15`, `--session-affinity`, **`--timeout=1800`** (30 min) | **Important:** Cloud Run `--timeout` is the **maximum total stream duration (active or idle)**, NOT an idle-session timeout. Live staging verified that `--timeout=300` forcibly closes active WebSockets at `301.1s`, whereas `--timeout=1800` kept an active session continuously connected past 8+ minutes with 100% state preservation. |
| **Durable Quota & Analytics Store** | Cloud Firestore (Native mode) in `europe-west1` (`HOLDINGSIQ_TELEMETRY_BACKEND=firestore`) | Atomic transactions enforce `5`/session & `50`/UTC-day Gemini limits AND durable UTC-day provider limits (**Marketaux `20`/day**, **Finnhub `500`/day**) across container restarts/scale-to-zero. Fails closed if unreachable. Zero thesis text or PII stored. |
| **Provider Rate Limits** | `HOLDINGSIQ_MARKETAUX_DAILY_LIMIT=20` (Firestore), `HOLDINGSIQ_FINNHUB_DAILY_LIMIT=500` (Firestore), `HOLDINGSIQ_FINNHUB_MINUTE_LIMIT=50` (shared per-minute window) | Protects the owner's free-tier Marketaux (25/day) and Finnhub (60/min) accounts across restarts and concurrent sessions. |
| **Secret Management** | Owner's Secret Manager secrets: `holdingsiq-gemini-api-key`, `holdingsiq-finnhub-api-key`, `holdingsiq-marketaux-api-key` | Mounted at runtime via `--set-secrets`; never baked into image, git, or plain env vars. |
| **News Feature Flags** | `HOLDINGSIQ_ENABLE_FINBERT=1`; in private staging `HOLDINGSIQ_ENABLE_FINNHUB=1` and `HOLDINGSIQ_ENABLE_MARKETAUX=1` (independently toggleable for future public-release approval) | Independent flags allow disabling either feed in 1 command without rebuilding. |
| **Runtime Service Account** | `holdingsiq-run-sa@<PROJECT_ID>.iam.gserviceaccount.com` | Least-privilege IAM: `roles/secretmanager.secretAccessor` scoped **per-secret only** + `roles/datastore.user` for Firestore. |
| **SEC EDGAR Identity** | `HoldingsIQ Portfolio Demo <OWNER_EMAIL>` | Passed as runtime env var `EDGAR_IDENTITY` (SEC Fair Access requirement). |
| **Private Staging Access** | `--no-allow-unauthenticated` + `roles/run.invoker` for `user:<OWNER_EMAIL>` ONLY | Verified via authenticated `gcloud run services proxy`. |

---

## 2. WebSocket Stream Timeout, Cost Controls & Spend Caps

### Cloud Run `--timeout` Reality (NOT an Idle-Session Timeout)
On Cloud Run, `--timeout` is the **maximum total duration of any HTTP request or WebSocket connection**, whether the visitor is actively clicking or idle.
- Streamlit keeps a persistent WebSocket (`/_stcore/stream`) open per browser tab. Under request-based billing, Cloud Run bills the container while any WebSocket stream is open.
- A `--timeout=300` setting does **not** measure idleness — it forcibly closes even an active visitor's WebSocket at 5 minutes (`300s`). Raising `--timeout` (e.g. to `900s`–`1800s`) avoids interrupting an active evaluator mid-review, while Streamlit's client-side reconnect + Cloud Run `--session-affinity` handle reconnects once the stream ceiling is reached.
- Even with `--max-instances=1`, 24/7 continuous WebSocket occupancy on `1 vCPU / 2 GiB` in `europe-west1` would reach `~€69/month` gross before free tier. Request-based billing + `--max-instances=1` keep typical demo traffic near `€0–€1/month`, but **do not by themselves enforce a hard monthly ceiling**.

### Strict Distinction Between Spend Caps and Budget Alerts

> **Critical:** A Cloud Billing **budget alert** sends email/Pub/Sub notifications — it is **NOT a hard spending cap** and does not stop billing automatically unless paired with an explicit cap or shutdown control. Likewise, a **Cloud Run service spend cap** applies only to Cloud Run and does **not** cover unrelated GCP services (such as Gemini API, Artifact Registry, Firestore, or Cloud Build).

| Control Layer | Scope | Target Amount | Enforcement Mechanism |
|---|---|---:|---|
| **1. Cloud Run Service Spend Cap** | **Cloud Run service ONLY** (does not cover Gemini, Firestore, or Artifact Registry) | **€10 / month** | Cloud Run-scoped billing budget (€10, alerts at 50/80/100%) + immediate emergency shutdown (`remove-iam-policy-binding allUsers` or `gcloud run services delete`). Optional Pub/Sub Cloud Function automates shutdown at 100%. |
| **2. Gemini Project Spend Cap** | **Gemini API (`generativelanguage.googleapis.com`) ONLY** | **€3 / month** | Google AI Studio monthly spend cap (experimental; ~10-min enforcement latency, may overshoot slightly) + durable Firestore app limits (`5/session`, `50/UTC-day`, max 4,000 input chars, 512 output tokens, max 1 retry — estimated token costs are indicative only, NOT a guaranteed monetary limit) + 1-command `HOLDINGSIQ_AI_DISABLED=1` kill switch. |
| **3. Overall GCP Project Budget Alert** | **Entire GCP project (`<PROJECT_ID>`)** across all billable services | **€15 / month** | Cloud Billing project budget **alert** at 50% (€7.50), 80% (€12.00), and 100% (€15.00). **Notification only — not a hard cap.** |

### Itemized Typical Monthly Cost Estimate (`europe-west1`, `1 vCPU / 2 GiB`, `min=0, max=1`)

| Component | Free Tier / Unit Price | Typical Demo (50–300 visits/mo) | Control Layer |
|---|---|---:|---|
| **Cloud Run (`1 vCPU / 2 GiB`, request-based)** | 180k vCPU-s + 360k GiB-s + 2M req/mo free (~50 active hrs/mo) | **€0.00 – €0.50** | Cloud Run €10/mo spend cap + shutdown |
| **Cloud Firestore (Native, `europe-west1`)** | 50k reads, 20k writes, 1 GiB/day free | **€0.00** | Project €15/mo budget alert |
| **Artifact Registry (`~1.2 GB` compressed)** | 0.5 GB free; \$0.10/GB-mo above | **~€0.07** | Project €15/mo budget alert (keep latest 2 tags) |
| **Secret Manager (3 secrets)** | 6 active versions + 10k accesses/mo free | **€0.00** | Project €15/mo budget alert |
| **Gemini API (`gemini-3.5-flash-lite`)** | \$0.30/1M in, \$2.50/1M out | **€0.05 – €0.40** | Separate Gemini €3/mo cap + Firestore `50/day` + `HOLDINGSIQ_AI_DISABLED=1` |
| **Yahoo Finance, SEC EDGAR, Finnhub, Marketaux, CPU FinBERT** | Free tier / local CPU | **€0.00** | Durable Firestore quotas (Marketaux `20/day`, Finnhub `500/day` + `50/min`) |

---

## 3. Private Staging Deployment (Direct Local Image Push Preferred)

Use `deploy/cloudrun-staging.ps1` (Windows PowerShell) or `deploy/cloudrun-staging.sh` (Bash). Both default to pushing the locally built, provenance-verified Docker image (`holdingsiq-demo:phase2b`) directly to Artifact Registry rather than uploading the working tree to Cloud Build:

```powershell
# PowerShell example (private staging with owner's Finnhub + Marketaux credentials):
.\deploy\cloudrun-staging.ps1 `
  -ProjectId "<PROJECT_ID>" `
  -OwnerEmail "<OWNER_EMAIL>" `
  -EdgarIdentity "HoldingsIQ Portfolio Demo <OWNER_EMAIL>" `
  -EnableFinnhub -EnableMarketaux
```

Open an authenticated private tunnel locally:
```bash
gcloud run services proxy holdingsiq-staging \
  --project="<PROJECT_ID>" \
  --region="europe-west1" \
  --port=8080
```

---

## 4. Rollback & Emergency Shutdown Controls

1. **Instant Rollback to Previous Working Revision (or Phase 2A `42ebab3` lightweight image):**
   ```bash
   gcloud run revisions list --service=holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1
   gcloud run services update-traffic holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1 --to-revisions="<REVISION>=100"
   ```
2. **Instant Gemini AI Kill Switch (0 rebuild; live market data & rules stay online):**
   ```bash
   gcloud run services update holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1 --update-env-vars="HOLDINGSIQ_AI_DISABLED=1"
   ```
3. **Disable Finnhub, Marketaux, or FinBERT Independently (0 rebuild):**
   ```bash
   gcloud run services update holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1 --update-env-vars="HOLDINGSIQ_ENABLE_FINNHUB=0,HOLDINGSIQ_ENABLE_MARKETAUX=0"
   ```
4. **Revoke Public Access (if ever promoted later) or Full Service Teardown (stops all Cloud Run spend):**
   ```bash
   gcloud run services remove-iam-policy-binding holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1 --member="allUsers" --role="roles/run.invoker"
   gcloud run services delete holdingsiq-staging --project="<PROJECT_ID>" --region=europe-west1 --quiet
   ```
