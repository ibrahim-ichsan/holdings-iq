"""Automated tests for HoldingsIQ public portfolio demo mode.

Covers:
1. Fail-closed mode configuration (local vs public_demo, invalid/conflicting values).
2. Deterministic rule behavior (18% pass, 12% breach with 3pp gap, 15% exact strict '>'
   breach, missing ROE never produces clean Pass, deterministic rule-based breach summary).
3. Canonical portfolio landing, offline navigation across all pages and Stock tabs, no
   fake numbers/prices for real companies, and no setup diagnostics in visitor flow.
4. Session isolation (two independent AppTest sessions editing/clearing/resetting
   independently, zero disk writes to data/user or data/cache, reload reset).
"""
import os
import socket
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    BOOL_ENV, DEMO_BANNER_OFFLINE, LOCAL_MODE, MODE_ENV, PUBLIC_DEMO_MODE,
    DemoConfigError, is_public_demo, resolve_mode)
from src.analysis.rule_checker import (
    BREACH, NOT_AVAILABLE, PASS, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW,
    check_rules, overall_result)
from src.demo.fixtures import breach_gap_sentence, python_breach_summary
from src.demo.session_state import clear_fallback_state
from src.storage import fallback_cache, portfolio_store, thesis_store
from src.validation import tickers as ticker_validation

ROOT = Path(__file__).resolve().parents[1]
APP_PATH = str(ROOT / "app.py")
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_demo_mode_after_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop(BOOL_ENV, None)
    clear_fallback_state()


@pytest.fixture(autouse=True)
def clean_demo_env(monkeypatch, tmp_path):
    from config.demo_mode import ENABLE_EDGAR_ENV, ENABLE_LIVE_DATA_ENV, STATE_DB_ENV
    from src.data_sources import edgar_public, market_cache
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv(BOOL_ENV, raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "0")
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "0")
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "demo_state.sqlite3"))
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop(BOOL_ENV, None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


@pytest.fixture
def demo_env(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    clear_fallback_state()
    yield
    clear_fallback_state()


@pytest.fixture
def block_all_network(monkeypatch):
    """Fail immediately if any code attempts outbound network connections or live fetchers."""
    def forbid(*args, **kwargs):
        raise AssertionError(f"Unexpected network/provider call: {args} {kwargs}")

    monkeypatch.setattr(socket, "create_connection", forbid)
    import src.data_sources.company_filings as cf
    import src.data_sources.events as ev
    import src.data_sources.filings as fl
    import src.data_sources.fundamentals as fn
    import src.data_sources.news as nw
    import src.data_sources.price as pr
    import src.data_sources.price_history as ph
    import src.data_sources.sector as sc
    import src.data_sources.sentiment as se
    import src.llm.client as llm_client

    monkeypatch.setattr(fn, "_fetch_yfinance", forbid)
    monkeypatch.setattr(pr, "_fetch_price", forbid)
    monkeypatch.setattr(ph, "_fetch_closes", forbid)
    monkeypatch.setattr(sc, "_fetch_sector", forbid)
    monkeypatch.setattr(ev, "_fetch_info", forbid)
    monkeypatch.setattr(cf, "_fetch_filings", forbid)
    monkeypatch.setattr(fl, "_fetch_latest_10k_facts", forbid)
    monkeypatch.setattr(nw, "_get_json", forbid)
    monkeypatch.setattr(se, "_model", forbid)
    monkeypatch.setattr(llm_client, "_generate", forbid)
    monkeypatch.setattr(ticker_validation, "_fetch_market_metadata", forbid)


# --- 1. Mode resolution & fail-closed behavior ----------------------------------------

def test_mode_resolution_defaults_to_local():
    assert resolve_mode({}) == LOCAL_MODE
    assert is_public_demo({}) is False
    assert resolve_mode({MODE_ENV: "local"}) == LOCAL_MODE
    assert resolve_mode({BOOL_ENV: "false"}) == LOCAL_MODE


def test_mode_resolution_accepts_public_demo():
    assert resolve_mode({MODE_ENV: "public_demo"}) == PUBLIC_DEMO_MODE
    assert is_public_demo({MODE_ENV: "PUBLIC_DEMO"}) is True
    assert resolve_mode({BOOL_ENV: "true"}) == PUBLIC_DEMO_MODE
    assert resolve_mode({MODE_ENV: "public_demo", BOOL_ENV: "1"}) == PUBLIC_DEMO_MODE


@pytest.mark.parametrize("env", [
    {MODE_ENV: "staging"},
    {MODE_ENV: "demo"},
    {BOOL_ENV: "maybe"},
    {MODE_ENV: "local", BOOL_ENV: "true"},
    {MODE_ENV: "public_demo", BOOL_ENV: "0"},
])
def test_invalid_or_conflicting_mode_fails_closed(env):
    with pytest.raises(DemoConfigError):
        resolve_mode(env)


def test_app_fails_closed_on_invalid_mode(monkeypatch):
    monkeypatch.setenv(MODE_ENV, "broken_mode")
    at = AppTest.from_file(APP_PATH, default_timeout=30).run()
    assert not at.exception
    assert any("fail-closed" in e.value.lower() for e in at.error)
    assert not at.sidebar.radio


def test_demo_app_fails_closed_when_forced_to_local(monkeypatch):
    monkeypatch.setenv(MODE_ENV, LOCAL_MODE)
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    assert any("fail-closed" in e.value.lower() for e in at.error)
    assert not at.sidebar.radio


# --- 2. Rule behavior & deterministic breach summary ----------------------------------

def test_rule_behavior_18_pass_12_breach_15_strict_and_missing_roe():
    rule = [{"metric": "roe", "operator": ">", "value": 0.15}]

    t_pass = check_rules(rule, {"metrics": {"roe": 0.18}, "notes": {}})
    assert t_pass[0]["status"] == PASS
    assert overall_result(t_pass) == RESULT_PASS

    fy26 = {"fiscal_year_end": "2026-12-31", "metrics": {"roe": 0.12}, "notes": {}}
    t_breach = check_rules(rule, fy26)
    assert t_breach[0]["status"] == BREACH
    assert overall_result(t_breach) == RESULT_REVIEW
    sentence = breach_gap_sentence(t_breach[0])
    assert "12.00%" in sentence and "3.00 percentage points below" in sentence and "15%" in sentence

    t_exact = check_rules(rule, {"metrics": {"roe": 0.15}, "notes": {}})
    assert t_exact[0]["status"] == BREACH
    assert overall_result(t_exact) == RESULT_REVIEW
    assert "strict '>'" in breach_gap_sentence(t_exact[0])

    t_ge = check_rules([{"metric": "roe", "operator": ">=", "value": 0.15}],
                       {"metrics": {"roe": 0.15}, "notes": {}})
    assert t_ge[0]["status"] == PASS
    assert overall_result(t_ge) == RESULT_PASS

    t_missing = check_rules(
        [{"metric": "roe", "operator": ">", "value": 0.15},
         {"metric": "debt_to_equity", "operator": "<", "value": 1.2}],
        {"metrics": {"roe": None, "debt_to_equity": 0.6},
         "notes": {"roe": "Equity negative"}},
    )
    assert t_missing[0]["status"] == NOT_AVAILABLE
    assert overall_result(t_missing) == RESULT_PARTIAL
    assert overall_result(t_missing) != RESULT_PASS

    record = {
        "ticker": "JPM",
        "version": 1,
        "status": "purchased",
        "text": "Return on equity must stay above 15%.",
        "rules": rule,
    }
    summary = python_breach_summary(record, t_breach, fy26)
    assert "3.00 percentage points below" in summary["what_changed"]
    assert "2026-12-31" in summary["why_it_matters"]


# --- 3. Offline UI navigation, canonical Portfolio landing, honest unavailable states -

def _all_text(at):
    chunks = (
        [m.value for m in at.markdown]
        + [e.value for e in at.error]
        + [w.value for w in at.warning]
        + [s.value for s in at.success]
        + [i.value for i in at.info]
        + [c.value for c in at.caption]
        + [h.proto.body for h in at.get("html")]
    )
    return "\n".join(chunks)


def test_demo_app_lands_on_canonical_portfolio_and_works_offline(block_all_network):
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception

    # Lands directly on Portfolio with canonical 8 holdings + NVDA watchlist
    assert at.session_state["page"] == "Portfolio"
    text = _all_text(at)
    assert "Session-only workspace" in text
    assert "Public demo · Live market data" not in text
    for ticker in ("AAPL", "MSFT", "JPM", "KO", "XOM", "BRK-B", "RIVN", "RDDT", "NVDA"):
        assert ticker in text
    # No live setup/diagnostics clutter in visitor flow
    for forbidden in ("GEMINI_API_KEY", "FINNHUB_API_KEY", "MARKETAUX_API_KEY",
                      "Storage: local JSON files", "rule_checker", "Computed in Python"):
        assert forbidden not in text

    # Exercise all 6 tabs on Stock page for KO and AAPL completely offline
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "KO"
    for tab_name in ("Overview", "Thesis", "Rule check", "Events and filings", "News", "Thesis history"):
        at.session_state["stock_tab"] = tab_name
        at.run()
        assert not at.exception

    # News tab shows Preetham credit, FinBERT attribution, and honest offline state (zero fabricated headlines)
    at.session_state["stock_tab"] = "News"
    at.run()
    news_text = _all_text(at)
    assert "Preetham Fernandes" in news_text
    assert "ProsusAI/finbert" in news_text
    assert "offline market-data mode" in news_text
    assert "Mock example" not in news_text
    assert "Sample Grid Corp." not in news_text

    # AAPL Overview honestly shows unavailable price & metrics when offline (no fake numbers)
    at.session_state["selected_ticker"] = "AAPL"
    at.session_state["stock_tab"] = "Overview"
    at.run()
    aapl_overview = _all_text(at)
    assert "Price unavailable" in aapl_overview
    assert "Price history is unavailable for AAPL" in aapl_overview

    # Thesis page renders New thesis (with Gemini Suggest disabled before consent) and All theses
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    assert not at.exception
    suggest_btn = next(b for b in at.button if b.label == "Suggest rules from text")
    assert suggest_btn.disabled is True


def test_demo_ticker_validation_uses_offline_us_directory(demo_env, block_all_network):
    assert ticker_validation.check_ticker("KO").is_valid is True
    assert ticker_validation.check_ticker("KO").name == "The Coca-Cola Company"
    assert ticker_validation.check_ticker("AAPL").is_valid is True
    assert ticker_validation.check_ticker("TSLA").is_valid is True
    bad = ticker_validation.check_ticker("ZZZZZ")
    assert bad.is_valid is False
    assert bad.status == ticker_validation.NOT_FOUND


def test_demo_session_isolation_and_zero_disk_writes(block_all_network, tmp_path, monkeypatch):
    # Redirect local storage dirs to tmp_path so we can assert ZERO files are created on disk
    monkeypatch.setattr(portfolio_store, "USER_DIR", tmp_path / "user")
    monkeypatch.setattr(portfolio_store, "USER_PATH", tmp_path / "user" / "portfolio.json")
    monkeypatch.setattr(thesis_store, "USER_DIR", tmp_path / "user")
    monkeypatch.setattr(thesis_store, "USER_PATH", tmp_path / "user" / "theses.json")
    monkeypatch.setattr(fallback_cache, "FALLBACK_DIR", tmp_path / "cache")

    session_a = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    session_b = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()

    # Mutate session A: edit KO thesis to v2 and clear portfolio
    next(b for b in session_a.sidebar.button if b.label == "Stock").click().run()
    session_a.session_state["selected_ticker"] = "KO"
    session_a.session_state["stock_tab"] = "Thesis"
    session_a.run()
    session_a.text_area[0].set_value("Edited KO thesis in session A.")
    next(b for b in session_a.button if b.label == "Save thesis").click().run()
    next(b for b in session_a.sidebar.button if b.label == "Portfolio").click().run()
    session_a.checkbox[0].check().run()
    next(b for b in session_a.button if b.label == "Clear portfolio").click().run()
    assert any("Your portfolio is empty" in i.value for i in session_a.info)

    # Session B must be completely unaffected: still 8 holdings & KO v1
    session_b.run()
    assert len(session_b.session_state["_demo_portfolio_store"]) == 8
    ko_b = [r for r in session_b.session_state["_demo_theses_store"] if r["ticker"] == "KO"]
    assert len(ko_b) == 1 and "dividend" in ko_b[0]["text"]

    # Reloading session A (new AppTest instance) resets cleanly to canonical fixtures
    session_a_reloaded = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert len(session_a_reloaded.session_state["_demo_portfolio_store"]) == 8
    ko_reloaded = [r for r in session_a_reloaded.session_state["_demo_theses_store"] if r["ticker"] == "KO"]
    assert len(ko_reloaded) == 1 and "dividend" in ko_reloaded[0]["text"]

    # Zero files written to local coursework user/cache dirs
    assert not (tmp_path / "user").exists()
    assert not (tmp_path / "cache").exists()
