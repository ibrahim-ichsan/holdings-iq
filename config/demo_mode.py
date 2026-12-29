"""Runtime mode, feature flags, and guardrail configuration for HoldingsIQ.

Modes:
- local (default when HOLDINGSIQ_MODE is unset): preserves the original local coursework
  application unchanged (local JSON storage, yfinance, SEC EDGAR, Finnhub, Marketaux,
  FinBERT, Gemini).
- public_demo (HOLDINGSIQ_MODE=public_demo or `streamlit run demo_app.py`): public
  portfolio demonstration with:
  * Owner-approved Yahoo Finance + SEC EDGAR live market data (independent of AI consent,
    with optional explicit offline mode via HOLDINGSIQ_ENABLE_LIVE_DATA=0 or sidebar toggle)
  * Onboarding & explicit revocable AI consent (zero external AI calls before acceptance)
  * Server-side Gemini credentials, emergency AI kill switch (HOLDINGSIQ_AI_DISABLED=1),
    and durable quota/consent/analytics tracking (SQLite locally or Firestore on Cloud Run)
  * Per-session isolated portfolio/thesis state (no shared writes to data/user or data/cache)
  * Independent optional CPU FinBERT flag (CC-BY-NC-SA-4.0 non-commercial demo)
  * Independently configurable Finnhub & Marketaux news feeds with durable quota budgets

Invalid or conflicting configuration fails closed by raising DemoConfigError.
"""
import os
from datetime import date
from pathlib import Path

MODE_ENV = "HOLDINGSIQ_MODE"
BOOL_ENV = "HOLDINGSIQ_PUBLIC_DEMO"

SESSION_AI_LIMIT_ENV = "HOLDINGSIQ_SESSION_AI_LIMIT"
DAILY_AI_LIMIT_ENV = "HOLDINGSIQ_DAILY_AI_LIMIT"
MAX_INPUT_CHARS_ENV = "HOLDINGSIQ_MAX_INPUT_CHARS"
MAX_OUTPUT_TOKENS_ENV = "HOLDINGSIQ_MAX_OUTPUT_TOKENS"
AI_MAX_RETRIES_ENV = "HOLDINGSIQ_AI_MAX_RETRIES"
AI_DISABLED_ENV = "HOLDINGSIQ_AI_DISABLED"

ENABLE_LIVE_DATA_ENV = "HOLDINGSIQ_ENABLE_LIVE_DATA"
ENABLE_EDGAR_ENV = "HOLDINGSIQ_ENABLE_EDGAR"
ENABLE_FINNHUB_ENV = "HOLDINGSIQ_ENABLE_FINNHUB"
ENABLE_MARKETAUX_ENV = "HOLDINGSIQ_ENABLE_MARKETAUX"
ENABLE_FINBERT_ENV = "HOLDINGSIQ_ENABLE_FINBERT"
FINNHUB_DAILY_LIMIT_ENV = "HOLDINGSIQ_FINNHUB_DAILY_LIMIT"
FINNHUB_MINUTE_LIMIT_ENV = "HOLDINGSIQ_FINNHUB_MINUTE_LIMIT"
MARKETAUX_DAILY_LIMIT_ENV = "HOLDINGSIQ_MARKETAUX_DAILY_LIMIT"

TELEMETRY_BACKEND_ENV = "HOLDINGSIQ_TELEMETRY_BACKEND"
STATE_DB_ENV = "HOLDINGSIQ_STATE_DB"
FIRESTORE_PROJECT_ENV = "HOLDINGSIQ_FIRESTORE_PROJECT"
FIRESTORE_DATABASE_ENV = "HOLDINGSIQ_FIRESTORE_DATABASE"
FIRESTORE_PREFIX_ENV = "HOLDINGSIQ_FIRESTORE_PREFIX"
OWNER_TOKEN_ENV = "HOLDINGSIQ_OWNER_TOKEN"

LOCAL_MODE = "local"
PUBLIC_DEMO_MODE = "public_demo"
VALID_MODES = (LOCAL_MODE, PUBLIC_DEMO_MODE)

BACKEND_SQLITE = "sqlite"
BACKEND_FIRESTORE = "firestore"
VALID_TELEMETRY_BACKENDS = (BACKEND_SQLITE, BACKEND_FIRESTORE)

_TRUE_VALUES = {"1", "true", "yes"}
_FALSE_VALUES = {"0", "false", "no"}

CONSENT_VERSION = "2026-12-28-v1"

DEFAULT_SESSION_AI_LIMIT = 5
DEFAULT_DAILY_AI_LIMIT = 50
DEFAULT_MAX_INPUT_CHARS = 4000
DEFAULT_MAX_OUTPUT_TOKENS = 512
DEFAULT_AI_MAX_RETRIES = 1
DEFAULT_FINNHUB_DAILY_LIMIT = 500
DEFAULT_FINNHUB_MINUTE_LIMIT = 50
DEFAULT_MARKETAUX_DAILY_LIMIT = 20

# Gemini 3.5 Flash-Lite standard paid-tier reference rates (USD per 1M tokens)
EST_INPUT_USD_PER_1M = 0.30
EST_OUTPUT_USD_PER_1M = 2.50

DEMO_BANNER_LIVE = (
    "Public demo · Live market data (Yahoo Finance & SEC EDGAR) · Session changes reset on reload."
)
DEMO_BANNER_OFFLINE = "Public demo · Offline mode · Session changes reset on reload."
DEMO_BANNER_EDGAR = "Public demo · SEC EDGAR filings · Session changes reset on reload."
DEMO_REFERENCE_DATE = date(2026, 12, 28)

DEMO_CREDITS = (
    "Built by **Ibrahim Ichsan** & **Preetham Fernandes** "
    "(News & FinBERT sentiment)."
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DB = ROOT / "data" / "demo_state" / "holdingsiq_demo.sqlite3"


class DemoConfigError(ValueError):
    """Raised when the HoldingsIQ runtime mode or guardrail configuration is invalid."""


def _parse_bool(raw, name, default=False):
    text = (raw or "").strip().lower()
    if not text:
        return default
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise DemoConfigError(f"Invalid {name}={raw!r}. Expected true/false or 1/0.")


def _parse_int(raw, name, default, minimum=1, maximum=100000):
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = int(text)
    except ValueError as exc:
        raise DemoConfigError(f"Invalid {name}={raw!r}. Expected an integer.") from exc
    if value < minimum or value > maximum:
        raise DemoConfigError(
            f"Invalid {name}={value}. Must be between {minimum} and {maximum}."
        )
    return value


def resolve_mode(env=None):
    """Return 'local' or 'public_demo'. Raises DemoConfigError on invalid configuration."""
    source = os.environ if env is None else env
    raw_mode = (source.get(MODE_ENV) or "").strip().lower()
    raw_bool = (source.get(BOOL_ENV) or "").strip().lower()

    mode_from_name = None
    if raw_mode:
        if raw_mode not in VALID_MODES:
            raise DemoConfigError(
                f"Invalid {MODE_ENV}={source.get(MODE_ENV)!r}. "
                f"Expected 'local' or 'public_demo'."
            )
        mode_from_name = raw_mode

    mode_from_bool = None
    if raw_bool:
        if raw_bool in _TRUE_VALUES:
            mode_from_bool = PUBLIC_DEMO_MODE
        elif raw_bool in _FALSE_VALUES:
            mode_from_bool = LOCAL_MODE
        else:
            raise DemoConfigError(
                f"Invalid {BOOL_ENV}={source.get(BOOL_ENV)!r}. "
                f"Expected true/false or 1/0."
            )

    if mode_from_name and mode_from_bool and mode_from_name != mode_from_bool:
        raise DemoConfigError(
            f"Conflicting configuration: {MODE_ENV}={mode_from_name!r} "
            f"conflicts with {BOOL_ENV}={source.get(BOOL_ENV)!r}."
        )

    return mode_from_name or mode_from_bool or LOCAL_MODE


def is_public_demo(env=None):
    """True when running in public portfolio demo mode. Fails closed on bad config."""
    return resolve_mode(env) == PUBLIC_DEMO_MODE


def session_ai_limit(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(SESSION_AI_LIMIT_ENV), SESSION_AI_LIMIT_ENV,
                      DEFAULT_SESSION_AI_LIMIT, minimum=1, maximum=500)


def daily_ai_limit(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(DAILY_AI_LIMIT_ENV), DAILY_AI_LIMIT_ENV,
                      DEFAULT_DAILY_AI_LIMIT, minimum=1, maximum=10000)


def max_input_chars(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(MAX_INPUT_CHARS_ENV), MAX_INPUT_CHARS_ENV,
                      DEFAULT_MAX_INPUT_CHARS, minimum=200, maximum=20000)


def max_output_tokens(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(MAX_OUTPUT_TOKENS_ENV), MAX_OUTPUT_TOKENS_ENV,
                      DEFAULT_MAX_OUTPUT_TOKENS, minimum=64, maximum=4096)


def ai_max_retries(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(AI_MAX_RETRIES_ENV), AI_MAX_RETRIES_ENV,
                      DEFAULT_AI_MAX_RETRIES, minimum=0, maximum=3)


def is_ai_disabled(env=None):
    """Emergency kill switch: True disables all live Gemini calls immediately."""
    source = os.environ if env is None else env
    return _parse_bool(source.get(AI_DISABLED_ENV), AI_DISABLED_ENV, default=False)


def is_live_market_data_enabled(env=None):
    """True when owner-approved Yahoo Finance live market data is enabled in public demo.

    Defaults to True in public_demo unless explicitly disabled via HOLDINGSIQ_ENABLE_LIVE_DATA=0.
    Always independent of Gemini AI consent.
    """
    source = os.environ if env is None else env
    return _parse_bool(source.get(ENABLE_LIVE_DATA_ENV), ENABLE_LIVE_DATA_ENV, default=True)


def is_edgar_enabled(env=None):
    """True when public SEC EDGAR fundamentals/filings are enabled (independent of AI)."""
    source = os.environ if env is None else env
    raw = (source.get(ENABLE_EDGAR_ENV) or "").strip()
    if raw:
        return _parse_bool(raw, ENABLE_EDGAR_ENV, default=False)
    return is_live_market_data_enabled(source)


def is_finnhub_enabled(env=None):
    """True when Finnhub company news is explicitly activated in public demo."""
    source = os.environ if env is None else env
    return _parse_bool(source.get(ENABLE_FINNHUB_ENV), ENABLE_FINNHUB_ENV, default=False)


def is_marketaux_enabled(env=None):
    """True when Marketaux industry news is explicitly activated in public demo."""
    source = os.environ if env is None else env
    return _parse_bool(source.get(ENABLE_MARKETAUX_ENV), ENABLE_MARKETAUX_ENV, default=False)


def finnhub_daily_limit(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(FINNHUB_DAILY_LIMIT_ENV), FINNHUB_DAILY_LIMIT_ENV,
                      DEFAULT_FINNHUB_DAILY_LIMIT, minimum=1, maximum=100000)


def finnhub_minute_limit(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(FINNHUB_MINUTE_LIMIT_ENV), FINNHUB_MINUTE_LIMIT_ENV,
                      DEFAULT_FINNHUB_MINUTE_LIMIT, minimum=1, maximum=1000)


def marketaux_daily_limit(env=None):
    source = os.environ if env is None else env
    return _parse_int(source.get(MARKETAUX_DAILY_LIMIT_ENV), MARKETAUX_DAILY_LIMIT_ENV,
                      DEFAULT_MARKETAUX_DAILY_LIMIT, minimum=1, maximum=10000)


def is_finbert_enabled(env=None):
    """True when local CPU FinBERT inference is explicitly enabled for non-commercial demo."""
    source = os.environ if env is None else env
    return _parse_bool(source.get(ENABLE_FINBERT_ENV), ENABLE_FINBERT_ENV, default=False)


def telemetry_backend(env=None):
    """Return 'sqlite' (local default) or 'firestore' (Cloud Run production)."""
    source = os.environ if env is None else env
    raw = (source.get(TELEMETRY_BACKEND_ENV) or "").strip().lower()
    if not raw:
        return BACKEND_SQLITE
    if raw not in VALID_TELEMETRY_BACKENDS:
        raise DemoConfigError(
            f"Invalid {TELEMETRY_BACKEND_ENV}={source.get(TELEMETRY_BACKEND_ENV)!r}. "
            f"Expected 'sqlite' or 'firestore'."
        )
    return raw


def firestore_project(env=None):
    source = os.environ if env is None else env
    return (
        (source.get(FIRESTORE_PROJECT_ENV) or "").strip()
        or (source.get("GOOGLE_CLOUD_PROJECT") or "").strip()
        or None
    )


def firestore_database(env=None):
    source = os.environ if env is None else env
    return (source.get(FIRESTORE_DATABASE_ENV) or "").strip() or "(default)"


def firestore_prefix(env=None):
    source = os.environ if env is None else env
    raw = (source.get(FIRESTORE_PREFIX_ENV) or "").strip()
    return raw or "holdingsiq_demo"


def state_db_path(env=None):
    """Filesystem path to the local SQLite database for consent, quotas, and analytics."""
    source = os.environ if env is None else env
    custom = (source.get(STATE_DB_ENV) or "").strip()
    return Path(custom) if custom else DEFAULT_STATE_DB


def validate_demo_config(env=None):
    """Validate all public demo settings fail-closed at startup."""
    mode = resolve_mode(env)
    if mode == PUBLIC_DEMO_MODE:
        session_ai_limit(env)
        daily_ai_limit(env)
        max_input_chars(env)
        max_output_tokens(env)
        ai_max_retries(env)
        is_ai_disabled(env)
        is_live_market_data_enabled(env)
        is_edgar_enabled(env)
        is_finnhub_enabled(env)
        is_marketaux_enabled(env)
        finnhub_daily_limit(env)
        finnhub_minute_limit(env)
        marketaux_daily_limit(env)
        is_finbert_enabled(env)
        backend = telemetry_backend(env)
        if backend == BACKEND_FIRESTORE and not firestore_project(env):
            raise DemoConfigError(
                f"{TELEMETRY_BACKEND_ENV}='firestore' requires "
                f"{FIRESTORE_PROJECT_ENV} or GOOGLE_CLOUD_PROJECT to be set."
            )
    return mode
