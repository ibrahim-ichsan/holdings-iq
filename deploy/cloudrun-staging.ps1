<#
.SYNOPSIS
    Reproducible Phase 2B PRIVATE Cloud Run staging deployment for HoldingsIQ.
.DESCRIPTION
    Tags and pushes the locally verified Phase 2B Docker image (CPU-only ProsusAI/finbert)
    directly to Artifact Registry (or optionally runs Cloud Build protected by .gcloudignore),
    then deploys PRIVATE staging (--no-allow-unauthenticated) to europe-west1 with:
    - 1 vCPU / 2 GiB RAM, min=0, max=1, concurrency=15
    - Durable Firestore quotas for Gemini (5/session, 50/day), Marketaux (20/day), Finnhub (500/day + 50/min)
    - Owner's Secret Manager secrets and least-privilege IAM
    Separate spending controls (see docs/CLOUD_RUN_STAGING.md):
    - Cloud Run service spend cap: EUR 10/month
    - Gemini project spend cap: EUR 3/month
    - Overall GCP project budget alert (notification, not hard cap): EUR 15/month
#>
param(
    [Parameter(Mandatory = $true)][string]$ProjectId,
    [Parameter(Mandatory = $true)][string]$OwnerEmail,
    [Parameter(Mandatory = $true)][string]$EdgarIdentity,
    [string]$Region = "europe-west1",
    [string]$ServiceName = "holdingsiq-staging",
    [string]$LocalImage = "holdingsiq-demo:phase2b",
    [string]$Tag = "phase2b",
    [int]$Cpu = 1,
    [string]$Memory = "2Gi",
    [int]$TimeoutSeconds = 1800,
    [switch]$EnableFinnhub,
    [switch]$EnableMarketaux,
    [switch]$UseCloudBuild
)

$ErrorActionPreference = "Stop"
$SaEmail = "holdingsiq-run-sa@$ProjectId.iam.gserviceaccount.com"
$Image = "$Region-docker.pkg.dev/$ProjectId/holdingsiq/holdingsiq-demo:$Tag"

if ($UseCloudBuild) {
    Write-Host "Building $Image via Cloud Build (.gcloudignore active)..."
    gcloud builds submit --project $ProjectId --machine-type=e2-highcpu-8 --tag $Image .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "Pushing provenance-verified local image $LocalImage -> $Image..."
    gcloud auth configure-docker "$Region-docker.pkg.dev" --quiet
    docker tag $LocalImage $Image
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    docker push $Image
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$FinnhubFlag = if ($EnableFinnhub) { "1" } else { "0" }
$MarketauxFlag = if ($EnableMarketaux) { "1" } else { "0" }

$Secrets = @("GEMINI_API_KEY=holdingsiq-gemini-api-key:latest")
if ($EnableFinnhub) { $Secrets += "FINNHUB_API_KEY=holdingsiq-finnhub-api-key:latest" }
if ($EnableMarketaux) { $Secrets += "MARKETAUX_API_KEY=holdingsiq-marketaux-api-key:latest" }
$SecretsArg = $Secrets -join ","

$EnvVars = @(
    "HOLDINGSIQ_MODE=public_demo",
    "HOLDINGSIQ_TELEMETRY_BACKEND=firestore",
    "HOLDINGSIQ_FIRESTORE_PROJECT=$ProjectId",
    "HOLDINGSIQ_FIRESTORE_DATABASE=(default)",
    "HOLDINGSIQ_FIRESTORE_PREFIX=holdingsiq_demo",
    "HOLDINGSIQ_SESSION_AI_LIMIT=5",
    "HOLDINGSIQ_DAILY_AI_LIMIT=50",
    "HOLDINGSIQ_MAX_INPUT_CHARS=4000",
    "HOLDINGSIQ_MAX_OUTPUT_TOKENS=512",
    "HOLDINGSIQ_AI_MAX_RETRIES=1",
    "HOLDINGSIQ_AI_DISABLED=0",
    "HOLDINGSIQ_ENABLE_LIVE_DATA=1",
    "HOLDINGSIQ_ENABLE_EDGAR=1",
    "HOLDINGSIQ_ENABLE_FINBERT=1",
    "HOLDINGSIQ_FINBERT_LOCAL_DIR=/app/models/finbert",
    "HOLDINGSIQ_FINBERT_LOCAL_ONLY=1",
    "HOLDINGSIQ_ENABLE_FINNHUB=$FinnhubFlag",
    "HOLDINGSIQ_ENABLE_MARKETAUX=$MarketauxFlag",
    "HOLDINGSIQ_FINNHUB_DAILY_LIMIT=500",
    "HOLDINGSIQ_FINNHUB_MINUTE_LIMIT=50",
    "HOLDINGSIQ_MARKETAUX_DAILY_LIMIT=20",
    "EDGAR_IDENTITY=$EdgarIdentity"
) -join ","

Write-Host "Deploying PRIVATE staging service $ServiceName ($Region, $Cpu vCPU / $Memory, timeout=${TimeoutSeconds}s)..."
gcloud run deploy $ServiceName `
    --project $ProjectId `
    --image $Image `
    --region $Region `
    --service-account $SaEmail `
    --platform managed `
    --no-allow-unauthenticated `
    --cpu $Cpu `
    --memory $Memory `
    --cpu-throttling `
    --cpu-boost `
    --min-instances 0 `
    --max-instances 1 `
    --concurrency 15 `
    --timeout $TimeoutSeconds `
    --session-affinity `
    --port 8501 `
    --set-secrets $SecretsArg `
    --set-env-vars $EnvVars `
    --quiet
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Granting private invoker role ONLY to $OwnerEmail..."
gcloud run services add-iam-policy-binding $ServiceName `
    --project $ProjectId `
    --region $Region `
    --member "user:$OwnerEmail" `
    --role "roles/run.invoker" `
    --quiet

Write-Host "Done. Test privately via:"
Write-Host "  gcloud run services proxy $ServiceName --project $ProjectId --region $Region --port 8080"
