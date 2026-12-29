"""Phase 1D regression suite: exact ed3dac5 canonical seed restoration, KO discoverability
flows (adapted from test_ko.py for demo_app.py), unseeded symbol flow, distinct reset
semantics, both consent paths, offline resilience, and rule edge cases.
"""
import json
import os
import socket
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    ENABLE_EDGAR_ENV, MODE_ENV, PUBLIC_DEMO_MODE, STATE_DB_ENV)
from src.analysis.rule_checker import (
    BREACH, NOT_AVAILABLE, PASS, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW,
    check_rules, overall_result)
from src.data_sources import edgar_public
from src.demo.fixtures import (
    PORTFOLIO_FIXTURE, THESES_FIXTURE, breach_gap_sentence,
    load_demo_portfolio_fixture, load_demo_theses_fixture)
from src.demo.session_state import clear_fallback_state
from src.storage import portfolio_store as ps
from src.storage import thesis_store as ts
from src.ui.company_picker import search_display_label

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_demo_mode_after_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    clear_fallback_state()
    edgar_public.clear_edgar_public_cache()


@pytest.fixture(autouse=True)
def isolated_phase1d_env(monkeypatch, tmp_path):
    from config.demo_mode import ENABLE_LIVE_DATA_ENV
    from src.data_sources import market_cache
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "phase1d_state.sqlite3"))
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


@pytest.fixture
def block_all_network(monkeypatch):
    def forbid(*args, **kwargs):
        raise AssertionError(f"Unexpected network call: {args} {kwargs}")

    monkeypatch.setattr(socket, "create_connection", forbid)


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


def _press(at, label):
    btn = next(b for b in at.button if b.label == label)
    btn.click().run()
    assert not at.exception
    return at


def _picker(at):
    return next(s for s in at.selectbox if s.label == "Company or ticker")


def _all_theses_df(at):
    assert at.dataframe, "Expected All theses dataframe to be rendered"
    return at.dataframe[-1].value


def _thesis_row(at, ticker):
    df = _all_theses_df(at)
    matches = df[df["Ticker"] == ticker]
    assert len(matches) == 1, f"Expected exactly 1 row for {ticker}, got {len(matches)}"
    return matches.iloc[0]


def _add_holding(at, option_value, shares, cost):
    next(b for b in at.sidebar.button if b.label == "Portfolio").click().run()
    _picker(at).set_value(option_value)
    at.number_input[0].set_value(shares)
    at.number_input[1].set_value(cost)
    _press(at, "Add stock")
    return at


# --- 1. Exact canonical ed3dac5 seed verification -------------------------------------

def test_canonical_ed3dac5_seed_exact_structure_and_deep_copy():
    raw_portfolio = json.loads(PORTFOLIO_FIXTURE.read_text(encoding="utf-8"))
    raw_theses = json.loads(THESES_FIXTURE.read_text(encoding="utf-8"))

    p1 = load_demo_portfolio_fixture()
    p2 = load_demo_portfolio_fixture()
    t1 = load_demo_theses_fixture()
    t2 = load_demo_theses_fixture()

    assert p1 == raw_portfolio
    assert t1 == raw_theses
    assert [h["ticker"] for h in p1] == [
        "AAPL", "MSFT", "JPM", "KO", "XOM", "BRK-B", "RIVN", "RDDT"
    ]
    assert len(p1) == 8
    assert len(t1) == 10

    # Verify preserved fractional shares, KO exact entry, AAPL v1/v2, NVDA watchlist
    by_ticker = {h["ticker"]: h for h in p1}
    assert by_ticker["BRK-B"]["shares"] == 12.5
    assert by_ticker["KO"] == {"ticker": "KO", "shares": 60, "avg_cost": 58.0}

    latest = ts.latest_by_ticker(t1)
    assert len(latest) == 9
    assert latest["NVDA"]["status"] == "considering"
    assert [r["version"] for r in t1 if r["ticker"] == "AAPL"] == [1, 2]
    assert latest["KO"]["version"] == 1
    assert latest["KO"]["status"] == "purchased"
    assert latest["KO"]["rules"] == []
    assert "dividend" in latest["KO"]["text"]

    # Deep copies must be isolated
    p1[0]["shares"] = 999
    t1[0]["text"] = "mutated"
    assert p2[0]["shares"] == 40
    assert t2[0]["text"] != "mutated"


# --- 2. Partial name search ("KO", "Coca-Cola", "Coca Cola") --------------------------

@pytest.mark.parametrize("query", ["KO", "Coca-Cola", "Coca Cola", "coca cola", "coca-cola"])
def test_ko_search_display_label_matches_all_variants(query):
    option = "KO · The Coca-Cola Company"
    label = search_display_label(option)
    assert query.lower() in label.lower()
    saved_label = search_display_label(option, existing_tickers={"KO"})
    assert query.lower() in saved_label.lower()
    assert "Thesis saved" in saved_label


# --- 3. Adapted test_ko_seeded on demo_app.py -----------------------------------------

def test_ko_seeded_on_demo_app_offline(block_all_network):
    """Adapted from test_ko.py::test_ko_seeded for demo_app.py with session storage."""
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception

    # Lands directly on Portfolio with canonical 8 holdings & 10 thesis records
    assert at.session_state["page"] == "Portfolio"
    _press(at, "Continue without AI")
    holdings = at.session_state["_demo_portfolio_store"]
    theses = at.session_state["_demo_theses_store"]
    assert len(holdings) == 8 and len(theses) == 10

    # KO is clearly shown as "Thesis saved · No rules yet" (never hidden or misleading)
    port_text = _all_text(at)
    assert "KO" in port_text and "The Coca-Cola Company" in port_text
    assert "Thesis saved · No rules yet" in port_text
    assert "NVDA" in port_text  # Watchlist visible

    # Add 2 more KO shares at $58 -> 62 shares, 1 thesis, no spurious v2
    _add_holding(at, "KO · The Coca-Cola Company", 2, 58)
    assert [h["shares"] for h in at.session_state["_demo_portfolio_store"] if h["ticker"] == "KO"] == [62]
    assert len([r for r in at.session_state["_demo_theses_store"] if r["ticker"] == "KO"]) == 1
    assert any("KO added to your portfolio. Existing thesis kept." in s.value for s in at.success)

    # Immediate action opens KO straight to Stock -> Thesis with saved dividend rationale
    _press(at, "Open KO thesis")
    assert at.session_state["selected_ticker"] == "KO"
    assert at.session_state["stock_tab"] == "Thesis"
    assert "dividend" in at.text_area[0].value

    # Go to Thesis page and search KO in New thesis -> explains thesis exists + direct button
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    thesis_text = _all_text(at)
    ko_row = _thesis_row(at, "KO")
    assert ko_row["Result"] == "Thesis saved · No rules yet"
    assert ko_row["Action"] == "Open thesis"
    assert "Holdings without a thesis" not in thesis_text  # all 8 seeded holdings have theses
    _picker(at).set_value("KO · The Coca-Cola Company").run()
    assert not at.exception
    assert any("already has a saved thesis" in i.value for i in at.info)
    assert any(b.label == "Open KO thesis" for b in at.button)

    # Clicking Open KO thesis routes straight to Stock -> Thesis and clears the New thesis picker
    _press(at, "Open KO thesis")
    assert at.session_state["selected_ticker"] == "KO"
    assert at.session_state["stock_tab"] == "Thesis"
    assert "dividend" in at.text_area[0].value

    # Explicit edit creates v2; Thesis history shows v2 and v1
    at.text_area[0].set_value(
        "Long-term dividend holding. Strong global brand, pricing power, and trustworthy management."
    )
    _press(at, "Save thesis")
    ko_versions = [r["version"] for r in at.session_state["_demo_theses_store"] if r["ticker"] == "KO"]
    assert ko_versions == [1, 2]
    at.session_state["stock_tab"] = "Thesis history"
    at.run()
    hist_text = _all_text(at)
    assert "v2" in hist_text and "v1" in hist_text


# --- 4. Adapted test_ko_new (blank KO fixture) on demo_app.py -------------------------

@pytest.mark.parametrize("consent_btn", ["Continue without AI", "Accept & continue"])
def test_ko_blank_fixture_both_consent_paths(block_all_network, consent_btn):
    """Adapted from test_ko.py::test_ko_new: clean KO add from empty portfolio & theses.

    Verifies BOTH consent paths ('Continue without AI' and 'Accept & continue' when AI
    provider is unavailable) allow searching KO, adding 2 shares @ $58, finding KO via
    'Holdings without a thesis', saving a text-only thesis (v1), keeping 1 row in All
    theses across navigation, and editing explicitly to v2.
    """
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    _press(at, consent_btn)

    # Clear portfolio via UI
    at.checkbox[0].check().run()
    _press(at, "Clear portfolio")
    assert at.session_state["_demo_portfolio_store"] == []

    # Clear all theses via UI
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    at.checkbox[0].check().run()
    _press(at, "Clear all theses")
    assert at.session_state["_demo_theses_store"] == []

    # Add 2 shares of KO at $58
    _add_holding(at, "KO · The Coca-Cola Company", 2, 58)
    assert any("KO added. Write a thesis now or come back later." in s.value for s in at.success)
    assert any(b.label == "Write a thesis for KO" for b in at.button)
    assert any(b.label == "Write thesis" for b in at.button)  # persistent row action
    assert at.session_state["_demo_theses_store"] == []  # never auto-invents rationale

    # Navigate directly to Thesis from the sidebar (owner's exact navigation path!)
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    thesis_text = _all_text(at)
    assert "Holdings without a thesis" in thesis_text
    assert "KO" in thesis_text and "The Coca-Cola Company" in thesis_text

    # Click Write thesis inside Holdings without a thesis -> prefills KO
    next(b for b in at.button if b.key == "missing_thesis_KO").click().run()
    assert _picker(at).value == "KO · The Coca-Cola Company"

    # Save text-only thesis -> v1 saved, opens Stock -> Rule check
    at.text_area[0].set_value("Testing a text-only Coca-Cola thesis.")
    _press(at, "Save thesis")
    assert at.session_state["selected_ticker"] == "KO"
    assert at.session_state["stock_tab"] == "Rule check"
    assert "Thesis saved · No rules yet" in _all_text(at)
    assert "Testing a text-only Coca-Cola thesis." in _all_text(at)

    # Ordinary navigation back to Thesis -> 1 KO row in All theses, removed from missing section
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    thesis_after = _all_text(at)
    assert "Holdings without a thesis" not in thesis_after
    ko_row = _thesis_row(at, "KO")
    assert ko_row["Result"] == "Thesis saved · No rules yet"
    assert ko_row["Action"] == "Open thesis"
    assert str(ko_row["Updated"]).startswith("v1")
    assert len(at.session_state["_demo_theses_store"]) == 1
    assert at.session_state["_demo_theses_store"][0]["version"] == 1

    # Reopen KO via Portfolio's Open thesis button -> straight to Stock -> Thesis, edit to v2
    next(b for b in at.sidebar.button if b.label == "Portfolio").click().run()
    next(b for b in at.button if b.label == "Open thesis").click().run()
    assert at.session_state["selected_ticker"] == "KO"
    assert at.session_state["stock_tab"] == "Thesis"
    assert "Testing a text-only Coca-Cola thesis." in at.text_area[0].value

    at.text_area[0].set_value("Testing a text-only Coca-Cola thesis — updated v2.")
    _press(at, "Save thesis")
    assert [r["version"] for r in at.session_state["_demo_theses_store"]] == [1, 2]
    at.session_state["stock_tab"] = "Thesis history"
    at.run()
    hist = _all_text(at)
    assert "v2" in hist and "v1" in hist


# --- 5. Unseeded symbol flow (TSLA) on restored seed ----------------------------------

def test_unseeded_symbol_tsla_add_and_thesis_flow_on_restored_seed(block_all_network):
    """Restoring the canonical seed must not mask adding a brand-new unseeded company."""
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    _press(at, "Continue without AI")

    # Add unseeded symbol TSLA (not in the 8 seeded holdings or 9 seeded theses)
    _add_holding(at, "TSLA · Tesla, Inc.", 5, 250)
    assert any("TSLA added. Write a thesis now or come back later." in s.value for s in at.success)
    assert any(b.label == "Write thesis" for b in at.button)

    # Sidebar -> Thesis shows TSLA in Holdings without a thesis
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    assert "Holdings without a thesis" in _all_text(at)
    next(b for b in at.button if b.key == "missing_thesis_TSLA").click().run()
    assert _picker(at).value == "TSLA · Tesla, Inc."

    # Save text-only thesis for TSLA
    at.text_area[0].set_value("Long-term energy storage and software growth thesis.")
    _press(at, "Save thesis")
    assert at.session_state["selected_ticker"] == "TSLA"
    assert len([r for r in at.session_state["_demo_theses_store"] if r["ticker"] == "TSLA"]) == 1

    # Return to Thesis -> Holdings without a thesis is gone, TSLA is in All theses
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    assert "Holdings without a thesis" not in _all_text(at)
    tsla_row = _thesis_row(at, "TSLA")
    assert tsla_row["Result"] == "Thesis saved · No rules yet"
    assert tsla_row["Action"] == "Open thesis"


# --- 6. Distinct reset semantics (portfolio-only vs theses-only vs full reset) --------

def test_distinct_portfolio_only_theses_only_and_full_session_resets(block_all_network):
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    _press(at, "Continue without AI")

    # Clear both portfolio and theses
    at.checkbox[0].check().run()
    _press(at, "Clear portfolio")
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    at.checkbox[0].check().run()
    _press(at, "Clear all theses")
    assert at.session_state["_demo_portfolio_store"] == []
    assert at.session_state["_demo_theses_store"] == []

    # 1) Portfolio-only reset restores 8 holdings while keeping theses empty
    next(b for b in at.sidebar.button if b.label == "Portfolio").click().run()
    at.checkbox[0].check().run()
    _press(at, "Reset to demo portfolio")
    assert len(at.session_state["_demo_portfolio_store"]) == 8
    assert at.session_state["_demo_theses_store"] == []

    # 2) Clear portfolio again, then theses-only reset restores 10 theses while keeping portfolio empty
    at.checkbox[0].check().run()
    _press(at, "Clear portfolio")
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    at.checkbox[0].check().run()
    _press(at, "Replace all theses with demo theses")
    assert at.session_state["_demo_portfolio_store"] == []
    assert len(at.session_state["_demo_theses_store"]) == 10

    # 3) Clear theses too, then sidebar 'Reset entire demo session' restores BOTH and returns to Portfolio
    at.checkbox[0].check().run()
    _press(at, "Clear all theses")
    next(b for b in at.sidebar.button if b.label == "Reset demo session").click().run()
    assert not at.exception
    assert at.session_state["page"] == "Portfolio"
    assert len(at.session_state["_demo_portfolio_store"]) == 8
    assert len(at.session_state["_demo_theses_store"]) == 10


# --- 7. Rule evaluation edge cases preserved ------------------------------------------

def test_rule_edge_cases_18_pass_12_breach_15_strict_and_missing_roe():
    rule = [{"metric": "roe", "operator": ">", "value": 0.15}]

    t_pass = check_rules(rule, {"metrics": {"roe": 0.18}, "notes": {}})
    assert t_pass[0]["status"] == PASS
    assert overall_result(t_pass) == RESULT_PASS

    t_breach = check_rules(rule, {"metrics": {"roe": 0.12}, "notes": {}})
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
        {"metrics": {"roe": None, "debt_to_equity": 0.5},
         "notes": {"roe": "Unavailable in filing"}},
    )
    assert t_missing[0]["status"] == NOT_AVAILABLE
    assert overall_result(t_missing) == RESULT_PARTIAL
    assert overall_result(t_missing) != RESULT_PASS
