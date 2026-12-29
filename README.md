# HoldingsIQ

**Stay invested. Stay informed.**

**Live public application:** https://holdingsiq.ibrahimichsan.app

HoldingsIQ is an AI-powered investment intelligence website for long-term retail investors in US stocks. The investor writes down why they bought (or are considering) a stock, turns that reasoning into measurable rules (for example "ROE above 15%"), and the app keeps checking those rules against the company's latest financial figures. When a rule no longer holds, the app marks the thesis for review and can explain, in plain words, why it matters. Company and industry news, earnings dates, SEC filings and a price comparison against the sector and the market support the review.

Built for FIN42330 Python for Financial Data Science (Section B) by **Ibrahim Ichsan** and **Preetham Fernandes** (News & FinBERT sentiment). Streamlit website, Python 3.14, Gemini API.

## Modes: Public Portfolio Demo vs Local Coursework Mode

HoldingsIQ supports two distinct runtime modes so the original coursework app stays intact while offering a complete public portfolio demonstration:

| Capability | Public Demo · Without AI (`demo_app.py`) | Public Demo · With AI Consent (`demo_app.py`) | Local Coursework Mode (`app.py`) |
|---|---|---|---|
| Seed & landing page | Exact original `data/demo/` seed (8 holdings, 10 thesis records, 9 latest theses incl. KO & NVDA); lands on Portfolio | Same canonical `data/demo/` seed; lands on Portfolio | Same `data/demo/` seed copied to `data/user/` |
| Market data & filings | Owner-approved live Yahoo Finance (prices, charts, fundamentals, P/E, earnings, dividends, splits, calendar) + SEC EDGAR (filings, IPO disclosures, buybacks), plus offline mode (`HOLDINGSIQ_ENABLE_LIVE_DATA=0` or sidebar toggle) | Same (independent of AI consent) | Live Yahoo Finance, SEC EDGAR (`edgartools`), Finnhub, Marketaux |
| Storage & isolation | Per-session in-memory portfolio/theses (resets on reload; user-managed JSON backup & restore) + read-only global market cache | Per-session portfolio/theses (user-managed JSON backup & restore) + durable SQLite (local) or Cloud Firestore (production) consent/quota/analytics | Local JSON files in `data/user/` & `data/cache/` |
| Network & API keys | Works live out of the box (no user keys required); offline mode needs zero network | Server-side `GEMINI_API_KEY` (visitors provide no keys) | Requires internet + personal keys in `.env` |
| Thesis → rules & breach explanations | Deterministic rule checker + rule-based breach summary | Live Gemini `thesis_to_rules` (with ambiguous-growth clarification) & `explain_breach` with hallucination guardrails, 5/session & 50/day caps | Live Gemini API (`GEMINI_API_KEY`) |
| News & sentiment | Preetham Fernandes's original News & Sentiment tab: independently configurable Finnhub company news (`HOLDINGSIQ_ENABLE_FINNHUB=1`), Marketaux industry news (`HOLDINGSIQ_ENABLE_MARKETAUX=1`), and local CPU `ProsusAI/finbert` (`HOLDINGSIQ_ENABLE_FINBERT=1`, `CC-BY-NC-SA-4.0` non-commercial, baked at build time). Honest partial-service states when disabled or unavailable; never fabricates headlines. | Same live news & CPU FinBERT pipeline, plus scored news context passed to Gemini breach explanations as untrusted data (subject to Gemini consent & quota). | Finnhub + Marketaux + local FinBERT |
| Dependencies | CPU-only (`requirements-demo.txt` + CPU PyTorch wheel in `Dockerfile`) | CPU-only (`requirements-demo.txt` + CPU PyTorch wheel in `Dockerfile`) | Full stack (`requirements.txt`) |

### Run the Public Portfolio Demo

```
pip install -r requirements-demo.txt
# Optional: for local CPU FinBERT inference outside Docker, also install CPU-only PyTorch:
# pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0+cpu
streamlit run demo_app.py
```

Live Yahoo Finance + SEC EDGAR market data work out of the box (independent of AI consent). News providers (Finnhub, Marketaux) and FinBERT are independently configurable via feature flags and server-side keys:

```
# PowerShell example (do not commit keys):
$env:GEMINI_API_KEY="your-key"
# Optional: enable approved news providers + local CPU FinBERT
$env:HOLDINGSIQ_ENABLE_FINNHUB="1"; $env:FINNHUB_API_KEY="your-finnhub-key"
$env:HOLDINGSIQ_ENABLE_MARKETAUX="1"; $env:MARKETAUX_API_KEY="your-marketaux-key"
$env:HOLDINGSIQ_ENABLE_FINBERT="1"
# Optional: override SEC EDGAR contact identity
$env:EDGAR_IDENTITY="Your Name your.email@example.com"
# Optional: run completely offline (zero network fetches)
$env:HOLDINGSIQ_ENABLE_LIVE_DATA="0"
$env:HOLDINGSIQ_ENABLE_EDGAR="0"
streamlit run demo_app.py
```

Or with Docker (CPU-only PyTorch + pinned `ProsusAI/finbert` baked at build time, offline runtime loading, `public_demo` mode by default):

```
docker build -t holdingsiq-demo .
docker run --rm -p 8501:8501 holdingsiq-demo
```

Inspect lightweight owner-only analytics (pseudonymous counters, consent counts, quota usage, estimated cost):

```
python -m src.demo.telemetry_store
```

Setting an invalid `HOLDINGSIQ_MODE` or quota value fails closed with an error rather than falling back to live provider calls.

## Run Local Coursework Mode (original live workflow)

1. Create and activate a virtual environment (Python 3.14.2):

   ```
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   ```

2. Install the libraries:

   ```
   pip install -r requirements.txt
   ```

3. Open the `.env` file in the project folder and fill in the keys (see the next section). If there is no `.env` file (for example after cloning from GitHub), copy the template first:

   ```
   cp .env.example .env             # Windows: copy .env.example .env
   ```

4. Start the website:

   ```
   streamlit run app.py
   ```

   It opens at http://localhost:8501.

An internet connection is needed (the app reads live data). The app starts with a demo portfolio and demo theses, so it is not empty on first run.

## Run the tests

```
python -m pytest -q
```

Use `python -m pytest` (not plain `pytest`), so Python finds the `src` package from the project folder. The tests replace every data source with stand-ins, so they need no internet and no keys, and they never touch your saved portfolio or theses.

## Keys in the `.env` file

The submitted `.env` contains the key names with empty values. Fill them in with your own keys.

| Key | What it is used for | Where to get it |
|---|---|---|
| `GEMINI_API_KEY` | The two AI features: "Suggest rules from text" and "Explain with AI" | Google AI Studio (free tier is enough) |
| `FINNHUB_API_KEY` | Company news (and general news) | finnhub.io, free key |
| `MARKETAUX_API_KEY` | Industry news | marketaux.com, free key |
| `EDGAR_IDENTITY` | SEC EDGAR requires a contact in its requests, for example `Your Name your.email@example.com` | No registration, use your own name and email |

A missing key never crashes the app. The feature that needs it says which key to add, and the rest of the app keeps working.

## First run: what to expect

- **Sentiment model download.** News headlines are scored by FinBERT, a small finance language model that runs on your computer (no key, no cost). The first time a headline needs scoring, the model (a few hundred MB) is downloaded from Hugging Face, which can take a few minutes. It is reused afterwards. If it cannot be loaded, news is still shown, marked "Not scored".
- **Slow first loads.** The first load of SEC filings or annual EPS for a large company (for example a big bank) can take up to 30 seconds. Results are then kept for the session.
- **Free-tier limits.** Finnhub and Marketaux free plans limit requests, and Marketaux returns at most 3 articles per request. The app caches results to stay within them.
- **Saved data.** The app keeps its own files in `data/` (your portfolio and theses in `data/user/`, saved copies of the last successful responses in `data/cache/`). Deleting `data/user/` starts again from the demo data.

## Where to read more

- `docs/ARCHITECTURE.md` explains what happens where, why and how.
- `docs/REPORT_NOTES.md` is organised by the report template.
- `docs/AI_REFLECTION_LOG.md` records concrete cases where AI helped and where it fell short while building the app.
- `docs/CONTRACT.md` lists the exact names and shapes of the data passed between files.
- `docs/PROJECT_SPECS.md` is the project specification.

## Public Web App: JSON Portability, Session Lifecycle & Mobile PWA

When using the hosted public application at https://holdingsiq.ibrahimichsan.app:

- **Session-only workspace:** Portfolio holdings and investment theses live strictly in your current browser session and reset on page reload or when the container scales down after inactivity. There are no user accounts, server-side portfolio storage, or automatic cloud synchronization.
- **User-managed JSON backup & restore:** Open **Backup & restore (JSON)** on the **Portfolio** page to download a versioned backup file (`holdingsiq.workspace.v1`, `.json`) containing your portfolio holdings, theses, measurable rules, and full thesis version history. Store the file on your own device or preferred cloud drive (such as iCloud Drive, Google Drive, or OneDrive) and upload it later to restore your workspace after a session reset. Exported backups never contain API credentials, consent records, AI quota counters, or internal session identifiers.
- **Installable PWA guidance & limitations:** HoldingsIQ provides a standards-compliant web app manifest (`/app/static/manifest.webmanifest`, `display: standalone`), app icons, and mobile metadata so you can add it to your Home Screen (e.g., Safari **Share → Add to Home Screen** on iOS, or browser **Install / Add to Home Screen** on desktop/Android). Because the app runs on Streamlit without a root-scoped Service Worker, HoldingsIQ is **not an offline-capable application** and does not cache private portfolio data or synchronize changes automatically in the background.

## Important limitations

- Data comes from free/public sources (Yahoo Finance via `yfinance`, SEC EDGAR, Finnhub, Marketaux) and can be missing, rate-limited, or delayed. When a provider is unavailable or reaches its shared daily budget, HoldingsIQ displays an honest unavailable state rather than fabricating figures or headlines.
- Earnings dates are estimates until the company confirms them.
- AI output can be wrong, so every financial metric and rule evaluation is calculated deterministically in Python and Gemini only proposes rules (subject to validation and ambiguous-growth clarification) or explains verified figures. Explanations referencing unverified numbers are rejected.
- News sentiment (`ProsusAI/finbert`, `CC-BY-NC-SA-4.0`, non-commercial) is a reading of the headline only, not a fact about the company or a prediction.
- Public sessions are ephemeral and require manual JSON export to preserve edits across reloads; local coursework mode (`app.py`) stores files locally under `data/user/`. HoldingsIQ is for educational/portfolio demonstration purposes only and is not investment advice.

## License & Credits

Original source code is licensed under the MIT License (`LICENSE`) by **Ibrahim Ichsan** and **Preetham Fernandes** (News & FinBERT sentiment). See `THIRD_PARTY_NOTICES.md` for attribution, license scope exclusions (third-party packages, FinBERT model weights, external data providers, and university materials), and pre-publication checks.
