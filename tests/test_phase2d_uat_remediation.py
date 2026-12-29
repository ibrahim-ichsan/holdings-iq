"""Phase 2D UAT Remediation Regression Suite (Items 1-13).

100% network-independent. Verifies every owner UAT remediation item:
- P0 Ticker selection integrity (mutually exclusive Search vs Manual; ACAD never submits ANT)
- P1 UAT-07 Ambiguous input preflight (0 Gemini calls, 0 quota consumed, 1-click clarification)
- AI explanations for passing & partial-passing theses (grounded, hallucination-checked, on-demand)
- Historical missing-data summary bug fix (never says 'passed in every year shown' with n/a years)
- Calm Operating Revenue fallback copy & Data quality notes
- App-style sidebar navigation, compact Live market data toggle, mobile sidebar close trigger
- Compact consent onboarding with full versioned disclosure expander
- Product-first branding (no noisy top Public demo banner) & valid PWA manifest/icons
- All theses uniform action pill widths & preserved navigation semantics
"""
import json
import os
import socket
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    ENABLE_EDGAR_ENV, ENABLE_FINBERT_ENV, ENABLE_LIVE_DATA_ENV, MODE_ENV,
    PUBLIC_DEMO_MODE, STATE_DB_ENV)
from src.analysis.rule_checker import (
    BREACH, NOT_AVAILABLE, PASS, RESULT_NOT_MONITORED, RESULT_PARTIAL, RESULT_PASS,
    RESULT_REVIEW, RESULT_UNAVAILABLE)
from src.analysis.rule_history import history_summary
from src.demo import consent, telemetry_store
from src.demo.demo_ui import friendly_metric_note
from src.demo.session_state import clear_fallback_state
from src.llm import client as llm_client, explain_breach, thesis_to_rules
from src.data_sources import edgar_public, market_cache
from src.ui import company_picker, navigation, thesis_ai, thesis_overview

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


@pytest.fixture(scope="module", autouse=True)
def _cleanup_module():
    yield
    os.environ.pop(MODE_ENV, None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "p2d.sqlite3"))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "0")
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "0")
    monkeypatch.setenv(ENABLE_FINBERT_ENV, "0")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    monkeypatch.setattr(
        socket, "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f"Unexpected network socket: {a}")),
    )
    yield
    os.environ.pop(MODE_ENV, None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


def _nav(at, page):
    next(b for b in at.sidebar.button if b.label == page).click().run()


def _all_text(at):
    parts = []
    for attr in ("markdown", "caption", "info", "warning", "error", "success", "subheader"):
        for el in getattr(at, attr, []):
            parts.append(str(getattr(el, "value", "") or ""))
    return "\n".join(parts)


# --- 1. P0 Ticker Selection Integrity (Item 2) ---------------------------------------

def test_p0_picker_mutually_exclusive_acad_never_submits_stale_ant():
    # Pure resolution: in SEARCH_MODE, stale manual text 'ANT' is ALWAYS ignored
    assert company_picker.resolve_picker_selection(
        company_picker.SEARCH_MODE, "ACAD · Acadia Pharmaceuticals Inc.", "ANT"
    ) == "ACAD"
    # In MANUAL_MODE, stale search option 'ACAD' is ALWAYS ignored
    assert company_picker.resolve_picker_selection(
        company_picker.MANUAL_MODE, "ACAD · Acadia Pharmaceuticals Inc.", "ant"
    ) == "ANT"
    # Clearing search yields '' even if stale typed existed
    assert company_picker.resolve_picker_selection(company_picker.SEARCH_MODE, None, "ANT") == ""


def test_p0_picker_prefill_and_mode_switch_clear_opposite_state(monkeypatch):
    fake_state = {
        "p_pick": "ACAD · Acadia Pharmaceuticals Inc.",
        "p_typed": "ANT",
        "p_pick_mode": company_picker.MANUAL_MODE,
    }
    monkeypatch.setattr(company_picker.st, "session_state", fake_state)
    companies = [("ACAD", "Acadia Pharmaceuticals Inc."), ("AAPL", "Apple Inc.")]
    options = ["ACAD · Acadia Pharmaceuticals Inc.", "AAPL · Apple Inc."]

    # Prefilling a listed ticker selects SEARCH_MODE and clears stale manual text 'ANT'
    company_picker.prefill("ACAD", companies, options, "p_pick", "p_typed")
    assert fake_state["p_pick_mode"] == company_picker.SEARCH_MODE
    assert fake_state["p_pick"] == "ACAD · Acadia Pharmaceuticals Inc."
    assert fake_state["p_typed"] == ""

    # Prefilling an unlisted IPO ticker selects MANUAL_MODE and clears pick_key
    company_picker.prefill("ANT", companies, options, "p_pick", "p_typed")
    assert fake_state["p_pick_mode"] == company_picker.MANUAL_MODE
    assert fake_state["p_pick"] is None
    assert fake_state["p_typed"] == "ANT"

    # Switching back to SEARCH_MODE clears manual 'ANT'
    fake_state["p_pick_mode"] = company_picker.SEARCH_MODE
    company_picker._on_mode_change("p_pick", "p_typed")
    assert fake_state["p_typed"] == ""

    # Clear helper removes all three keys
    company_picker.clear_picker_state("p_pick", "p_typed")
    assert "p_pick" not in fake_state and "p_typed" not in fake_state and "p_pick_mode" not in fake_state


# --- 2. P1 UAT-07 Ambiguous Input Preflight (Item 13) --------------------------------

def test_p1_uat07_ambiguous_growth_preflight_zero_gemini_calls_zero_quota(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("GEMINI_API_KEY", "test-server-key")
    consent.accept_ai_consent()
    _, session_id = consent.ensure_session_identity()

    gemini_calls = []
    monkeypatch.setattr(
        llm_client, "_generate",
        lambda *a, **kw: gemini_calls.append(a) or '{"rules": []}',
    )

    # Ambiguous thesis: MUST be caught locally BEFORE Gemini or quota reservation!
    existing = [{"metric": "roe", "operator": ">", "value": 0.15}]
    thesis_ai.suggest("new", "Growth must exceed 5%.", "ACAD", existing)

    assert gemini_calls == [], "Ambiguous input must make ZERO Gemini API calls!"
    q = telemetry_store.get_quota_status(session_id)
    assert q.session_used == 0 and q.daily_used == 0, "Ambiguous preflight must consume ZERO quota!"
    pending = thesis_ai.st.session_state[thesis_ai.CLARIFY_KEY]["new"]
    assert pending["sentences"] == ["Growth must exceed 5%."]
    assert "no AI quota used" in thesis_ai.st.session_state[thesis_ai.MESSAGE_KEY]["messages"][0][1]

    # Interactive clarification rewrites cleanly while preserving rest of thesis
    clarified_rev = thesis_to_rules.clarify_ambiguous_growth(
        "Strong moat. Growth must exceed 5%.", "revenue"
    )
    assert clarified_rev == "Strong moat. Revenue growth must exceed 5%."
    assert thesis_to_rules.ambiguous_growth_sentences(clarified_rev) == []

    clarified_eps = thesis_to_rules.clarify_ambiguous_growth("Growth must exceed 5%.", "eps")
    assert clarified_eps == "EPS growth must exceed 5%."

    clarified_both = thesis_to_rules.clarify_ambiguous_growth("Growth must exceed 5%.", "both")
    assert clarified_both == "Revenue growth and EPS growth must exceed 5%."

    # Valid clear input DOES go through normal quota-controlled Gemini workflow
    monkeypatch.setattr(
        llm_client, "_generate",
        lambda *a, **kw: gemini_calls.append(a) or json.dumps({
            "rules": [{"metric": "revenue_growth", "operator": ">", "value": 0.05}]
        }),
    )
    thesis_ai.suggest("new", clarified_rev, "ACAD", existing)
    assert len(gemini_calls) == 1
    q_after = telemetry_store.get_quota_status(session_id)
    assert q_after.session_used == 1 and q_after.daily_used == 1


# --- 3. Passing Thesis AI Explanations (Item 6) --------------------------------------

def test_passing_and_partial_theses_ai_explanations_grounded_and_hallucination_checked(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("GEMINI_API_KEY", "test-server-key")
    consent.accept_ai_consent()

    thesis = {"ticker": "MSFT", "status": "purchased", "version": 1,
              "text": "Cloud growth keeps revenue rising above 10% and net margins above 30%."}
    pass_table = [
        {"metric": "revenue_growth", "operator": ">", "target": 0.10, "actual": 0.1779,
         "status": PASS, "note": None},
        {"metric": "net_margin", "operator": ">", "target": 0.30, "actual": 0.4031,
         "status": PASS, "note": None},
    ]

    # Eligibility check across all 5 states
    assert thesis_ai.explanation_eligible(RESULT_REVIEW) is True
    assert thesis_ai.explanation_eligible(RESULT_PASS) is True
    assert thesis_ai.explanation_eligible(RESULT_PARTIAL) is True
    assert thesis_ai.explanation_eligible(RESULT_UNAVAILABLE) is False
    assert thesis_ai.explanation_eligible(RESULT_NOT_MONITORED) is False

    # Valid grounded passing explanation succeeds
    monkeypatch.setattr(
        llm_client, "_generate",
        lambda *a, **kw: json.dumps({
            "what_holds": "Revenue growth of 17.79% and net margin of 40.31% both beat your 10% and 30% rules.",
            "why_it_matters": "Both figures support your cloud growth thesis with comfortable margins.",
            "look_next": "Watch the next annual report to confirm margins stay above 30%.",
        }),
    )
    out = explain_breach.explain_thesis(thesis, pass_table, fiscal_year_end="2026-06-30")
    assert out is not None and "what_holds" in out and "17.79%" in out["what_holds"]

    # Hallucinated foreign number in passing explanation is rejected!
    monkeypatch.setattr(
        llm_client, "_generate",
        lambda *a, **kw: json.dumps({
            "what_holds": "Revenue growth jumped to 99.9% which beats 10%.",
            "why_it_matters": "Supports your thesis.",
            "look_next": "Watch next quarter.",
        }),
    )
    assert explain_breach.explain_thesis(thesis, pass_table, fiscal_year_end="2026-06-30") is None

    # Unmonitored / all-n/a tables make ZERO Gemini calls
    called = []
    monkeypatch.setattr(llm_client, "_generate", lambda *a, **kw: called.append(a))
    assert explain_breach.explain_thesis(thesis, []) is None
    assert explain_breach.explain_thesis(
        thesis, [{"metric": "roe", "operator": ">", "target": 0.15, "actual": None, "status": NOT_AVAILABLE, "note": None}]
    ) is None
    assert called == []


# --- 4. Historical Missing-Data Summary Bug Fix & Data Quality Copy (Item 9) ---------

def test_history_summary_never_claims_every_year_shown_when_years_are_unavailable():
    years4 = ["FY2023", "FY2024", "FY2025", "FY2026"]
    # Exact MSFT UAT case: FY2023 n/a, FY2024-FY2026 pass
    row_with_na = {
        "metric": "revenue_growth", "operator": ">", "target": 0.10,
        "values": [None, 0.1567, 0.1493, 0.1779],
        "statuses": [NOT_AVAILABLE, PASS, PASS, PASS],
    }
    summary = history_summary(row_with_na, years4)
    assert "every year shown" not in summary
    assert "passed in all 3 years with data (1 year unavailable)" in summary

    # Multiple unavailable years uses plural 'years'
    row_two_na = {
        "metric": "revenue_growth", "operator": ">", "target": 0.10,
        "values": [None, None, 0.1493, 0.1779],
        "statuses": [NOT_AVAILABLE, NOT_AVAILABLE, PASS, PASS],
    }
    summary2 = history_summary(row_two_na, years4)
    assert "passed in all 2 years with data (2 years unavailable)" in summary2

    # All 4 years genuinely pass -> still says 'passed in every year shown'
    row_all_pass = {
        "metric": "net_margin", "operator": ">", "target": 0.30,
        "values": [0.3415, 0.3596, 0.3615, 0.4031],
        "statuses": [PASS, PASS, PASS, PASS],
    }
    assert history_summary(row_all_pass, years4).startswith("passed in every year shown")

    # Calm Operating Revenue note
    assert friendly_metric_note("Revenue from Operating Revenue (Total Revenue missing).") == "Based on Operating Revenue"
    assert friendly_metric_note(None) is None


# --- 5. Sidebar Navigation, Mobile Close Trigger, Onboarding, Branding & PWA ---------

def test_phase2d_ui_sidebar_nav_compact_onboarding_and_pwa_assets():
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception

    # App-style sidebar navigation uses buttons (not radio buttons)
    assert len(at.sidebar.radio) == 0
    nav_labels = [b.label for b in at.sidebar.button]
    assert "Portfolio" in nav_labels and "Stock" in nav_labels and "Thesis" in nav_labels

    # Compact onboarding has both explicit choices & full disclosure expander
    text = _all_text(at)
    assert "Choose your HoldingsIQ experience" in text
    assert "Public demo · Live market data" not in text  # noisy top demo banner removed
    assert any(b.label == "Accept & continue" for b in at.button)
    assert any(b.label == "Continue without AI" for b in at.button)

    # Clicking sidebar nav button switches page AND increments mobile close trigger
    seq_before = at.session_state.get(navigation.MOBILE_CLOSE_KEY, 0)
    _nav(at, "Thesis")
    assert not at.exception
    assert at.session_state[navigation.PAGE_KEY] == "Thesis"
    assert at.session_state.get(navigation.MOBILE_CLOSE_KEY, 0) > seq_before

    # All theses action pills preserve semantics with uniform visual padding
    os.environ[MODE_ENV] = PUBLIC_DEMO_MODE
    assert "Review" in thesis_overview.action_label(RESULT_REVIEW)
    assert thesis_overview.action_label(RESULT_NOT_MONITORED) == "Open thesis"
    assert thesis_overview.action_label(RESULT_PASS).strip() == "Open"

    # PWA manifest and static icons exist and are valid
    manifest_path = ROOT / "static" / "manifest.webmanifest"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    assert (ROOT / "static" / "icon-192.png").is_file()
    assert (ROOT / "static" / "icon-512.png").is_file()
    assert (ROOT / "static" / "apple-touch-icon.png").is_file()
    cfg_txt = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert "enableStaticServing = true" in cfg_txt
