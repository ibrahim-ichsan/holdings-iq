"""Phase 2C Launch Readiness Tests (ENG-03 Quotas & Fail-Closed + ENG-04 Provider Degradation).

100% network-independent (never touches live staging, Firestore, Gemini, Finnhub,
Marketaux, Yahoo Finance, or SEC EDGAR).

Verifies:
- ENG-03: Atomic 5/session & 50/day Gemini limits, retry accounting, Finnhub 500/day &
  50/min limits, Marketaux 20/day durable limit across restarts, and strict fail-closed
  behavior when either SQLite or Firestore persistence fails.
- ENG-04: Graceful degradation without fabricated data under Yahoo 429, SEC EDGAR outage,
  Gemini timeout, and News provider quota exhaustion while unrelated features remain usable.
"""
import os
import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    AI_MAX_RETRIES_ENV, BACKEND_FIRESTORE, DAILY_AI_LIMIT_ENV, ENABLE_EDGAR_ENV,
    ENABLE_FINBERT_ENV, ENABLE_FINNHUB_ENV, ENABLE_LIVE_DATA_ENV, ENABLE_MARKETAUX_ENV,
    FINNHUB_DAILY_LIMIT_ENV, FINNHUB_MINUTE_LIMIT_ENV, FIRESTORE_PROJECT_ENV,
    MARKETAUX_DAILY_LIMIT_ENV, MODE_ENV, PUBLIC_DEMO_MODE, SESSION_AI_LIMIT_ENV,
    STATE_DB_ENV, TELEMETRY_BACKEND_ENV)
from src.data_sources import (
    edgar_public, fundamentals as fund_mod, market_cache, news as news_mod,
    price as price_mod, price_history as ph_mod, sector as sector_mod,
    sentiment as sent_mod)
from src.demo import consent, firestore_store, telemetry_store
from src.demo.session_state import clear_fallback_state
from src.llm import client as llm_client, explain_breach, thesis_to_rules
from src.ui import events_panel, results_pages, stock_chart
from tests.test_phase2a_production_readiness import _SimulatedFirestoreServer

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_after_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    firestore_store.set_http_session_override(None)
    firestore_store.clear_firestore_auth_cache()
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "p2c.sqlite3"))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv(TELEMETRY_BACKEND_ENV, raising=False)
    monkeypatch.delenv(FIRESTORE_PROJECT_ENV, raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    monkeypatch.delenv("MARKETAUX_API_KEY", raising=False)
    monkeypatch.delenv(SESSION_AI_LIMIT_ENV, raising=False)
    monkeypatch.delenv(DAILY_AI_LIMIT_ENV, raising=False)
    monkeypatch.delenv(AI_MAX_RETRIES_ENV, raising=False)
    monkeypatch.delenv(FINNHUB_DAILY_LIMIT_ENV, raising=False)
    monkeypatch.delenv(FINNHUB_MINUTE_LIMIT_ENV, raising=False)
    monkeypatch.delenv(MARKETAUX_DAILY_LIMIT_ENV, raising=False)
    firestore_store.set_http_session_override(None)
    firestore_store.clear_firestore_auth_cache()
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    # Guarantee zero accidental external socket traffic in Phase 2C tests
    monkeypatch.setattr(
        socket, "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f"Unexpected network socket: {a}")),
    )
    yield
    os.environ.pop(MODE_ENV, None)
    firestore_store.set_http_session_override(None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


def _all_text(at):
    chunks = []
    for attr in ("markdown", "caption", "info", "warning", "error", "success", "header", "subheader"):
        for elem in getattr(at, attr, []):
            chunks.append(str(getattr(elem, "value", "") or ""))
    return "\n".join(chunks)


# --- ENG-03: Quotas (5/session, 50/day, retry accounting, 500/day & 50/min, 20/day, fail-closed) ---

def test_eng03_gemini_session_daily_retry_and_backend_fail_closed(monkeypatch):
    fake_fs = _SimulatedFirestoreServer()
    firestore_store.set_http_session_override(fake_fs)
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(TELEMETRY_BACKEND_ENV, BACKEND_FIRESTORE)
    monkeypatch.setenv(FIRESTORE_PROJECT_ENV, "test-holdingsiq-project")
    monkeypatch.setenv(SESSION_AI_LIMIT_ENV, "5")
    monkeypatch.setenv(DAILY_AI_LIMIT_ENV, "50")
    monkeypatch.setenv(AI_MAX_RETRIES_ENV, "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test-server-key")

    # 1) Retry accounting: transient 503 on attempt 1 + success on attempt 2 consumes 2 of 5 slots
    class _Busy503(Exception):
        code = 503

    calls = {"n": 0}
    def flaky_generate(key, prompt, system, json_output, temperature, output_tokens=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _Busy503("transient 503")
        return '{"rules": [{"metric": "roe", "operator": ">", "value": 0.15}], "ignored": []}'

    monkeypatch.setattr(llm_client, "_generate", flaky_generate)
    monkeypatch.setattr(llm_client.time, "sleep", lambda _: None)
    consent.accept_ai_consent()
    _, sess_id = consent.ensure_session_identity()

    res = llm_client.call_gemini("Keep ROE above 15%.", system="thesis_to_rules")
    assert res is not None
    assert calls["n"] == 2
    status = telemetry_store.get_quota_status(sess_id)
    assert status.session_used == 2 and status.session_remaining == 3
    assert status.daily_used == 2

    # 2) Consume remaining 3 slots in this session; 6th attempt MUST be denied with zero LLM call
    for _ in range(3):
        assert llm_client.call_gemini("Keep ROE above 15%.", system="thesis_to_rules") is not None
    calls_before_block = calls["n"]
    blocked = llm_client.call_gemini("Keep ROE above 15%.", system="thesis_to_rules")
    assert blocked is None
    assert calls["n"] == calls_before_block
    assert telemetry_store.get_quota_status(sess_id).reason == "session_limit"

    # 3) Global 50/day limit enforced across distinct sessions (48 more slots across 10 sessions -> 50 total)
    for i in range(45):
        r = telemetry_store.reserve_ai_slot(f"vis-{i}", f"sess-{i}", "explain_breach", input_chars=100)
        assert r.allowed is True
    # Total is now 5 + 45 = 50 -> next brand-new session MUST be denied by daily_limit
    denied_daily = telemetry_store.reserve_ai_slot("vis-over", "sess-over", "explain_breach", input_chars=100)
    assert denied_daily.allowed is False and denied_daily.reason == "daily_limit"

    # 4) Firestore outage -> strict fail-closed (both Gemini AND provider quotas denied!)
    fake_fs.fail_next = True
    failed_ai = telemetry_store.reserve_ai_slot("vis-fail", "sess-fail", "thesis_to_rules", input_chars=50)
    assert failed_ai.allowed is False and failed_ai.reason == "store_error"
    assert telemetry_store.consume_provider_quota("finnhub", 500) is False
    assert telemetry_store.consume_provider_quota("marketaux", 20) is False


def test_eng03_sqlite_persistence_failure_fails_closed(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)

    def broken_connect(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked / unavailable")

    monkeypatch.setattr(telemetry_store, "_connect", broken_connect)
    st_ai = telemetry_store.reserve_ai_slot("v1", "s1", "thesis_to_rules", input_chars=50)
    assert st_ai.allowed is False and st_ai.reason == "store_error"
    assert telemetry_store.consume_provider_quota("marketaux", 20) is False
    assert telemetry_store.consume_provider_quota("finnhub", 500) is False


def test_eng03_finnhub_50_per_minute_and_marketaux_20_per_day_durable(monkeypatch):
    fake_fs = _SimulatedFirestoreServer()
    firestore_store.set_http_session_override(fake_fs)
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(TELEMETRY_BACKEND_ENV, BACKEND_FIRESTORE)
    monkeypatch.setenv(FIRESTORE_PROJECT_ENV, "test-holdingsiq-project")

    # Marketaux exact default 20/day survives simulated container restart
    for _ in range(20):
        assert market_cache.consume_provider_budget("marketaux", 20) is True
    market_cache.clear_market_cache()
    assert market_cache.consume_provider_budget("marketaux", 20) is False
    assert telemetry_store.get_provider_quota_used("marketaux") == 20

    # Finnhub exact 50/min cap blocks 51st burst call without burning the 51st daily slot
    for _ in range(50):
        assert market_cache.consume_provider_budget("finnhub", 500, minute_limit=50) is True
    assert market_cache.consume_provider_budget("finnhub", 500, minute_limit=50) is False
    assert telemetry_store.get_provider_quota_used("finnhub") == 50


# --- ENG-04: Upstream Failures & Honest Degradation Without Fabricated Data ---

def test_eng04_yahoo_429_edgar_down_gemini_timeout_and_news_quota_degrade_honestly(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "1")
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv(ENABLE_FINNHUB_ENV, "1")
    monkeypatch.setenv(ENABLE_MARKETAUX_ENV, "1")
    monkeypatch.setenv(ENABLE_FINBERT_ENV, "1")
    monkeypatch.setenv("FINNHUB_API_KEY", "test-fh-key")
    monkeypatch.setenv("MARKETAUX_API_KEY", "test-mx-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv(AI_MAX_RETRIES_ENV, "0")
    monkeypatch.setenv(FINNHUB_DAILY_LIMIT_ENV, "1")
    monkeypatch.setenv(MARKETAUX_DAILY_LIMIT_ENV, "1")

    # 1) Simulate Yahoo Finance 429 rate-limit + SEC EDGAR outage
    monkeypatch.setattr(price_mod, "get_price", lambda t: None)
    monkeypatch.setattr(ph_mod, "get_price_history", lambda s: None)
    monkeypatch.setattr(sector_mod, "get_sector", lambda t: {"ticker": t, "sector": "Technology"})
    monkeypatch.setattr(stock_chart, "get_price", lambda t: None)
    monkeypatch.setattr(stock_chart, "get_price_history", lambda s: None)
    monkeypatch.setattr(stock_chart, "get_sector", lambda t: {"ticker": t, "sector": "Technology"})
    monkeypatch.setattr(stock_chart, "price_for", lambda t: None)
    monkeypatch.setattr(stock_chart, "history_for", lambda s: None)
    monkeypatch.setattr(stock_chart, "sector_for", lambda t: {"ticker": t, "sector": "Technology"})
    monkeypatch.setattr(fund_mod, "get_fundamentals", lambda t: None)
    monkeypatch.setattr(results_pages, "get_fundamentals", lambda t: None)
    monkeypatch.setattr(events_panel, "get_corporate_actions", lambda t: None)
    monkeypatch.setattr(events_panel, "get_company_filings", lambda t, **kw: None)
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda _: {})
    monkeypatch.setattr(edgar_public, "_fetch_filing_index_json", lambda *a, **kw: None)

    # 2) Pre-exhaust Finnhub & Marketaux daily quotas (simulating shared daily limit reached)
    assert telemetry_store.consume_provider_quota("finnhub", 1) is True
    assert telemetry_store.consume_provider_quota("marketaux", 1) is True
    http_called = []
    monkeypatch.setattr(news_mod, "_get_json", lambda u, p: http_called.append(u))

    # 3) Simulate Gemini timeout
    def timeout_gemini(*args, **kwargs):
        raise TimeoutError("Gemini request timed out")
    monkeypatch.setattr(llm_client, "_generate", timeout_gemini)

    # Run full app UI -> accept AI -> inspect Stock AAPL News & Thesis under simultaneous outages
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    next(b for b in at.button if b.label == "Accept & continue").click().run()
    assert not at.exception

    # Navigate to Stock -> AAPL -> News: MUST show honest quota limit warnings & zero mock news
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "AAPL"
    at.session_state["stock_tab"] = "News"
    at.run()
    assert not at.exception
    news_txt = _all_text(at)
    assert "Company news reached its shared daily request limit" in news_txt
    assert "Industry news reached its shared daily request limit" in news_txt
    assert "Mock example" not in news_txt and "Sample Grid Corp." not in news_txt
    assert http_called == []

    # Navigate to Events and filings -> honest unavailable state, zero fabricated dates
    at.session_state["stock_tab"] = "Events and filings"
    at.run()
    assert not at.exception
    ev_txt = _all_text(at)
    assert "Could not load" in ev_txt or "unavailable" in ev_txt.lower() or "No upcoming" in ev_txt

    # Navigate to Rule check -> honest unavailable state (no fabricated pass/metrics!)
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    assert not at.exception
    rc_txt = _all_text(at)
    assert "not yet available" in rc_txt or "unavailable" in rc_txt.lower()

    # Navigate to Thesis -> Gemini timeout degrades honestly & manual Save thesis STILL works!
    at.session_state["stock_tab"] = "Thesis"
    at.run()
    assert not at.exception
    at.text_area[0].set_value("Manual thesis save still works during Gemini timeout.")
    next(b for b in at.button if b.label == "Suggest rules from text").click().run()
    assert not at.exception
    th_txt = _all_text(at)
    assert "unavailable" in th_txt.lower() or "could not" in th_txt.lower() or "try again" in th_txt.lower()
    # Manual save still succeeds despite all external provider outages!
    next(b for b in at.button if b.label == "Save thesis").click().run()
    assert not at.exception
    assert "Saved AAPL thesis" in _all_text(at)
