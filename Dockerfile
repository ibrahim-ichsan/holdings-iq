# CPU-only public portfolio demo image for HoldingsIQ (Phase 2B).
# Includes:
# - Owner-approved Yahoo Finance + SEC EDGAR live market data (independent of AI consent)
# - Preetham Fernandes's News & ProsusAI/finbert CPU sentiment pipeline with build-time
#   pinned model artifacts (CC-BY-NC-SA-4.0 non-commercial demo, zero runtime downloads)
# - Consent-gated live Gemini AI with durable SQLite/Firestore quotas & emergency kill switch
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    TOKENIZERS_PARALLELISM=false \
    HOLDINGSIQ_MODE=public_demo \
    HOLDINGSIQ_TELEMETRY_BACKEND=sqlite \
    HOLDINGSIQ_STATE_DB=/app/data/demo_state/holdingsiq_demo.sqlite3 \
    HOLDINGSIQ_SESSION_AI_LIMIT=5 \
    HOLDINGSIQ_DAILY_AI_LIMIT=50 \
    HOLDINGSIQ_MAX_INPUT_CHARS=4000 \
    HOLDINGSIQ_MAX_OUTPUT_TOKENS=512 \
    HOLDINGSIQ_AI_MAX_RETRIES=1 \
    HOLDINGSIQ_AI_DISABLED=0 \
    HOLDINGSIQ_ENABLE_LIVE_DATA=1 \
    HOLDINGSIQ_ENABLE_EDGAR=1 \
    HOLDINGSIQ_ENABLE_FINNHUB=0 \
    HOLDINGSIQ_ENABLE_MARKETAUX=0 \
    HOLDINGSIQ_FINNHUB_DAILY_LIMIT=500 \
    HOLDINGSIQ_FINNHUB_MINUTE_LIMIT=50 \
    HOLDINGSIQ_MARKETAUX_DAILY_LIMIT=20 \
    HOLDINGSIQ_ENABLE_FINBERT=1 \
    HOLDINGSIQ_FINBERT_LOCAL_DIR=/app/models/finbert \
    HOLDINGSIQ_FINBERT_LOCAL_ONLY=1 \
    EDGAR_IDENTITY="HoldingsIQ Public Demo contact@holdingsiq.app" \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_CLIENT_TOOLBAR_MODE=minimal \
    PORT=8501

WORKDIR /app

# Create non-root runtime user
RUN groupadd --system app && useradd --system --gid app --create-home app

# Install CPU-only PyTorch wheel first (no CUDA/GPU bloat), then pinned demo deps
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.15.0+cpu
COPY requirements-demo.txt ./
RUN pip install --no-cache-dir -r requirements-demo.txt

# Bake pinned ProsusAI/finbert artifacts at build time (zero runtime downloads)
COPY config ./config
COPY scripts/download_finbert.py ./scripts/download_finbert.py
RUN HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 python scripts/download_finbert.py /app/models/finbert

# Allowlist-copied demo application files (enforced by .dockerignore)
COPY .streamlit ./.streamlit
COPY static ./static
COPY app.py demo_app.py LICENSE THIRD_PARTY_NOTICES.md ./
COPY data/demo/demo_portfolio.json data/demo/demo_theses.json ./data/demo/
COPY src ./src

# Keep /app/models/finbert read-only (root-owned, world-readable) to avoid duplicating
# the 438 MB weights layer and to harden runtime immutability; grant write access only
# to /app/data/demo_state for local SQLite telemetry.
RUN mkdir -p /app/data/demo_state && chown -R app:app /app/data/demo_state
USER app

EXPOSE 8501

# Normal Streamlit XSRF and CORS protections stay enabled by default.
CMD ["sh", "-c", "exec streamlit run demo_app.py --server.address=0.0.0.0 --server.port=${PORT:-8501} --server.headless=true --browser.gatherUsageStats=false --client.toolbarMode=minimal"]
