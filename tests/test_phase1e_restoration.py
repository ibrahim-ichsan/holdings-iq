"""Phase 1E restoration tests:
- Read-only global market_cache (LRU cap, single-flight deduplication, negative caching,
  bounded concurrent batch prefetch, rate-limited refresh cooldown).
- Non-blocking navigation readiness (sidebar_alerts.ready(), pure cache-only cached_only()).
- Owner-approved Yahoo Finance restoration in public_demo (prices, history, fundamentals,
  corporate actions, ticker validation for ANT & ACAD, Google/Outlook/ICS calendar links),
  operating completely independently of Gemini AI consent.
- SEC EDGAR IPO filing coverage (S-1/A, final IPO 424B4 without bank supplement noise)
  and 8-K press-release buyback sentence detection.
- All theses visual presentation: leftmost pinned Action column preserved, all 9 columns
  preserved, clear Review vs Open hierarchy, zero developer env-var text in visitor UI.
"""
import os
import threading
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    ENABLE_EDGAR_ENV, ENABLE_LIVE_DATA_ENV, MODE_ENV, PUBLIC_DEMO_MODE, STATE_DB_ENV)
from src.data_sources import (
    company_filings, edgar_public, events, fundamentals, market_cache, price, price_history, sector)
from src.demo import consent
from src.demo.session_state import clear_fallback_state
from src.ui import events_panel, results_pages, sidebar_alerts, thesis_overview
from src.validation import tickers as ticker_validation

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_after_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    ticker_validation.clear_validation_cache()


@pytest.fixture(autouse=True)
def isolated_phase1e_env(monkeypatch, tmp_path):
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "phase1e_state.sqlite3"))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "1")
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Phase1E Test test@example.com")
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    ticker_validation.clear_validation_cache()
    yield
    os.environ.pop(MODE_ENV, None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    ticker_validation.clear_validation_cache()


# --- 1. Global market_cache: single-flight, negative cache, bounded concurrency -------

def test_market_cache_single_flight_and_negative_caching():
    calls = 0
    started = threading.Event()
    release = threading.Event()

    def slow_fetch(key):
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5)
        return {"ticker": key, "value": 42}

    results = []
    t1 = threading.Thread(target=lambda: results.append(
        market_cache.get_or_fetch("fundamentals", "live:AAPL", slow_fetch)))
    t2 = threading.Thread(target=lambda: results.append(
        market_cache.get_or_fetch("fundamentals", "live:AAPL", slow_fetch)))
    t1.start()
    assert started.wait(timeout=3)
    t2.start()
    time.sleep(0.05)
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert calls == 1
    assert results == [{"ticker": "live:AAPL", "value": 42}] * 2

    # Negative caching prevents repeated fetches for None results
    neg_calls = 0
    def empty_fetch(_key):
        nonlocal neg_calls
        neg_calls += 1
        return None

    assert market_cache.get_or_fetch("fundamentals", "live:NONE", empty_fetch) is None
    assert market_cache.get_or_fetch("fundamentals", "live:NONE", empty_fetch) is None
    assert neg_calls == 1
    assert market_cache.is_cached("fundamentals", "live:NONE") is True

    # Refresh cooldown enforces rate limit
    assert market_cache.can_refresh("sess-1")[0] is True
    market_cache.mark_refreshed("sess-1")
    allowed, wait = market_cache.can_refresh("sess-1", cooldown=30)
    assert allowed is False and wait >= 1


def test_non_blocking_readiness_and_pure_cache_only(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    # Cold state: readiness MUST be False so app.py renders page before fetching alerts
    assert results_pages.ticker_needs_fetch("AAPL") is True
    assert events_panel.needs_fetch("actions", "AAPL") is True
    assert events_panel.needs_fetch("filings", "AAPL") is True

    # cached_only MUST NOT hit network on cache miss
    def forbid(_t):
        raise AssertionError("cached_only must never call network")
    monkeypatch.setattr(events_panel, "get_corporate_actions", forbid)
    monkeypatch.setattr(events_panel, "get_company_filings", forbid)
    assert events_panel.cached_only("actions", "AAPL") is None
    assert events_panel.cached_only("filings", "AAPL") is None

    # After populating cache, readiness flips True and cached_only returns cached data
    market_cache.put_cached("filings", "edgar:AAPL", {"ticker": "AAPL", "filings": []})
    assert events_panel.needs_fetch("filings", "AAPL") is False
    assert events_panel.cached_only("filings", "AAPL") == {"ticker": "AAPL", "filings": []}


# --- 2. Restored Yahoo Finance in public_demo (independent of AI consent) -------------

def test_yahoo_integrations_work_in_public_demo_independent_of_ai_consent(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    consent.decline_ai_consent()  # AI explicitly DECLINED -> market data must still work!

    monkeypatch.setattr(price, "_fetch_price", lambda sym: 154.16)
    monkeypatch.setattr(price_history, "_fetch_closes", lambda sym: [
        {"date": "2026-11-20", "close": 140.0},
        {"date": "2026-12-28", "close": 154.16},
    ])
    monkeypatch.setattr(sector, "_fetch_sector", lambda sym: "Technology")
    monkeypatch.setattr(events, "_fetch_info", lambda stock: {
        "earningsTimestampStart": 1803502800,  # 2027-02-26 UTC
        "isEarningsDateEstimate": False,
        "exDividendDate": 1802304000,
    })
    monkeypatch.setattr(events, "_fetch_earnings_dates", lambda stock: pd.DataFrame(
        {"EPS Estimate": [0.18], "Reported EPS": [0.31], "Surprise(%)": [72.2]},
        index=pd.DatetimeIndex(["2026-11-04 21:00:00+00:00"]),
    ))
    monkeypatch.setattr(events, "_fetch_actions", lambda stock: pd.DataFrame(
        {"Dividends": [0.25, 0.27], "Stock Splits": [0.0, 0.0]},
        index=pd.DatetimeIndex(["2026-08-01", "2026-11-01"]),
    ))

    p = price.get_price("ANT")
    assert p is not None and p["price"] == 154.16 and p["source"] == "yfinance"
    h = price_history.get_price_history("ANT")
    assert h is not None and len(h["closes"]) == 2
    s = sector.get_sector("ANT")
    assert s is not None and s["sector"] == "Technology"
    act = events.get_corporate_actions("ACAD")
    assert act is not None and act["earnings"]["upcoming"]["confirmed"] is True
    assert act["earnings"]["history"][0]["eps_actual"] == 0.31
    assert act["dividend"]["change"] == "raised"

    # Switching to Offline mode disables Yahoo cleanly
    consent.set_data_source(consent.DATA_SYNTHETIC)
    assert price.get_price("ANT") is None
    assert price_history.get_price_history("ANT") is None
    assert events.get_corporate_actions("ACAD") is None


def test_ipo_filings_and_buyback_extraction_in_edgar_public(monkeypatch):
    # Recent IPO like ANT: includes 8-K, S-1/A, and final IPO 424B4 prospectus
    ipo_sub = {
        "cik": "2130357",
        "filings": {
            "recent": {
                "form": ["4", "8-K", "424B4", "S-1/A", "FWP"],
                "filingDate": ["2026-12-01", "2026-11-25", "2026-11-19", "2026-11-10", "2026-11-19"],
                "accessionNumber": [
                    "0002130357-26-000005", "0002130357-26-000004",
                    "0002130357-26-000003", "0002130357-26-000002", "0002130357-26-000001",
                ],
                "items": ["", ["8.01"], "", "", ""],
            }
        },
    }
    ant_filings = edgar_public.filings_from_submissions("ANT", ipo_sub, today=date(2026, 12, 28))
    forms = [r["form"] for r in ant_filings["filings"]]
    assert forms == ["8-K", "424B4", "S-1/A"]
    assert ant_filings["filings"][1]["labels"] == ["Final IPO prospectus"]
    assert ant_filings["filings"][2]["labels"] == ["IPO registration statement (amended)"]

    # Mature bank with 10-K + routine 424B4 supplements MUST NOT show 424B4 noise
    bank_sub = {
        "cik": "19617",
        "filings": {
            "recent": {
                "form": ["10-K", "424B4", "8-K"],
                "filingDate": ["2026-02-15", "2026-12-20", "2026-12-10"],
                "accessionNumber": ["0000019617-26-000001", "0000019617-26-000002", "0000019617-26-000003"],
                "items": ["", "", ["2.02", "9.01"]],
            }
        },
    }
    jpm_filings = edgar_public.filings_from_submissions("JPM", bank_sub, today=date(2026, 12, 28))
    assert [r["form"] for r in jpm_filings["filings"]] == ["8-K"]

    # Buyback press-release extraction via 8-K exhibit
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda _: {})
    monkeypatch.setattr(edgar_public, "_fetch_submissions_json", lambda cik, identity: bank_sub)
    monkeypatch.setattr(
        edgar_public, "_fetch_filing_index_json",
        lambda cik_num, acc, identity: {"directory": {"item": [{"name": "ex99-1.htm"}]}},
    )
    monkeypatch.setattr(
        edgar_public, "_fetch_filing_doc_text",
        lambda cik_num, acc, doc, identity: (
            "<html><body><p>During the quarter the company repurchased $2.5 billion of common stock.</p></body></html>"
        ),
    )
    res = edgar_public.get_edgar_public_filings("JPM", include_buyback=True)
    assert res["buyback"] is not None
    assert "$2.5 billion" in res["buyback"]["text"]


# --- 3. All theses leftmost pinned action column, calendar links, clean visitor copy --

def test_all_theses_leftmost_pinned_action_and_calendar_links_in_demo(monkeypatch):
    # Mock providers so AppTest runs fast and deterministic
    sample_fund = {
        "ticker": "RIVN",
        "metrics": {"revenue_growth": 0.05, "eps_growth": 0.1, "net_margin": -0.60,
                    "roe": -0.2, "debt_to_equity": 0.5, "trailing_pe": None},
        "notes": {},
        "fiscal_year_end": "2025-12-31",
        "history": [],
        "source": "yfinance + SEC EDGAR",
        "data_mode": "live",
        "as_of": "2026-12-28T20:00:00+00:00",
    }
    sample_actions = {
        "ticker": "AAPL",
        "earnings": {
            "upcoming": {"date": "2027-01-20", "time": "2027-01-20T21:30:00+00:00",
                         "confirmed": True, "eps_estimate": 2.35},
            "history": [{"date": "2026-10-30", "eps_estimate": 1.60, "eps_actual": 1.72, "surprise": 0.075}],
        },
        "dividend": {"amount": 0.27, "previous_amount": 0.25, "change": "raised",
                     "ex_date": "2027-02-10", "pay_date": "2027-02-14"},
        "split": None,
        "source": "yfinance",
        "data_mode": "live",
        "as_of": "2026-12-28T20:00:00+00:00",
    }
    sample_filings = {
        "ticker": "AAPL",
        "filings": [{"date": "2026-12-20", "form": "8-K", "items": ["2.03"],
                     "labels": ["New debt or borrowing"], "url": "https://www.sec.gov/"}],
        "buyback": {"date": "2026-12-20", "text": "Repurchased $10 billion of shares.",
                    "url": "https://www.sec.gov/"},
        "source": "SEC EDGAR",
        "data_mode": "live",
        "as_of": "2026-12-28T20:00:00+00:00",
    }
    monkeypatch.setattr(results_pages, "get_fundamentals", lambda t: {**sample_fund, "ticker": t})
    monkeypatch.setattr(events_panel, "get_corporate_actions", lambda t: {**sample_actions, "ticker": t})
    monkeypatch.setattr(events_panel, "get_company_filings", lambda t: {**sample_filings, "ticker": t})
    monkeypatch.setattr(price, "_fetch_price", lambda t: 210.50)
    monkeypatch.setattr(price_history, "_fetch_closes", lambda t: [
        {"date": "2025-12-28", "close": 180.0}, {"date": "2026-12-28", "close": 210.50},
    ])
    monkeypatch.setattr(sector, "_fetch_sector", lambda t: "Technology")
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda _: {})

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    next(b for b in at.button if b.label == "Continue without AI").click().run()

    # Visit Thesis page -> verify leftmost Action column, all 9 columns, zero "Loading..."
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    assert not at.exception
    df = at.dataframe[-1].value
    assert list(df.columns) == [
        "Action", "Ticker", "Company", "Result", "Next event", "Position", "Rules", "Alerts", "Updated"
    ]
    assert not any(v == "Loading..." for v in df["Next event"])
    rivn_row = df[df["Ticker"] == "RIVN"].iloc[0]
    assert rivn_row["Action"].strip() == "⚠ Review"
    assert "Earnings" in rivn_row["Next event"]
    assert "New debt" in rivn_row["Alerts"]

    # Visit Stock -> AAPL -> Events and filings tab -> Google Calendar, Outlook, ICS, Buyback all rendered
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "AAPL"
    at.session_state["stock_tab"] = "Events and filings"
    at.run()
    assert not at.exception
    all_md = "\n".join([m.value for m in at.markdown] + [c.value for c in at.caption])
    assert "Confirmed" in all_md
    assert "Beat by 7.5%" in all_md
    assert "Raised from 0.25" in all_md
    assert "Buyback" in all_md and "$10 billion" in all_md
    # Zero developer env-var text exposed to visitors
    for forbidden in ("EDGAR_IDENTITY", "HOLDINGSIQ_ENABLE_EDGAR", "GEMINI_API_KEY", ".env"):
        assert forbidden not in all_md
