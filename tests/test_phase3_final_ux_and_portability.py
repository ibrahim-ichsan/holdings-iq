"""Phase 3 regression tests — Final UX Corrections, Mixed-Condition Ambiguity,
Quota Synchronization, JSON Portability & Provider Kill Switches.

Covers:
1. Sidebar nav spacing (no marker DOM container artifacts, deterministic key class).
2. Zero SyntaxWarning in app.py and static-only JS for mobile scroll & sidebar closer.
3. Authoritative quota synchronization between sidebar and inline immediately after
   a completed Gemini request (and zero quota consumption on local clarifications).
4. One-shot mobile auto-scroll after explicit Suggest rules only (no scroll on unrelated reruns).
5. Compact mobile portfolio 3-column grid CSS & Watchlist row marker.
6. Mixed-condition ambiguity detection ("Annual growth above 10%, net profit margin
   above 15%, debt-to-equity below 1.5", "annual growth of", compound conditions,
   preservation of all other conditions, zero false positives on canonical demo theses).
7. Validated versioned JSON export/import portability (round trip with full version
   history, bounded uploads, strict schema & privacy exclusion, graceful rejections).
8. Finnhub & Marketaux independent kill switches exclude BOTH cached content AND
   external API calls when disabled without affecting Yahoo/EDGAR/unrelated providers.
"""
import json
import py_compile
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from src.data_sources import market_cache
from src.demo.demo_ui import DEMO_RESPONSIVE_CSS
from src.llm.thesis_to_rules import ambiguous_growth_sentences, clarify_ambiguous_growth
from src.storage.portability import (
    MAX_IMPORT_BYTES, WORKSPACE_SCHEMA, WORKSPACE_SCHEMA_VERSION,
    build_workspace_payload, export_workspace_json, parse_workspace_json)
from src.storage.portfolio_store import load_portfolio, save_portfolio
from src.storage.thesis_store import load_theses, replace_all_theses
from src.ui import news_tab, thesis_ai

ROOT = Path(__file__).resolve().parents[1]


# --- 1 & 2: Navigation spacing, static JS & zero SyntaxWarning ---------------------

def test_phase3_app_compiles_without_syntax_warnings():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        py_compile.compile(str(ROOT / "app.py"), doraise=True)
    syntax_warnings = [w for w in caught if issubclass(w.category, SyntaxWarning)]
    assert syntax_warnings == []


def test_phase3_nav_uses_key_class_without_extra_marker_containers():
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "hiq-nav-active-marker" not in app_src
    assert "hiq-nav-active-marker" not in DEMO_RESPONSIVE_CSS
    assert 'st.sidebar.container(key="hiq_nav_group")' in app_src
    assert ".st-key-nav_{active_key} button" in app_src
    assert 'section[data-testid="stSidebar"] [data-stale="true"]' in DEMO_RESPONSIVE_CSS


def test_phase3_mobile_portfolio_compact_grid_css_present():
    assert ".hiq-holding-row-marker" in DEMO_RESPONSIVE_CSS
    assert ".hiq-watchlist-row-marker" in DEMO_RESPONSIVE_CSS
    assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in DEMO_RESPONSIVE_CSS


# --- 6: Mixed-condition ambiguity detection ----------------------------------------

@pytest.mark.parametrize("text,expected_snippet", [
    (
        "Annual growth above 10%, net profit margin above 15%, debt-to-equity below 1.5",
        "Annual growth above 10%",
    ),
    (
        "Annual growth of 5%",
        "Annual growth of 5%",
    ),
    (
        "Annual growth of 5%, ROE above 15%",
        "Annual growth of 5%",
    ),
    (
        "Growth must exceed 5%.",
        "Growth must exceed 5%.",
    ),
    (
        "Keep growth > 8% while net profit margin stays above 20%.",
        "Keep growth > 8%",
    ),
    (
        "Revenue growth above 10%, annual growth above 5%",
        "annual growth above 5%",
    ),
    (
        "Net profit margin above 15%, annual growth above 10%, debt-to-equity below 1.5",
        "annual growth above 10%",
    ),
])
def test_phase3_mixed_condition_ambiguity_detected(text, expected_snippet):
    found = ambiguous_growth_sentences(text)
    assert len(found) == 1
    assert expected_snippet in found[0]


@pytest.mark.parametrize("choice,expected", [
    (
        "revenue",
        "Annual revenue growth above 10%, net profit margin above 15%, debt-to-equity below 1.5",
    ),
    (
        "eps",
        "Annual EPS growth above 10%, net profit margin above 15%, debt-to-equity below 1.5",
    ),
    (
        "both",
        "Annual revenue growth and EPS growth above 10%, net profit margin above 15%, debt-to-equity below 1.5",
    ),
])
def test_phase3_mixed_condition_clarification_preserves_other_conditions(choice, expected):
    original = "Annual growth above 10%, net profit margin above 15%, debt-to-equity below 1.5"
    rewritten = clarify_ambiguous_growth(original, choice)
    assert rewritten == expected
    assert ambiguous_growth_sentences(rewritten) == []


def test_phase3_compound_qualified_plus_bare_clarifies_only_bare():
    original = "Revenue growth above 10%, annual growth above 5%"
    rewritten = clarify_ambiguous_growth(original, "eps")
    assert rewritten == "Revenue growth above 10%, annual EPS growth above 5%"
    assert ambiguous_growth_sentences(rewritten) == []


@pytest.mark.parametrize("clear_text", [
    "Revenue growth above 10%, net profit margin above 15%, debt-to-equity below 1.5",
    "EPS growth above 12% and ROE at least 15%",
    "Revenue growth and EPS growth must exceed 5%.",
    "Annual revenue growth of 10% and debt-to-equity below 1.5.",
    "Strong growth story, net margin above 15%",
    "Cloud growth should keep revenue rising by more than 10% a year with net margins above 30%.",
    "Bought for fast user and advertising growth. Revenue growth should stay above 30%.",
])
def test_phase3_clear_and_qualified_conditions_not_flagged(clear_text):
    assert ambiguous_growth_sentences(clear_text) == []


def test_phase3_all_canonical_demo_theses_clear_ambiguity_preflight():
    demo_theses = json.loads((ROOT / "data" / "demo" / "demo_theses.json").read_text(encoding="utf-8"))
    for record in demo_theses:
        assert ambiguous_growth_sentences(record["text"]) == [], (
            f"Unexpected ambiguity flag on canonical demo thesis {record['ticker']}"
        )


# --- 7: User-managed JSON portability ----------------------------------------------

def test_phase3_json_export_import_round_trip_preserves_versions_and_excludes_secrets():
    holdings = [
        {"ticker": "AAPL", "shares": 40, "avg_cost": 150.0, "extra_ignored": "secret"},
        {"ticker": "KO", "shares": 60, "avg_cost": 58.0},
    ]
    theses = [
        {
            "ticker": "AAPL", "version": 1, "status": "purchased",
            "text": "V1 thesis text.",
            "rules": [{"metric": "revenue_growth", "operator": ">", "value": 0.05}],
            "created": "2026-11-02T09:00:00+00:00",
        },
        {
            "ticker": "AAPL", "version": 2, "status": "purchased",
            "text": "V2 thesis text with P/E cap.",
            "rules": [
                {"metric": "revenue_growth", "operator": ">", "value": 0.05},
                {"metric": "trailing_pe", "operator": "<", "value": 40.0},
            ],
            "created": "2026-11-20T09:00:00+00:00",
        },
    ]
    exported = export_workspace_json(holdings, theses)
    raw = json.loads(exported)

    assert raw["schema"] == WORKSPACE_SCHEMA
    assert raw["schema_version"] == WORKSPACE_SCHEMA_VERSION
    assert set(raw.keys()) == {"schema", "schema_version", "exported_at", "portfolio", "theses"}
    # Privacy: zero credentials, consent, quota, or session keys
    lowered = exported.lower()
    for forbidden in ("api_key", "gemini", "consent", "quota", "session_id", "visitor_id", "extra_ignored"):
        assert forbidden not in lowered

    bundle, err = parse_workspace_json(exported.encode("utf-8"))
    assert err is None
    assert bundle["summary"] == {"holdings_count": 2, "theses_versions": 2, "theses_tickers": 1}
    assert bundle["portfolio"][0] == {"ticker": "AAPL", "shares": 40.0, "avg_cost": 150.0}
    assert [r["version"] for r in bundle["theses"]] == [1, 2]
    assert len(bundle["theses"][1]["rules"]) == 2


@pytest.mark.parametrize("bad_bytes,expected_fragment", [
    (b"", "empty"),
    (b"{" + b"a" * (MAX_IMPORT_BYTES + 10), "maximum backup size"),
    (b"\xff\xfe\xfd", "UTF-8"),
    (b"{not valid json", "not valid JSON"),
    (b"[]", "top-level object"),
    (json.dumps({"schema": "wrong.v1", "schema_version": 1, "portfolio": [], "theses": []}).encode(), "Unsupported backup format"),
    (json.dumps({"schema": WORKSPACE_SCHEMA, "schema_version": 99, "portfolio": [], "theses": []}).encode(), "Unsupported backup format"),
    (json.dumps({
        "schema": WORKSPACE_SCHEMA, "schema_version": 1,
        "portfolio": [{"ticker": "AAPL", "shares": -5, "avg_cost": 100}], "theses": [],
    }).encode(), "Invalid holding"),
    (json.dumps({
        "schema": WORKSPACE_SCHEMA, "schema_version": 1,
        "portfolio": [
            {"ticker": "AAPL", "shares": 10, "avg_cost": 100},
            {"ticker": "AAPL", "shares": 5, "avg_cost": 110},
        ],
        "theses": [],
    }).encode(), "Duplicate portfolio holding"),
    (json.dumps({
        "schema": WORKSPACE_SCHEMA, "schema_version": 1,
        "portfolio": [],
        "theses": [{
            "ticker": "AAPL", "version": 2, "status": "purchased",
            "text": "Missing v1", "rules": [], "created": "2026-11-02T09:00:00+00:00",
        }],
    }).encode(), "non-consecutive"),
])
def test_phase3_json_import_rejects_invalid_files_gracefully(bad_bytes, expected_fragment):
    bundle, err = parse_workspace_json(bad_bytes)
    assert bundle is None
    assert err is not None
    assert expected_fragment.lower() in err.lower()


# --- B: Provider kill switches exclude BOTH cached content AND API calls -----------

def test_phase3_provider_kill_switches_exclude_cached_content_and_api_calls(monkeypatch):
    monkeypatch.setenv("HOLDINGSIQ_MODE", "public_demo")
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_LIVE_DATA", "1")
    monkeypatch.setenv("FINNHUB_API_KEY", "test-fh-key")
    monkeypatch.setenv("MARKETAUX_API_KEY", "test-mx-key")
    market_cache.clear_market_cache()

    cached_company = {
        "scope": "company", "key": "AAPL", "source": "Finnhub", "data_mode": "live",
        "as_of": "2026-12-29T12:00:00+00:00",
        "articles": [{"title": "Cached AAPL news", "summary": "", "url": "https://example.com/1",
                      "source": "Reuters", "published": "2026-12-29T12:00:00+00:00",
                      "related": ["AAPL"], "sentiment": None}],
    }
    cached_industry = {
        "scope": "industry", "key": "Technology", "source": "Marketaux", "data_mode": "live",
        "as_of": "2026-12-29T12:00:00+00:00",
        "articles": [{"title": "Cached Tech news", "summary": "", "url": "https://example.com/2",
                      "source": "Bloomberg", "published": "2026-12-29T12:00:00+00:00",
                      "related": [], "sentiment": None}],
    }
    # Pre-seed caches as if both providers had been active earlier
    market_cache.get_or_fetch("company_news", "live:AAPL", lambda _k: cached_company)
    market_cache.get_or_fetch("industry_news", "live:Technology", lambda _k: cached_industry)

    # 1. Disable Finnhub only -> cached Finnhub content excluded, Marketaux still works
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_FINNHUB", "0")
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_MARKETAUX", "1")
    with patch("src.ui.news_tab.get_company_news") as mock_fh, \
         patch("src.ui.news_tab.sector_for", return_value={"sector": "Technology"}):
        assert news_tab._company_news("AAPL") is None
        assert news_tab.company_news_for("AAPL") is None
        mock_fh.assert_not_called()
        ind = news_tab._industry_news("Technology")
        assert ind is not None and ind["articles"][0]["title"] == "Cached Tech news"

    # 2. Disable Marketaux only -> cached Marketaux content excluded, Finnhub still works
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_FINNHUB", "1")
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_MARKETAUX", "0")
    with patch("src.ui.news_tab.get_industry_news") as mock_mx, \
         patch("src.ui.news_tab.sector_for", return_value={"sector": "Technology"}):
        assert news_tab._industry_news("Technology") is None
        assert news_tab.industry_news_for("AAPL") is None
        mock_mx.assert_not_called()
        comp = news_tab._company_news("AAPL")
        assert comp is not None and comp["articles"][0]["title"] == "Cached AAPL news"


# --- 3 & 4: Immediate quota synchronization & 0-quota mixed ambiguity in AppTest ---

def test_phase3_quota_syncs_immediately_in_sidebar_and_inline(monkeypatch, tmp_path):
    monkeypatch.setenv("HOLDINGSIQ_MODE", "public_demo")
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_LIVE_DATA", "0")
    monkeypatch.setenv("HOLDINGSIQ_ENABLE_EDGAR", "0")
    monkeypatch.setenv("HOLDINGSIQ_TELEMETRY_BACKEND", "sqlite")
    monkeypatch.setenv("HOLDINGSIQ_TELEMETRY_DB", str(tmp_path / "telemetry.db"))
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("HOLDINGSIQ_AI_DISABLED", "0")

    gemini_calls = []

    def _fake_gemini(key, prompt, system, json_output, temperature, output_tokens=None):
        gemini_calls.append(prompt)
        return json.dumps({
            "rules": [
                {"metric": "revenue_growth", "operator": ">", "value": 0.10},
                {"metric": "net_margin", "operator": ">", "value": 0.15},
                {"metric": "debt_to_equity", "operator": "<", "value": 1.5},
            ]
        })

    with patch("src.llm.client._generate", side_effect=_fake_gemini):
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
        # Accept AI consent
        accept_btn = [b for b in at.button if b.label == "Accept & continue"][0]
        accept_btn.click().run()

        # Navigate to Thesis
        thesis_nav = [b for b in at.sidebar.button if b.label == "Thesis"][0]
        thesis_nav.click().run()

        # Confirm initial quota is 0/5 used (5 left) in sidebar
        sidebar_md = "\n".join(m.value for m in at.sidebar.markdown)
        assert "Quota: 0/5 used (5 left)" in sidebar_md

        # Enter mixed-condition ambiguous sentence -> must block BEFORE Gemini with 0 quota
        ta = [t for t in at.text_area if t.key == "thesis_text_new"][0]
        ta.set_value(
            "Annual growth above 10%, net profit margin above 15%, debt-to-equity below 1.5"
        )
        suggest_btn = [b for b in at.button if "Suggest rules" in b.label][0]
        suggest_btn.click().run()

        assert len(gemini_calls) == 0
        assert any("no AI quota used" in w.value for w in at.warning)
        assert "Quota: 0/5 used (5 left)" in "\n".join(m.value for m in at.sidebar.markdown)

        # Clarify via 1-click "Revenue growth" -> preserves other conditions, 0 quota
        rev_btn = [b for b in at.button if b.label == "Revenue growth"][0]
        rev_btn.click().run()
        assert len(gemini_calls) == 0
        ta_after = [t for t in at.text_area if t.key == "thesis_text_new"][0]
        assert ta_after.value == (
            "Annual revenue growth above 10%, net profit margin above 15%, debt-to-equity below 1.5"
        )

        # Now click Suggest rules from text -> 1 Gemini call, BOTH sidebar & inline sync IMMEDIATELY!
        suggest_btn = [b for b in at.button if "Suggest rules" in b.label][0]
        suggest_btn.click().run()

        assert len(gemini_calls) == 1
        sidebar_after = "\n".join(m.value for m in at.sidebar.markdown)
        inline_captions = "\n".join(c.value for c in at.caption)
        assert "Quota: 1/5 used (4 left)" in sidebar_after
        assert "AI quota: 4/5 left" in inline_captions
        # One-shot scroll counter incremented and consumed
        assert at.session_state[thesis_ai.SCROLL_SEQ_KEY] == 2
        assert at.session_state[thesis_ai.SCROLL_DONE_KEY] == 2
