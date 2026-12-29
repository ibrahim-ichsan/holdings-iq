"""Phase 1C product & UX restoration tests:
- Real SEC EDGAR company journey (search, add to portfolio, write & save thesis, view Stock
  page metrics, past fiscal years, real SEC filings, honest unavailable price/chart/events).
- Ambiguous input handling ("Growth should be above 5%.") requests clarification instead of
  inventing revenue_growth or eps_growth.
- No inline Apply threshold regression; single coherent Thesis tab editing workflow.
- Honest 3-way AI status and clean user-facing wording (no internal identifiers).
"""
import json
import os
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import ENABLE_EDGAR_ENV, MODE_ENV, PUBLIC_DEMO_MODE, STATE_DB_ENV
from src.data_sources import edgar_public
from src.demo.session_state import clear_fallback_state
from src.llm import client as llm_client
from src.llm import thesis_to_rules
from src.ui.thesis_ai import suggestion_messages

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_after_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    clear_fallback_state()
    edgar_public.clear_edgar_public_cache()


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    from config.demo_mode import ENABLE_LIVE_DATA_ENV
    from src.data_sources import market_cache
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "phase1c_state.sqlite3"))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "0")
    monkeypatch.delenv(ENABLE_EDGAR_ENV, raising=False)
    monkeypatch.delenv("EDGAR_IDENTITY", raising=False)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    yield
    os.environ.pop(MODE_ENV, None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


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


def _edgar_facts_for(rev_now, rev_prev, ni_now, ni_prev, eq_now, eq_prev, eps_now, eps_prev):
    return {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-10-01", "end": "2025-09-30", "val": rev_now, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-30", "val": rev_prev, "filed": "2024-11-01"},
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-10-01", "end": "2025-09-30", "val": ni_now, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-30", "val": ni_prev, "filed": "2024-11-01"},
                        ]
                    }
                },
                "StockholdersEquity": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-09-30", "val": eq_now, "filed": "2025-11-01"},
                            {"form": "10-K", "end": "2024-09-30", "val": eq_prev, "filed": "2024-11-01"},
                        ]
                    }
                },
                "LongTermDebtNoncurrent": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-09-30", "val": 50000, "filed": "2025-11-01"},
                            {"form": "10-K", "end": "2024-09-30", "val": 48000, "filed": "2024-11-01"},
                        ]
                    }
                },
                "EarningsPerShareDiluted": {
                    "units": {
                        "USD/shares": [
                            {"form": "10-K", "start": "2024-10-01", "end": "2025-09-30", "val": eps_now, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-30", "val": eps_prev, "filed": "2024-11-01"},
                        ]
                    }
                },
            }
        }
    }


def _edgar_submissions(cik_int):
    return {
        "cik": str(cik_int),
        "filings": {
            "recent": {
                "form": ["8-K", "DEF 14A", "10-Q"],
                "filingDate": ["2026-11-15", "2026-08-20", "2026-08-01"],
                "accessionNumber": ["0000320193-26-000101", "0000320193-26-000088", "0000320193-26-000077"],
                "items": [["2.02", "9.01"], [], []],
            }
        },
    }


# --- 1. Ambiguous input handling ("Growth should be above 5%.") -----------------------

def test_ambiguous_growth_drops_guessed_metric_and_asks_clarification():
    text = "Growth should be above 5%."
    # Case A: Gemini guesses revenue_growth -> Python drops it as ambiguous and asks clarification
    guessed = {"rules": [{"metric": "revenue_growth", "operator": ">", "value": 0.05}]}
    res_a = thesis_to_rules.check_proposals(guessed, text)
    assert res_a["rules"] == []
    assert [d["kind"] for d in res_a["dropped"]] == ["ambiguous"]
    _, msgs_a = suggestion_messages({**res_a, "existing": []}, 0)
    assert any(k == "warning" and "Revenue growth or EPS growth" in m for k, m in msgs_a)

    # Case B: Gemini omits it properly -> Python still surfaces the clarification warning
    omitted = {"rules": []}
    res_b = thesis_to_rules.check_proposals(omitted, text)
    assert res_b["rules"] == []
    assert res_b.get("clarifications") == ["Growth should be above 5%."]
    _, msgs_b = suggestion_messages({**res_b, "existing": []}, 0)
    assert any(k == "warning" and "Revenue growth or EPS growth" in m for k, m in msgs_b)


def test_qualified_revenue_and_eps_growth_are_not_flagged_ambiguous():
    text = "Revenue growth should be above 5% and EPS growth above 8%."
    data = {"rules": [
        {"metric": "revenue_growth", "operator": ">", "value": 0.05},
        {"metric": "eps_growth", "operator": ">", "value": 0.08},
    ]}
    res = thesis_to_rules.check_proposals(data, text)
    assert len(res["rules"]) == 2
    assert res["dropped"] == []
    assert "clarifications" not in res


# --- 2. SEC EDGAR real company filings parser -----------------------------------------

def test_filings_from_submissions_parses_real_sec_forms_and_urls():
    res = edgar_public.filings_from_submissions(
        "AAPL", _edgar_submissions(320193), today=date(2026, 12, 28)
    )
    assert res is not None
    assert res["source"] == "SEC EDGAR"
    assert len(res["filings"]) == 2      # 8-K and DEF 14A kept; 10-Q filtered out
    assert res["filings"][0]["form"] == "8-K"
    assert res["filings"][0]["labels"] == ["Results announced"]
    assert res["filings"][0]["url"].startswith("https://www.sec.gov/Archives/edgar/data/320193/")


# --- 3. Complete real-company journey (AAPL + MSFT) via SEC EDGAR ---------------------

def test_real_company_journey_aapl_and_msft_with_honest_unavailable_states(monkeypatch):
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Test test@example.com")
    monkeypatch.setenv("GEMINI_API_KEY", "server-key")

    facts_by_cik = {
        "0000320193": _edgar_facts_for(416000, 391000, 108000, 94000, 64000, 57000, 7.12, 6.08),
        "0000789019": _edgar_facts_for(281000, 245000, 101000, 88000, 290000, 268000, 13.60, 11.80),
    }
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda identity: {})
    monkeypatch.setattr(edgar_public, "_fetch_companyfacts_json",
                        lambda cik, identity: facts_by_cik.get(cik))
    monkeypatch.setattr(edgar_public, "_fetch_submissions_json",
                        lambda cik, identity: _edgar_submissions(int(cik)))
    monkeypatch.setattr(edgar_public, "_fetch_filing_index_json",
                        lambda cik_num, acc, identity: {"directory": {"item": []}})

    # Mock Gemini returning structured rules for AAPL and MSFT
    def fake_gen(key, prompt, system, json_output, temperature, output_tokens=None):
        if "AAPL" in prompt:
            return json.dumps({"rules": [
                {"metric": "revenue_growth", "operator": ">", "value": 0.05},
                {"metric": "roe", "operator": ">", "value": 0.20},
            ]})
        return json.dumps({"rules": [
            {"metric": "revenue_growth", "operator": ">", "value": 0.10},
            {"metric": "net_margin", "operator": ">", "value": 0.30},
        ]})

    monkeypatch.setattr(llm_client, "_generate", fake_gen)

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    next(b for b in at.button if b.label == "Accept & continue").click().run()
    assert any("AI ready" in m.value for m in at.sidebar.markdown)

    # Clear seed so we exercise a complete clean add -> thesis -> rule check for AAPL & MSFT
    at.checkbox[0].check().run()
    next(b for b in at.button if b.label == "Clear portfolio").click().run()
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    at.checkbox[0].check().run()
    next(b for b in at.button if b.label == "Clear all theses").click().run()

    # 1) Add real stock AAPL on Portfolio page
    next(b for b in at.sidebar.button if b.label == "Portfolio").click().run()
    add_picker = next(s for s in at.selectbox if s.label == "Company or ticker")
    assert "AAPL · Apple Inc." in add_picker.options
    assert "MSFT · Microsoft Corp." in add_picker.options
    add_picker.set_value("AAPL · Apple Inc.")
    at.number_input[0].set_value(10)
    at.number_input[1].set_value(200)
    next(b for b in at.button if b.label == "Add stock").click().run()
    assert not at.exception
    assert any("AAPL added. Write a thesis now or come back later." in s.value for s in at.success)

    # 2) Write a thesis for AAPL using AI rule suggestion, then save
    next(b for b in at.button if b.label == "Write a thesis for AAPL").click().run()
    assert at.session_state["page"] == "Thesis"
    at.text_area[0].set_value("Ecosystem moat: revenue growth above 5% and ROE above 20%.")
    next(b for b in at.button if b.label == "Suggest rules from text").click().run()
    assert "Added 2 rules from your text" in _all_text(at)
    next(b for b in at.button if b.label == "Save thesis").click().run()
    assert not at.exception
    assert at.session_state["selected_ticker"] == "AAPL"
    assert at.session_state["stock_tab"] == "Rule check"
    aapl_rule_text = _all_text(at)
    assert "AAPL" in aapl_rule_text and "Apple Inc." in aapl_rule_text
    assert "Price unavailable" in aapl_rule_text     # NEVER fabricates a synthetic price!
    assert "SEC EDGAR" in aapl_rule_text
    assert ":green-badge[Pass]" in aapl_rule_text
    assert not [b for b in at.button if b.label == "Apply threshold"]

    # 3) Check Overview tab (honest unavailable price chart + real SEC metrics + n/a P/E)
    at.session_state["stock_tab"] = "Overview"
    at.run()
    assert "Price history is unavailable for AAPL" in _all_text(at)

    # 4) Check Events and filings tab (honest unavailable dates + real SEC 8-K/DEF 14A filings)
    at.session_state["stock_tab"] = "Events and filings"
    at.run()
    ev_text = _all_text(at)
    assert "Earnings and dividend dates are unavailable" in ev_text
    assert "Results announced" in ev_text
    assert "https://www.sec.gov/Archives/edgar/data/320193/" in ev_text

    # 5) Also write & save a thesis for MSFT and verify its Rule check passes
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    picker = next(s for s in at.selectbox if s.label == "Company or ticker")
    picker.set_value("MSFT · Microsoft Corp.").run()
    at.text_area[0].set_value("Cloud scale: revenue growth above 10% and net margin above 30%.")
    next(b for b in at.button if b.label == "Suggest rules from text").click().run()
    next(b for b in at.button if b.label == "Save thesis").click().run()
    assert at.session_state["selected_ticker"] == "MSFT"
    assert ":green-badge[Pass]" in _all_text(at)


def test_sec_directory_preserves_canonical_company_names(monkeypatch):
    """Built-in canonical names (e.g. KO, AAPL) remain clean even when SEC JSON is loaded."""
    from src.data_sources import company_list as cl

    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Test test@example.com")
    monkeypatch.setattr(
        edgar_public, "_fetch_sec_tickers_json",
        lambda identity: {
            "0": {"ticker": "KO", "cik_str": 21344, "title": "COCA COLA CO"},
            "1": {"ticker": "ORCL", "cik_str": 1341439, "title": "ORACLE CORP"},
        },
    )
    names = dict(cl.company_list())
    assert names["KO"] == "The Coca-Cola Company"
    assert names["AAPL"] == "Apple Inc."
    assert names["ORCL"] == "ORACLE CORP"
