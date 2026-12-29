# HoldingsIQ — Phase 2C Public Launch, Custom Domain, Rollback & Shutdown Runbook

> **Hard Launch Gate:** Do **NOT** run any public-access (`allUsers`), DNS, or `git push`
> command in this runbook until:
> 1. All `Must` cases in the owner UAT workbook (`UAT-01`–`UAT-19` & `ENG-01`–`ENG-09`) pass,
> 2. Public provider scope (especially Finnhub & Marketaux public usage rights) is explicitly approved, and
> 3. The owner gives explicit authorization to launch.

---

## 1. Infrastructure Reuse (Zero Duplicate Paid Resources)

Public launch **reuses the existing verified private staging infrastructure** in-place — no second Cloud Run service, Firestore database, Artifact Registry repo, or Secret Manager secret is required:

- **GCP Project:** `$PROJECT_ID` (dedicated HoldingsIQ project, separate from Doomscroller)
- **Region:** `europe-west1` (Belgium, EU)
- **Cloud Run Service:** `holdingsiq-staging` (1 vCPU, 2 GiB RAM, `min=0`, `max=1`, `concurrency=15`, `timeout=1800`, `--cpu-throttling`, `--cpu-boost`, `--session-affinity`)
- **Firestore Native:** `(default)` in `europe-west1` (`freeTier: true`)
- **Artifact Registry:** `europe-west1-docker.pkg.dev/$PROJECT_ID/holdingsiq`
- **Runtime Service Account:** `holdingsiq-run-sa@$PROJECT_ID.iam.gserviceaccount.com` (least-privilege `roles/datastore.user` + per-secret `roles/secretmanager.secretAccessor`)

---

## 2. Public Provider Scope & Attribution Gate (`ENG-08`)

> **Important:** Successful operation in **private staging** using the owner's credentials does **NOT** establish public-launch usage rights for third-party APIs. Each external provider stays behind an independent feature flag and must be explicitly approved for public visitors before granting `allUsers`.

| Provider / Model | Independent Flag | License / Usage Basis | Attribution Required | Public Launch Decision Required |
|---|---|---|---|---|
| **SEC EDGAR (`data.sec.gov`)** | `HOLDINGSIQ_ENABLE_EDGAR=1` | U.S. federal public-domain filings under SEC Fair Access (`EDGAR_IDENTITY` header, ≤ 10 req/s, caching) | Source label + SEC filing links | Approved (keep `1`) |
| **Yahoo Finance (`yfinance`)** | `HOLDINGSIQ_ENABLE_LIVE_DATA=1` | Owner-approved for public portfolio demo following legal practitioner consultation | Source & timestamp labels; offline toggle | Approved (keep `1`) |
| **`ProsusAI/finbert` (CPU, rev `0bc2ac10`)** | `HOLDINGSIQ_ENABLE_FINBERT=1` | **`CC-BY-NC-SA-4.0`** (strictly non-commercial portfolio demo; NOT MIT-licensed; baked at build time) | ProsusAI + Preetham Fernandes + `CC-BY-NC-SA-4.0` notice in News tab & `THIRD_PARTY_NOTICES.md` | Approved for non-commercial demo (keep `1`) |
| **Google Gemini API (`gemini-3.5-flash-lite`)** | `HOLDINGSIQ_AI_DISABLED=0` (consent-gated) | Paid/free-tier API with explicit revocable visitor consent, server-side key, Firestore `5/session` & `50/UTC-day` quotas | Onboarding data disclosure (`v2026-12-28-v1`) | Approved with €3 AI Studio cap (keep `0`) |
| **Finnhub (Company News)** | `HOLDINGSIQ_ENABLE_FINNHUB` | Owner's free-tier account (`500/day` Firestore cap, `50/min` shared cap) | Source, date, publisher link + Preetham credit | **OWNER GATE:** Confirm public-redistribution rights or set `=0` before `allUsers` |
| **Marketaux (Industry News)** | `HOLDINGSIQ_ENABLE_MARKETAUX` | Owner's free-tier account (`20/day` Firestore cap vs 25/day plan) | Source, date, publisher link + Preetham credit | **OWNER GATE:** Confirm public-redistribution rights or set `=0` before `allUsers` |

---

## 3. Public Release Procedure (Run Only After Explicit Owner Sign-Off)

```bash
export PROJECT_ID="<PROJECT_ID>"
export REGION="europe-west1"
export SERVICE="holdingsiq-staging"
```

### Step 3.1 (Optional) Adjust Public News Provider Flags Before Opening Public Access
If Finnhub and/or Marketaux should be disabled for public visitors (while keeping Yahoo Finance, SEC EDGAR, FinBERT, and Gemini active):
```bash
gcloud run services update "${SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --update-env-vars="HOLDINGSIQ_ENABLE_FINNHUB=0,HOLDINGSIQ_ENABLE_MARKETAUX=0"
```

### Step 3.2 Enable Public Unauthenticated Access (`allUsers`)
```bash
gcloud run services add-iam-policy-binding "${SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --member="allUsers" \
  --role="roles/run.invoker"
```

### Step 3.3 Post-Launch Smoke Check
1. Open the public service URL (or `https://holdingsiq.ibrahimichsan.app` after Step 4) in an **incognito** window without `gcloud run services proxy`.
2. Confirm onboarding renders (`HTTP 200`), decline AI works, live Yahoo/SEC Portfolio & `All theses` (leftmost Action column) work, and `AI consent` + `Withdraw AI consent` work cleanly.

---

## 4. Custom Domain Configuration (`holdingsiq.ibrahimichsan.app`)

Cloud Run Domain Mappings in `europe-west1` provide free Google-managed TLS certificates with **zero extra load-balancer cost** (preserving the existing service without provisioning a paid Global External Application Load Balancer).

### Step 4.1 Verify Domain Ownership for `ibrahimichsan.app` (Required Prerequisite)
Read-only audit (`gcloud domains list-user-verified`) confirmed `ibrahimichsan.app` is **not yet verified** under the owner's Google account. Verify the apex domain once:
1. Open **Google Search Console** (`https://search.google.com/search-console`) signed in as the project owner, add Domain property **`ibrahimichsan.app`**, and copy the `google-site-verification=...` `TXT` record.
2. Add that `TXT` record at your DNS registrar for `ibrahimichsan.app` and click **Verify**.
3. Confirm via CLI:
   ```bash
   gcloud domains list-user-verified --project="${PROJECT_ID}"
   ```
   (`ibrahimichsan.app` must appear in the list.)

### Step 4.2 Map `holdingsiq.ibrahimichsan.app` to `holdingsiq-staging`
- **Option A — Cloud Console (no `gcloud beta` install required):**
  Go to *Cloud Run → Manage Custom Domains → Add Mapping* → select service `holdingsiq-staging` (`europe-west1`) → select verified domain `ibrahimichsan.app` → enter subdomain **`holdingsiq`** → continue and copy the DNS record shown.
- **Option B — CLI (requires `gcloud components install beta` once in an elevated Cloud SDK shell):**
  ```bash
  gcloud beta run domain-mappings create \
    --service="${SERVICE}" \
    --domain="holdingsiq.ibrahimichsan.app" \
    --region="${REGION}" \
    --project="${PROJECT_ID}"
  ```

### Step 4.3 Add DNS Record at Registrar
Create the `CNAME` record for the `holdingsiq` subdomain (do **not** modify unrelated apex or sibling records):
- **Type:** `CNAME`
- **Host / Name:** `holdingsiq`
- **Target / Value:** `ghs.googlehosted.com.` (confirm exact value returned by Step 4.2)
- **TTL:** `300` (or Auto)

### Step 4.4 Verify Managed TLS Certificate Provisioning
Google-managed TLS typically provisions within 15–60 minutes after DNS propagates:
```bash
gcloud beta run domain-mappings describe \
  --domain="holdingsiq.ibrahimichsan.app" \
  --region="${REGION}" \
  --project="${PROJECT_ID}"
```
Wait until `CertificateProvisioned` and `DomainRoutable` are both `True`, then verify `https://holdingsiq.ibrahimichsan.app/_stcore/health` returns `200 ok` with a valid TLS certificate.

---

## 5. Rollback Procedures

1. **Instant Rollback to Previous Working Cloud Run Revision (Zero Rebuild):**
   ```bash
   gcloud run revisions list --service="${SERVICE}" --project="${PROJECT_ID}" --region="${REGION}"
   gcloud run services update-traffic "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" \
     --to-revisions="<PREVIOUS_REVISION_NAME>=100"
   ```
2. **Fallback to Phase 2A Lightweight Non-FinBERT Baseline (`42ebab3`):**
   Commit `42ebab3797e26e8b8742ef351d2a655c08f4c237` is preserved in git history (`1 vCPU / 1 GiB`, zero PyTorch/FinBERT dependencies). If FinBERT must ever be removed completely, check out `42ebab3` into a temporary worktree, build & push a tagged image (`:phase2a-rollback`), and deploy it to `${SERVICE}` at `--cpu=1 --memory=1Gi`.
3. **Disable FinBERT Without Rebuilding (Degrades Honestly to "Not scored"):**
   ```bash
   gcloud run services update "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" \
     --update-env-vars="HOLDINGSIQ_ENABLE_FINBERT=0"
   ```

---

## 6. Emergency Shutdown Controls

1. **Pause Gemini AI Only (1 Command, Zero Rebuild; Live Market Data & Rules Stay Online):**
   ```bash
   gcloud run services update "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" \
     --update-env-vars="HOLDINGSIQ_AI_DISABLED=1"
   ```
2. **Disable News Feeds Only (Zero Rebuild):**
   ```bash
   gcloud run services update "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" \
     --update-env-vars="HOLDINGSIQ_ENABLE_FINNHUB=0,HOLDINGSIQ_ENABLE_MARKETAUX=0"
   ```
3. **Immediate Private Lockdown (Revoke Public Access; Owner Proxy Still Works):**
   ```bash
   gcloud run services remove-iam-policy-binding "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" \
     --member="allUsers" --role="roles/run.invoker"
   ```
4. **Full Service Teardown (Stops All Ongoing Cloud Run Compute Spend):**
   ```bash
   gcloud run services delete "${SERVICE}" \
     --project="${PROJECT_ID}" --region="${REGION}" --quiet
   ```

---

## 7. Cost Controls & Monitoring Caveats (`ENG-09`)

- **Cloud Run Service Spend Cap (`HoldingsIQ`):** **€10/month** scoped to Cloud Run (`services/152E-C115-5142`) ONLY — does **not** cover Gemini API, Firestore, or Artifact Registry.
- **Gemini Provider Spend Cap (Google AI Studio):** **€3/month** configured on `holdingsiq-portfolio` (owner-confirmed 29 Dec 2026). Note that Google's monthly spend cap is experimental with **~10-minute enforcement latency** and may overshoot slightly; in-app Firestore limits (`5/session`, `50/UTC-day`) and `HOLDINGSIQ_AI_DISABLED=1` act as additional defense-in-depth, while **estimated token costs are estimates only and never a guaranteed monetary cap**.
- **Overall GCP Project Budget Alert (`HoldingsIQ-Project-Alert-15EUR`):** **€15/month** across the project at 50/80/100%. **Notification alert only — NOT a hard spending cap.**
- **Monitor Durable Usage & Costs Anytime:** Check Cloud Billing → Reports (filtered to the HoldingsIQ project), Google AI Studio → Spend, and Cloud Run → Metrics (`Memory utilization`, `Billable container instance time`, `Startup latency`).
