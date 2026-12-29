"""Phase 1B acceptance tests: onboarding/consent, restored live Gemini AI workflows,
server-side SQLite quotas & retry accounting, owner analytics, permitted SEC EDGAR
fundamentals, FinBERT preview distinction, and offline non-AI resilience.

All external providers (Gemini, SEC EDGAR, FinBERT) are mocked here so the suite runs
100% deterministically and offline with zero paid API calls.
"""
import json
import os
import socket
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    AI_MAX_RETRIES_ENV, CONSENT_VERSION, DAILY_AI_LIMIT_ENV, ENABLE_EDGAR_ENV,
    ENABLE_FINBERT_ENV, MAX_INPUT_CHARS_ENV, MAX_OUTPUT_TOKENS_ENV, MODE_ENV,
    PUBLIC_DEMO_MODE, SESSION_AI_LIMIT_ENV, STATE_DB_ENV, DemoConfigError,
    validate_demo_config)
from src.data_sources import edgar_public, fundamentals as fundamentals_mod, news as news_mod
from src.demo import consent, finbert_preview, telemetry_store
from src.demo.session_state import clear_fallback_state
from src.llm import client as llm_client
from src.llm import explain_breach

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
def isolated_phase1b_env(monkeypatch, tmp_path):
    from config.demo_mode import ENABLE_LIVE_DATA_ENV
    from src.data_sources import market_cache
    db_file = tmp_path / "phase1b_state.sqlite3"
    monkeypatch.setenv(STATE_DB_ENV, str(db_file))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    monkeypatch.delenv("MARKETAUX_API_KEY", raising=False)
    monkeypatch.delenv("EDGAR_IDENTITY", raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "0")
    monkeypatch.delenv(ENABLE_EDGAR_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_ENABLE_FINNHUB", raising=False)
    monkeypatch.delenv("HOLDINGSIQ_ENABLE_MARKETAUX", raising=False)
    monkeypatch.delenv(ENABLE_FINBERT_ENV, raising=False)
    monkeypatch.delenv(SESSION_AI_LIMIT_ENV, raising=False)
    monkeypatch.delenv(DAILY_AI_LIMIT_ENV, raising=False)
    monkeypatch.delenv(MAX_INPUT_CHARS_ENV, raising=False)
    monkeypatch.delenv(MAX_OUTPUT_TOKENS_ENV, raising=False)
    monkeypatch.delenv(AI_MAX_RETRIES_ENV, raising=False)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    yield db_file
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


def _mock_gemini_client(monkeypatch, replies):
    """Install a fake Gemini _generate that records calls and returns replies or raises."""
    calls = []
    queue = list(replies)

    def fake_generate(key, prompt, system, json_output, temperature, output_tokens=None):
        calls.append({
            "key": key,
            "prompt": prompt,
            "system": system,
            "json_output": json_output,
            "temperature": temperature,
            "output_tokens": output_tokens,
        })
        nxt = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr(llm_client, "_generate", fake_generate)
    monkeypatch.setattr(llm_client.time, "sleep", lambda _: None)
    return calls


def _mock_edgar_msft_breach(monkeypatch):
    """Configure mocked SEC EDGAR data where MSFT breaches its >10% revenue growth rule
    (6.00% actual vs >10% target) while passing >30% net margin."""
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Test test@example.com")
    msft_facts = {
        "entityName": "MICROSOFT CORP",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-07-01", "end": "2025-06-30", "val": 212000, "filed": "2025-07-30"},
                            {"form": "10-K", "start": "2023-07-01", "end": "2024-06-30", "val": 200000, "filed": "2024-07-30"},
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-07-01", "end": "2025-06-30", "val": 74200, "filed": "2025-07-30"},
                            {"form": "10-K", "start": "2023-07-01", "end": "2024-06-30", "val": 70000, "filed": "2024-07-30"},
                        ]
                    }
                },
                "StockholdersEquity": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-06-30", "val": 250000, "filed": "2025-07-30"},
                            {"form": "10-K", "end": "2024-06-30", "val": 220000, "filed": "2024-07-30"},
                        ]
                    }
                },
            }
        },
    }
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda identity: {})
    monkeypatch.setattr(
        edgar_public, "_fetch_companyfacts_json",
        lambda cik, identity: msft_facts if cik == "0000789019" else None,
    )
    monkeypatch.setattr(edgar_public, "_fetch_submissions_json", lambda cik, identity: None)


# --- 1. Fail-closed config validation for new Phase 1B settings -----------------------

@pytest.mark.parametrize("env", [
    {MODE_ENV: PUBLIC_DEMO_MODE, SESSION_AI_LIMIT_ENV: "0"},
    {MODE_ENV: PUBLIC_DEMO_MODE, DAILY_AI_LIMIT_ENV: "not_an_int"},
    {MODE_ENV: PUBLIC_DEMO_MODE, MAX_OUTPUT_TOKENS_ENV: "10"},
    {MODE_ENV: PUBLIC_DEMO_MODE, ENABLE_EDGAR_ENV: "maybe"},
    {MODE_ENV: PUBLIC_DEMO_MODE, ENABLE_FINBERT_ENV: "invalid"},
])
def test_invalid_phase1b_config_fails_closed(env):
    with pytest.raises(DemoConfigError):
        validate_demo_config(env)


# --- 2. Onboarding, consent paths, zero pre-consent calls, revocation -----------------

def test_no_ai_calls_before_consent_and_offline_decline_path(monkeypatch, isolated_phase1b_env):
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-test-key")
    _mock_edgar_msft_breach(monkeypatch)

    def forbid_network(*args, **kwargs):
        raise AssertionError("No external network or AI call permitted before consent")

    monkeypatch.setattr(socket, "create_connection", forbid_network)
    monkeypatch.setattr(llm_client, "_generate", forbid_network)

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    text = _all_text(at)
    assert "Choose your HoldingsIQ experience" in text
    assert "Accept & continue" in [b.label for b in at.button]
    assert "Continue without AI" in [b.label for b in at.button]
    assert CONSENT_VERSION in text
    assert "adult (18+)" in text.lower()

    # Click "Continue without AI" -> persists declined consent, zero AI calls
    next(b for b in at.button if b.label == "Continue without AI").click().run()
    assert not at.exception
    assert "Choose your HoldingsIQ experience" not in _all_text(at)

    # Open MSFT Rule check -> deterministic Rule-based summary shown, no live Explain with AI
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "MSFT"
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    assert not [b for b in at.button if b.label == "Explain with AI"]
    assert "Rule-based summary" in _all_text(at)

    # Server-side call_gemini directly also refuses without consent
    assert os.environ.get(MODE_ENV) == PUBLIC_DEMO_MODE
    assert llm_client.call_gemini("test prompt") is None
    assert llm_client.last_failure() == llm_client.CONSENT_REQUIRED

    analytics = telemetry_store.get_owner_analytics(db_path=isolated_phase1b_env)
    assert analytics["consent_events"].get("declined", 0) >= 1
    assert analytics["ai_requests_total"] == 0


def test_accept_consent_enables_live_ai_and_withdrawal_revokes_it(monkeypatch, isolated_phase1b_env):
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key-xyz")
    _mock_edgar_msft_breach(monkeypatch)
    calls = _mock_gemini_client(monkeypatch, [
        json.dumps({
            "what_changed": "MSFT revenue growth slowed to 6.00%, 4.00 percentage points below your 10% rule.",
            "why_it_matters": "Your thesis expects cloud growth to keep revenue rising above 10% a year.",
            "look_next": "Review the 2025-06-30 annual 10-K filing and segment growth breakdown.",
        })
    ])

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    next(b for b in at.button if b.label == "Accept & continue").click().run()
    assert not at.exception
    assert any("AI ready" in m.value for m in at.sidebar.markdown)

    # Open MSFT Rule check (6.00% revenue growth breach vs >10% rule)
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "MSFT"
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    assert not at.exception
    assert any(b.label == "Explain with AI" for b in at.button)

    # Press Explain with AI -> runs real explain_breach with server-side key & grounded output
    next(b for b in at.button if b.label == "Explain with AI").click().run()
    assert not at.exception
    assert len(calls) == 1
    assert calls[0]["output_tokens"] == 512
    assert "AI explanation" in _all_text(at)
    assert "4.00 percentage points below your 10% rule" in _all_text(at)
    assert "server-secret-key-xyz" not in _all_text(at)

    # Revoke consent via sidebar -> purges cached AI explanation & returns to offline mode
    next(b for b in at.sidebar.button if b.label == "Withdraw AI consent").click().run()
    assert not at.exception
    assert "AI explanation" not in _all_text(at)
    assert not [b for b in at.button if b.label == "Explain with AI"]

    analytics = telemetry_store.get_owner_analytics(db_path=isolated_phase1b_env)
    assert analytics["consent_events"].get("accepted", 0) == 1
    assert analytics["consent_events"].get("withdrawn", 0) == 1
    assert analytics["ai_requests_total"] == 1
    assert analytics["ai_by_outcome"].get("success", 0) == 1
    assert analytics["ai_est_cost_total_usd"] > 0


# --- 3. Novel multi-condition thesis -> rules, unsupported/ambiguous handling ---------

def test_novel_thesis_to_rules_and_unsupported_conditions_in_ai_mode(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    novel_text = (
        "Strong grid automation moat. Revenue growth must stay above 12%, "
        "net margin above 15%, and debt to equity below 0.8x. "
        "Free cash flow should stay above 100 and ROE above twenty percent."
    )
    gemini_json = json.dumps({
        "rules": [
            {"metric": "revenue_growth", "operator": ">", "value": 0.12},
            {"metric": "net_margin", "operator": ">", "value": 0.15},
            {"metric": "debt_to_equity", "operator": "<", "value": 0.8},
            {"metric": "free_cash_flow", "operator": ">", "value": 100},
            {"metric": "roe", "operator": ">", "value": 0.20},
            {"metric": "trailing_pe", "operator": "<", "value": 25},  # hallucinated number not in text
        ]
    })
    calls = _mock_gemini_client(monkeypatch, [gemini_json])

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    next(b for b in at.button if b.label == "Accept & continue").click().run()

    # Open New thesis on Thesis page for TSLA (unseeded company without a thesis yet)
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    picker = next(s for s in at.selectbox if s.label == "Company or ticker")
    picker.set_value("TSLA · Tesla, Inc.").run()
    at.text_area[0].set_value(novel_text)
    suggest_btn = next(b for b in at.button if b.label == "Suggest rules from text")
    assert suggest_btn.disabled is False
    suggest_btn.click().run()
    assert not at.exception
    assert len(calls) == 1

    text = _all_text(at)
    # Valid 3 rules added; unsupported FCF, word-number "twenty", and hallucinated 25x dropped cleanly
    assert "Added 3 rules from your text" in text
    assert "Revenue growth > 12%" in text
    assert "Net margin > 15%" in text
    assert "Debt to equity < 0.8x" in text
    assert "Free cash flow can't be checked yet" in text
    assert '"twenty" is written as a word' in text
    assert "25x isn't in your text" in text
    assert "Strong grid automation moat." in text

    # Save the thesis with the generated rules and verify it is stored in the session
    next(b for b in at.button if b.label == "Save thesis").click().run()
    assert not at.exception
    assert at.session_state["selected_ticker"] == "TSLA"
    assert at.session_state["stock_tab"] == "Rule check"
    assert "Saved TSLA thesis, version 1." in _all_text(at)


# --- 4. Stale AI invalidation after edits & hallucination safeguard -------------------

def test_stale_ai_explanation_invalidates_after_thesis_edit(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    _mock_edgar_msft_breach(monkeypatch)
    _mock_gemini_client(monkeypatch, [
        json.dumps({
            "what_changed": "MSFT revenue growth dropped to 6.00%, 4.00 percentage points below your 10% rule.",
            "why_it_matters": "Your thesis requires revenue growth above 10%.",
            "look_next": "Check the 2025-06-30 annual 10-K filing.",
        }),
    ])

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    next(b for b in at.button if b.label == "Accept & continue").click().run()
    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "MSFT"
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    next(b for b in at.button if b.label == "Explain with AI").click().run()
    assert "4.00 percentage points below your 10% rule" in _all_text(at)

    # Edit thesis via original Thesis tab editor -> stale AI text MUST vanish
    next(b for b in at.button if b.label == "Edit thesis & rules").click().run()
    assert at.session_state["stock_tab"] == "Thesis"
    at.text_area[0].set_value("Updated MSFT thesis: cloud growth should keep revenue above 10%.")
    next(b for b in at.button if b.label == "Save thesis").click().run()
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    assert not at.exception
    text_after_edit = _all_text(at)
    assert "4.00 percentage points below your 10% rule" not in text_after_edit
    assert "Thesis (v2)" in text_after_edit
    assert any(b.label == "Explain with AI" for b in at.button)


def test_hallucinated_ai_explanation_is_rejected_and_logged(monkeypatch, isolated_phase1b_env):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    consent.accept_ai_consent(db_path=isolated_phase1b_env)

    # Gemini invents an unsupported number (99%) not present in facts
    _mock_gemini_client(monkeypatch, [
        json.dumps({
            "what_changed": "ROE fell to 12.00%, while competitors average 99%.",
            "why_it_matters": "This affects your 15% rule.",
            "look_next": "Review next report.",
        })
    ])
    thesis = {"ticker": "JPM", "status": "purchased", "version": 1,
              "text": "ROE must stay above 15%."}
    table = [{"metric": "roe", "operator": ">", "target": 0.15, "actual": 0.12,
              "status": "breach", "note": None}]
    assert explain_breach.explain_breach(thesis, table, "2026-12-31") is None
    analytics = telemetry_store.get_owner_analytics(db_path=isolated_phase1b_env)
    assert analytics["ai_by_outcome"].get("validation_rejected", 0) == 1


# --- 5. Server-side quotas, persistence across restarts, retry accounting -------------

def test_session_and_global_daily_quotas_persist_across_restarts_and_count_retries(
    monkeypatch, isolated_phase1b_env
):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    monkeypatch.setenv(SESSION_AI_LIMIT_ENV, "3")
    monkeypatch.setenv(DAILY_AI_LIMIT_ENV, "4")
    monkeypatch.setenv(AI_MAX_RETRIES_ENV, "1")

    class _Busy503(Exception):
        code = 503

    # Session A: 1st call hits 503 once then succeeds on retry -> consumes 2 quota slots!
    consent.accept_ai_consent(db_path=isolated_phase1b_env)
    calls = _mock_gemini_client(monkeypatch, [_Busy503("503 UNAVAILABLE"), "ok-1", "ok-2", "ok-3"])
    assert llm_client.call_gemini("prompt 1") == "ok-1"
    assert len(calls) == 2

    # 2nd call in Session A consumes slot 3/3 (session limit reached after this call)
    assert llm_client.call_gemini("prompt 2") == "ok-2"
    # 3rd call in Session A is denied by per-session limit (3/3) without invoking Gemini
    assert llm_client.call_gemini("prompt 3") is None
    assert llm_client.last_failure() == llm_client.SESSION_QUOTA
    assert len(calls) == 3

    # Simulate a brand-new session / container restart reading the SAME SQLite file
    clear_fallback_state()
    consent.accept_ai_consent(db_path=isolated_phase1b_env)
    # Session B gets the 4th and final global daily slot (4/4)
    assert llm_client.call_gemini("prompt 4") == "ok-3"
    # Next call in Session B is denied by GLOBAL DAILY limit (4/4), even though Session B only used 1/3!
    assert llm_client.call_gemini("prompt 5") is None
    assert llm_client.last_failure() == llm_client.DAILY_QUOTA
    assert len(calls) == 4

    # Verify persistent SQLite stores zero thesis/prompt text (privacy minimization)
    conn = sqlite3.connect(str(isolated_phase1b_env))
    try:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(ai_requests)").fetchall()]
        assert "prompt" not in cols and "text" not in cols
    finally:
        conn.close()


def test_graceful_unavailable_state_when_server_api_key_missing(monkeypatch):
    _mock_edgar_msft_breach(monkeypatch)
    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    next(b for b in at.button if b.label == "Accept & continue").click().run()
    # Must NEVER claim "AI ready" or "Live AI active" when provider is unconfigured
    sidebar_md = "\n".join(m.value for m in at.sidebar.markdown)
    assert "AI unavailable" in sidebar_md
    assert "AI service is unavailable" in sidebar_md
    assert "AI ready" not in sidebar_md
    assert "Live AI active" not in sidebar_md

    next(b for b in at.sidebar.button if b.label == "Stock").click().run()
    at.session_state["selected_ticker"] = "MSFT"
    at.session_state["stock_tab"] = "Rule check"
    at.run()
    assert not at.exception
    text = _all_text(at)
    assert "AI assistance is currently unavailable" in text
    assert not [b for b in at.button if b.label == "Explain with AI"]

    # Thesis page keeps Suggest rules disabled with clear explanation while allowing manual edits
    next(b for b in at.sidebar.button if b.label == "Thesis").click().run()
    suggest_btn = next(b for b in at.button if b.label == "Suggest rules from text")
    assert suggest_btn.disabled is True


def test_consent_isolation_between_two_sessions(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    session_a = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    session_b = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()

    next(b for b in session_a.button if b.label == "Accept & continue").click().run()
    assert any("AI ready" in m.value for m in session_a.sidebar.markdown)

    # Session B must still require consent and must NOT inherit Session A's AI consent
    session_b.run()
    assert not any("AI ready" in m.value for m in session_b.sidebar.markdown)
    assert "Accept & continue" in [b.label for b in session_b.button]


# --- 6. Permitted real-world SEC EDGAR fundamentals (independent of AI consent) -------

def _sample_edgar_companyfacts():
    return {
        "entityName": "APPLE INC.",
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-09-29", "end": "2025-09-27", "val": 416000, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-28", "val": 391000, "filed": "2024-11-01"},
                            {"form": "10-K", "start": "2022-09-25", "end": "2023-09-30", "val": 383000, "filed": "2023-11-03"},
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "start": "2024-09-29", "end": "2025-09-27", "val": 108000, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-28", "val": 93736, "filed": "2024-11-01"},
                            {"form": "10-K", "start": "2022-09-25", "end": "2023-09-30", "val": 96995, "filed": "2023-11-03"},
                        ]
                    }
                },
                "StockholdersEquity": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-09-27", "val": 64000, "filed": "2025-11-01"},
                            {"form": "10-K", "end": "2024-09-28", "val": 56950, "filed": "2024-11-01"},
                            {"form": "10-K", "end": "2023-09-30", "val": 62146, "filed": "2023-11-03"},
                        ]
                    }
                },
                "LongTermDebtNoncurrent": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-09-27", "val": 84000, "filed": "2025-11-01"},
                            {"form": "10-K", "end": "2024-09-28", "val": 85750, "filed": "2024-11-01"},
                        ]
                    }
                },
                "CommercialPaper": {
                    "units": {
                        "USD": [
                            {"form": "10-K", "end": "2025-09-27", "val": 12000, "filed": "2025-11-01"},
                            {"form": "10-K", "end": "2024-09-28", "val": 10000, "filed": "2024-11-01"},
                        ]
                    }
                },
                "EarningsPerShareDiluted": {
                    "units": {
                        "USD/shares": [
                            {"form": "10-K", "start": "2024-09-29", "end": "2025-09-27", "val": 7.12, "filed": "2025-11-01"},
                            {"form": "10-K", "start": "2023-10-01", "end": "2024-09-28", "val": 6.08, "filed": "2024-11-01"},
                        ]
                    }
                },
            }
        },
    }


def test_edgar_public_fundamentals_deterministic_calculation_and_missing_pe():
    result = edgar_public.fundamentals_from_companyfacts("AAPL", _sample_edgar_companyfacts())
    assert result is not None
    assert result["ticker"] == "AAPL"
    assert result["fiscal_year_end"] == "2025-09-27"
    assert "SEC EDGAR" in result["source"]
    assert pytest.approx(result["metrics"]["revenue_growth"], rel=1e-4) == (416000 / 391000 - 1)
    assert pytest.approx(result["metrics"]["eps_growth"], rel=1e-4) == (7.12 / 6.08 - 1)
    assert pytest.approx(result["metrics"]["net_margin"], rel=1e-4) == (108000 / 416000)
    assert pytest.approx(result["metrics"]["roe"], rel=1e-4) == (108000 / 64000)
    assert pytest.approx(result["metrics"]["debt_to_equity"], rel=1e-4) == ((84000 + 12000) / 64000)
    assert result["metrics"]["trailing_pe"] is None
    assert "SEC filings" in result["notes"]["trailing_pe"]
    assert len(result["history"]) == 2


def test_data_source_independent_of_ai_consent_and_restricted_providers_stay_disabled(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("FINNHUB_API_KEY", "should-never-be-used-in-demo")
    monkeypatch.setenv("MARKETAUX_API_KEY", "should-never-be-used-in-demo")

    # Accepting AI consent does NOT enable Yahoo Finance, Finnhub, Marketaux, or unflagged EDGAR
    consent.accept_ai_consent()
    assert news_mod.finnhub_key_present() is False
    assert news_mod.marketaux_key_present() is False
    assert news_mod.get_company_news("AAPL") is None
    assert fundamentals_mod.get_fundamentals("AAPL") is None

    # Enabling EDGAR explicitly works even when AI consent is DECLINED!
    consent.decline_ai_consent()
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Demo demo@example.com")
    monkeypatch.setattr(edgar_public, "_fetch_companyfacts_json",
                        lambda cik, identity: _sample_edgar_companyfacts())
    consent.set_data_source(consent.DATA_EDGAR)
    edgar_result = fundamentals_mod.get_fundamentals("AAPL")
    assert edgar_result is not None and "SEC EDGAR" in edgar_result["source"]


# --- 7. FinBERT CPU preview distinction -----------------------------------------------

def test_finbert_preview_distinguishes_live_cpu_inference_from_mock(monkeypatch):
    assert "CC-BY-NC-SA-4.0" in finbert_preview.FINBERT_LICENSE
    assert finbert_preview.finbert_runtime_available() is False
    assert finbert_preview.score_headlines_cpu(["Test headline"]) == (None, None)

    monkeypatch.setattr(finbert_preview, "finbert_runtime_available", lambda: True)
    monkeypatch.setattr(
        finbert_preview, "_load_cpu_pipeline",
        lambda: (lambda titles: [[{"label": "positive", "score": 0.91},
                                  {"label": "negative", "score": 0.04},
                                  {"label": "neutral", "score": 0.05}] for _ in titles]),
    )
    scored, latency_ms = finbert_preview.score_headlines_cpu(
        ["Sample Grid Corp. expands substation backlog"]
    )
    assert latency_ms >= 0
    assert scored[0]["source_mode"] == "live_finbert_cpu"
    assert scored[0]["label"] == "positive"
    assert pytest.approx(scored[0]["score"], abs=1e-6) == 0.87
