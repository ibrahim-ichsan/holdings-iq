#!/usr/bin/env bash
# Reproducible Phase 2B PRIVATE Cloud Run staging deployment for HoldingsIQ.
# Prefers pushing the locally verified Docker image directly to Artifact Registry.
# Separate spending controls (see docs/CLOUD_RUN_STAGING.md):
# - Cloud Run service spend cap: EUR 10/month
# - Gemini project spend cap: EUR 3/month
# - Overall GCP project budget alert (notification, not hard cap): EUR 15/month
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?Set PROJECT_ID (dedicated HoldingsIQ GCP project)}"
OWNER_EMAIL="${OWNER_EMAIL:?Set OWNER_EMAIL (owner Google account for private staging)}"
EDGAR_IDENTITY="${EDGAR_IDENTITY:?Set EDGAR_IDENTITY}"
REGION="${REGION:-europe-west1}"
SERVICE_NAME="${SERVICE_NAME:-holdingsiq-staging}"
LOCAL_IMAGE="${LOCAL_IMAGE:-holdingsiq-demo:phase2b}"
TAG="${TAG:-phase2b}"
CPU="${CPU:-1}"
MEMORY="${MEMORY:-2Gi}"
TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-1800}"
ENABLE_FINNHUB="${ENABLE_FINNHUB:-0}"
ENABLE_MARKETAUX="${ENABLE_MARKETAUX:-0}"
USE_CLOUD_BUILD="${USE_CLOUD_BUILD:-0}"

SA_EMAIL="holdingsiq-run-sa@${PROJECT_ID}.iam.gserviceaccount.com"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/holdingsiq/holdingsiq-demo:${TAG}"

SECRETS="GEMINI_API_KEY=holdingsiq-gemini-api-key:latest"
if [[ "${ENABLE_FINNHUB}" == "1" ]]; then
  SECRETS="${SECRETS},FINNHUB_API_KEY=holdingsiq-finnhub-api-key:latest"
fi
if [[ "${ENABLE_MARKETAUX}" == "1" ]]; then
  SECRETS="${SECRETS},MARKETAUX_API_KEY=holdingsiq-marketaux-api-key:latest"
fi

if [[ "${USE_CLOUD_BUILD}" == "1" ]]; then
  gcloud builds submit --project "${PROJECT_ID}" --machine-type=e2-highcpu-8 --tag "${IMAGE}" .
else
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  docker tag "${LOCAL_IMAGE}" "${IMAGE}"
  docker push "${IMAGE}"
fi

gcloud run deploy "${SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --image="${IMAGE}" \
  --region="${REGION}" \
  --service-account="${SA_EMAIL}" \
  --platform=managed \
  --no-allow-unauthenticated \
  --cpu="${CPU}" \
  --memory="${MEMORY}" \
  --cpu-throttling \
  --cpu-boost \
  --min-instances=0 \
  --max-instances=1 \
  --concurrency=15 \
  --timeout="${TIMEOUT_SECONDS}" \
  --session-affinity \
  --port=8501 \
  --set-secrets="${SECRETS}" \
  --set-env-vars="HOLDINGSIQ_MODE=public_demo,HOLDINGSIQ_TELEMETRY_BACKEND=firestore,HOLDINGSIQ_FIRESTORE_PROJECT=${PROJECT_ID},HOLDINGSIQ_FIRESTORE_DATABASE=(default),HOLDINGSIQ_FIRESTORE_PREFIX=holdingsiq_demo,HOLDINGSIQ_SESSION_AI_LIMIT=5,HOLDINGSIQ_DAILY_AI_LIMIT=50,HOLDINGSIQ_MAX_INPUT_CHARS=4000,HOLDINGSIQ_MAX_OUTPUT_TOKENS=512,HOLDINGSIQ_AI_MAX_RETRIES=1,HOLDINGSIQ_AI_DISABLED=0,HOLDINGSIQ_ENABLE_LIVE_DATA=1,HOLDINGSIQ_ENABLE_EDGAR=1,HOLDINGSIQ_ENABLE_FINBERT=1,HOLDINGSIQ_FINBERT_LOCAL_DIR=/app/models/finbert,HOLDINGSIQ_FINBERT_LOCAL_ONLY=1,HOLDINGSIQ_ENABLE_FINNHUB=${ENABLE_FINNHUB},HOLDINGSIQ_ENABLE_MARKETAUX=${ENABLE_MARKETAUX},HOLDINGSIQ_FINNHUB_DAILY_LIMIT=500,HOLDINGSIQ_FINNHUB_MINUTE_LIMIT=50,HOLDINGSIQ_MARKETAUX_DAILY_LIMIT=20,EDGAR_IDENTITY=${EDGAR_IDENTITY}" \
  --quiet

gcloud run services add-iam-policy-binding "${SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --member="user:${OWNER_EMAIL}" \
  --role="roles/run.invoker" \
  --quiet

echo "Private staging deployed (${CPU} vCPU / ${MEMORY}, timeout=${TIMEOUT_SECONDS}s). Verify via:"
echo "  gcloud run services proxy ${SERVICE_NAME} --project=${PROJECT_ID} --region=${REGION} --port=8080"
