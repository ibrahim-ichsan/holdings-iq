# Attribution, License Scope, and Third-Party Notices

## Authors & Attribution

HoldingsIQ was co-developed by **Ibrahim Ichsan** and **Preetham Fernandes**, originally for **FIN42330 Python for Financial Data Science (Section B)**.

- **Preetham Fernandes**: News pipeline (Finnhub & Marketaux), FinBERT headline sentiment integration, Stock page, price comparison, saved-copy fallback cache, portfolio CRUD, and Gemini client.
- **Ibrahim Ichsan**: Investment thesis tracking, rule validation and rule checker, past-years history, corporate events and SEC EDGAR filings, sidebar alerts, Gemini rule-suggestion/breach-explanation guardrails, and public synthetic demo mode.

## Scope of the MIT License

The MIT License in `LICENSE` applies **solely to the original HoldingsIQ source code and original synthetic sample fixtures** authored by Ibrahim Ichsan and Preetham Fernandes.

It does **not** relicense:

1. **Third-party Python packages** (such as Streamlit, pandas, NumPy, Plotly, Altair, yfinance, edgartools, google-genai, PyTorch, Transformers), each of which remains governed by its own upstream license.
2. **Pre-trained machine learning models**, including `ProsusAI/finbert`:
   - **Model:** `ProsusAI/finbert` (Hugging Face Hub), pinned to revision `0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031`.
   - **License:** The pre-trained weights (`model.safetensors`) and tokenizer artifacts are licensed under **CC-BY-NC-SA-4.0** (Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International) by ProsusAI. They are **NOT** licensed under the MIT License; only the upstream ProsusAI training code on GitHub is Apache-2.0.
   - **Permitted Use & Attribution:** Following legal review by the project owner, CPU-only inference using the original `ProsusAI/finbert` weights is enabled in the strictly **non-commercial** HoldingsIQ portfolio demonstration (`HOLDINGSIQ_ENABLE_FINBERT=1`) with explicit attribution to **ProsusAI** and **Preetham Fernandes** (original HoldingsIQ news & sentiment author). Model artifacts are baked at container build time (`scripts/download_finbert.py`) with offline runtime loading (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `HOLDINGSIQ_FINBERT_LOCAL_ONLY=1`).
   - **Commercial restriction:** Any commercial reuse or redistribution must remove or replace the `ProsusAI/finbert` weights unless separate permission is obtained from ProsusAI.
3. **Third-party market, filing, and news data**:
   - **SEC EDGAR (`data.sec.gov`)** filings are U.S. federal government public-domain records permitted for public display under SEC Fair Access rules (descriptive `User-Agent`, ≤ 10 req/s, local caching, no implication of SEC endorsement).
   - **Yahoo Finance (`yfinance`)** is enabled in the public portfolio demo with owner approval (following legal practitioner review) and can be switched off at any time (`HOLDINGSIQ_ENABLE_LIVE_DATA=0` or the sidebar Market data toggle).
   - **Finnhub (company news) and Marketaux (industry news)** are independently configurable via server-side feature flags (`HOLDINGSIQ_ENABLE_FINNHUB`, `HOLDINGSIQ_ENABLE_MARKETAUX`), server-side API keys (Secret Manager in Cloud Run), durable UTC-day provider quotas (`HOLDINGSIQ_FINNHUB_DAILY_LIMIT=500`, `HOLDINGSIQ_MARKETAUX_DAILY_LIMIT=20` persisted in Firestore/SQLite across restarts), and a shared per-minute Finnhub rate limit (`HOLDINGSIQ_FINNHUB_MINUTE_LIMIT=50`). Both default to **disabled (`0`)** in `public_demo` mode; private staging activates them with the owner's credentials while retaining independent toggles for subsequent public-release approval. Headlines are always displayed with source attribution, publication date, and original publisher links, and are never substituted with fictional articles.
   - **Gemini API** calls require explicit visitor consent, server-side credentials, atomic quota enforcement, and an emergency owner disable switch (`HOLDINGSIQ_AI_DISABLED=1`). Local FinBERT scoring of public news headlines is separate from Gemini consent and never transmits private user thesis data externally.
4. **University course materials**: Any course prompts, rubrics, or university-provided assignment templates remain outside this MIT grant.

## Pre-Publication Rights Checklist (Owner Review)

Before publishing this repository or public demo publicly:
- Confirm institutional/course IP policy permits open-sourcing student-authored coursework under MIT.
- Verify no real provider caches (`data/cache/`), personal `.env` files, or third-party proprietary datasets are included in the published branch or release tag.
