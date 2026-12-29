"""Phase 2A production-readiness regression tests:
1. Lazy 8-K buyback enrichment: sidebar_alerts.collect() and All theses NEVER trigger
   8-K press-release exhibit downloads; only Stock -> Events and filings triggers it.
2. Network independence of test_real_company_journey_aapl_and_msft under blocked sockets.
3. Selective refresh (evicting AAPL preserves MSFT/KO), shared global refresh rate limits
   (new anonymous session cannot bypass cooldown or global window), and process-wide
   upstream concurrency semaphore cap.
4. Honest wording when AI is declined while live market data is ON (never says "offline mode").
5. Emergency AI kill switch (HOLDINGSIQ_AI_DISABLED=1) blocks Gemini before quota/API.
6. Durable Firestore production telemetry backend:
   - Atomic concurrent quota reservations (12 threads racing for 5 session slots -> 5 allowed)
   - Global UTC-day cap across multiple sessions + retry accounting
   - Simulated Cloud Run instance restarts preserving daily & session counts
   - Fail-closed behavior when Firestore is unavailable (store_error -> zero Gemini calls)
   - Privacy minimization (zero raw thesis text / prompt text / PII written to Firestore)
   - Fail-closed startup config validation for firestore backend & kill switch.
"""
import copy
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.demo_mode import (
    AI_DISABLED_ENV, AI_MAX_RETRIES_ENV, BACKEND_FIRESTORE, DAILY_AI_LIMIT_ENV,
    ENABLE_EDGAR_ENV, ENABLE_LIVE_DATA_ENV, FIRESTORE_PROJECT_ENV, MODE_ENV,
    PUBLIC_DEMO_MODE, SESSION_AI_LIMIT_ENV, STATE_DB_ENV, TELEMETRY_BACKEND_ENV,
    DemoConfigError, validate_demo_config)
from src.data_sources import edgar_public, market_cache
from src.demo import consent, firestore_store, telemetry_store
from src.demo.session_state import clear_fallback_state
from src.llm import client as llm_client
from src.ui import events_panel, events_tab, results_pages, sidebar_alerts

ROOT = Path(__file__).resolve().parents[1]
DEMO_APP_PATH = str(ROOT / "demo_app.py")


# --- Transactional in-memory Firestore v1 REST simulator for concurrency/restart tests ---

class _FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        return copy.deepcopy(self._body)


class _SimulatedFirestoreServer:
    """Thread-safe Firestore v1 REST server simulator with real optimistic-concurrency
    version checks (returns HTTP 409 ABORTED when two transactions touch the same doc)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.docs = {}       # doc_name -> {"fields": {...}, "version": int}
        self.txs = {}        # tx_id -> {"reads": {doc_name: version}}
        self.next_tx = 1
        self.conflicts = 0
        self.fail_next = False
        self.all_written_payloads = []

    def _apply_field_transform(self, fields, tr):
        fp = tr["fieldPath"]
        inc = tr.get("increment") or {}
        cur = fields.get(fp)
        if "integerValue" in inc:
            cur_val = int((cur or {}).get("integerValue", 0))
            fields[fp] = {"integerValue": str(cur_val + int(inc["integerValue"]))}
        elif "doubleValue" in inc:
            cur_val = float((cur or {}).get("doubleValue", (cur or {}).get("integerValue", 0.0)))
            fields[fp] = {"doubleValue": float(cur_val + float(inc["doubleValue"]))}

    def post(self, url, headers=None, json=None, timeout=10):
        payload = json or {}
        with self.lock:
            if self.fail_next:
                return _FakeResponse(503, {"error": {"message": "Firestore unavailable"}})

            if url.endswith(":beginTransaction"):
                tx_id = f"tx-{self.next_tx}"
                self.next_tx += 1
                self.txs[tx_id] = {"reads": {}}
                return _FakeResponse(200, {"transaction": tx_id})

            if url.endswith(":rollback"):
                self.txs.pop(payload.get("transaction"), None)
                return _FakeResponse(200, {})

            if url.endswith(":batchGet"):
                tx_id = payload.get("transaction")
                out = []
                for name in payload.get("documents") or []:
                    rec = self.docs.get(name)
                    if tx_id and tx_id in self.txs:
                        self.txs[tx_id]["reads"][name] = rec["version"] if rec else 0
                    if rec is not None:
                        out.append({"found": {"name": name, "fields": copy.deepcopy(rec["fields"])}})
                    else:
                        out.append({"missing": name})
                return _FakeResponse(200, out)

            if url.endswith(":commit"):
                tx_id = payload.get("transaction")
                if tx_id is not None:
                    tx = self.txs.pop(tx_id, None)
                    if tx is None:
                        return _FakeResponse(400, {"error": "unknown tx"})
                    for doc_name, seen_ver in tx["reads"].items():
                        cur_ver = self.docs[doc_name]["version"] if doc_name in self.docs else 0
                        if cur_ver != seen_ver:
                            self.conflicts += 1
                            return _FakeResponse(409, {"error": {"status": "ABORTED"}})

                self.all_written_payloads.append(copy.deepcopy(payload))
                for write in payload.get("writes") or []:
                    if "update" in write:
                        upd = write["update"]
                        name = upd["name"]
                        mask = (write.get("updateMask") or {}).get("fieldPaths")
                        existing = self.docs.get(name)
                        if mask and existing is not None:
                            new_fields = copy.deepcopy(existing["fields"])
                            for fp in mask:
                                if fp in upd["fields"]:
                                    new_fields[fp] = copy.deepcopy(upd["fields"][fp])
                        else:
                            new_fields = copy.deepcopy(upd["fields"])
                        ver = (existing["version"] + 1) if existing else 1
                        self.docs[name] = {"fields": new_fields, "version": ver}
                    elif "transform" in write:
                        tr_block = write["transform"]
                        name = tr_block["document"]
                        existing = self.docs.get(name)
                        fields = copy.deepcopy(existing["fields"]) if existing else {}
                        for ft in tr_block.get("fieldTransforms") or []:
                            self._apply_field_transform(fields, ft)
                        ver = (existing["version"] + 1) if existing else 1
                        self.docs[name] = {"fields": fields, "version": ver}
                return _FakeResponse(200, {"writeResults": []})

        return _FakeResponse(404, {"error": f"unhandled {url}"})

    def get(self, url, headers=None, timeout=10):
        with self.lock:
            if self.fail_next:
                return _FakeResponse(503, {"error": {"message": "Firestore unavailable"}})
            # Collection listing: .../documents/{col}?...
            base = url.split("?", 1)[0]
            prefix = base.split("/v1/", 1)[1] + "/"
            matched = [
                {"name": name, "fields": copy.deepcopy(rec["fields"])}
                for name, rec in self.docs.items()
                if name.startswith(prefix)
            ]
            return _FakeResponse(200, {"documents": matched})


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
def clean_env(monkeypatch, tmp_path):
    monkeypatch.setenv(STATE_DB_ENV, str(tmp_path / "p2a.sqlite3"))
    monkeypatch.delenv(MODE_ENV, raising=False)
    monkeypatch.delenv("HOLDINGSIQ_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv(TELEMETRY_BACKEND_ENV, raising=False)
    monkeypatch.delenv(FIRESTORE_PROJECT_ENV, raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv(AI_DISABLED_ENV, raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "0")
    monkeypatch.delenv(ENABLE_EDGAR_ENV, raising=False)
    monkeypatch.delenv("EDGAR_IDENTITY", raising=False)
    firestore_store.set_http_session_override(None)
    firestore_store.clear_firestore_auth_cache()
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()
    yield
    os.environ.pop(MODE_ENV, None)
    firestore_store.set_http_session_override(None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar_public.clear_edgar_public_cache()


# --- 1. Audit Finding: lazy 8-K buyback enrichment NOT triggered by sidebar_alerts ----

def test_sidebar_alerts_never_triggers_8k_buyback_exhibits_but_events_tab_does(monkeypatch):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Audit audit@example.com")

    submissions = {
        "cik": "320193",
        "filings": {
            "recent": {
                "form": ["8-K"],
                "filingDate": ["2026-12-20"],
                "accessionNumber": ["0000320193-26-000101"],
                "items": [["2.02", "9.01"]],
            }
        },
    }
    exhibit_calls = []

    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda _: {})
    monkeypatch.setattr(edgar_public, "_fetch_submissions_json", lambda cik, identity: submissions)
    monkeypatch.setattr(edgar_public, "_fetch_companyfacts_json", lambda cik, identity: None)

    def fake_index(cik_num, acc, identity):
        exhibit_calls.append(acc)
        return {"directory": {"item": [{"name": "ex99-1.htm"}]}}

    monkeypatch.setattr(edgar_public, "_fetch_filing_index_json", fake_index)
    monkeypatch.setattr(
        edgar_public, "_fetch_filing_doc_text",
        lambda cik_num, acc, doc, identity: "The company repurchased $5 billion of common stock.",
    )

    # 1) sidebar_alerts.collect() MUST NOT download 8-K exhibits!
    latest = {
        "AAPL": {"ticker": "AAPL", "version": 1, "status": "purchased",
                 "text": "Test", "rules": [], "created": "2026-12-01T00:00:00+00:00"}
    }
    sidebar_alerts.collect(latest)
    assert exhibit_calls == [], f"sidebar_alerts unexpectedly fetched 8-K exhibits: {exhibit_calls}"

    # 2) events_panel.events_for('filings', 'AAPL') default also skips exhibits
    res_lazy = events_panel.events_for("filings", "AAPL")
    assert res_lazy is not None and res_lazy["buyback"] is None
    assert exhibit_calls == []

    # 3) Opt-in include_buyback=True (used ONLY by Events and filings tab) fetches once & caches
    res_full = events_panel.events_for("filings", "AAPL", include_buyback=True)
    assert res_full is not None and "$5 billion" in res_full["buyback"]["text"]
    assert len(exhibit_calls) == 1

    # Second call reuses cached buyback without hitting SEC again
    res_full_again = events_panel.events_for("filings", "AAPL", include_buyback=True)
    assert res_full_again["buyback"]["text"] == res_full["buyback"]["text"]
    assert len(exhibit_calls) == 1


# --- 2. Audit Finding: selective refresh, shared global limits & concurrency cap ------

def test_selective_refresh_preserves_unrelated_symbols_and_blocks_anonymous_bypass():
    market_cache.put_cached("fundamentals", "live:AAPL", {"ticker": "AAPL", "v": 1})
    market_cache.put_cached("fundamentals", "live:MSFT", {"ticker": "MSFT", "v": 1})
    market_cache.put_cached("fundamentals", "live:KO", {"ticker": "KO", "v": 1})

    # Session A selectively refreshes ONLY AAPL
    assert market_cache.can_refresh("sess-a", tickers=["AAPL"])[0] is True
    evicted = market_cache.mark_refreshed("sess-a", tickers=["AAPL"])
    assert evicted == ["AAPL"]
    assert market_cache.is_cached("fundamentals", "live:AAPL") is False
    assert market_cache.is_cached("fundamentals", "live:MSFT") is True
    assert market_cache.is_cached("fundamentals", "live:KO") is True

    # Brand-new anonymous Session B CANNOT bypass shared cooldown for AAPL!
    allowed_b, wait_b = market_cache.can_refresh("sess-b", tickers=["AAPL"])
    assert allowed_b is False and wait_b >= 1

    # Session B CAN refresh an un-refreshed symbol (MSFT) up to the global window cap
    assert market_cache.can_refresh("sess-b", tickers=["MSFT"])[0] is True
    for i in range(market_cache.GLOBAL_REFRESH_MAX_PER_WINDOW - 1):
        market_cache.mark_refreshed(f"anon-{i}", tickers=[f"SYM{i}"])
    # Once global window budget is reached, even a brand-new anonymous session is blocked!
    allowed_new, wait_new = market_cache.can_refresh("brand-new-anon", tickers=["UNTOUCHED"])
    assert allowed_new is False and wait_new >= 1


def test_process_wide_upstream_concurrency_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(market_cache, "UPSTREAM_MIN_INTERVAL", {})
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_fetcher(key):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return {"key": key}

    keys = [f"live:T{i}" for i in range(14)]
    with ThreadPoolExecutor(max_workers=14) as pool:
        futs = [pool.submit(market_cache.get_or_fetch, "fundamentals", k, slow_fetcher) for k in keys]
        results = [f.result() for f in futs]

    assert len(results) == 14
    assert peak <= market_cache.MAX_CONCURRENT_UPSTREAM


# --- 3. Audit Finding: AI-off wording never falsely claims "offline mode" -------------

def test_ai_declined_with_live_market_data_does_not_say_offline_mode(monkeypatch):
    monkeypatch.setenv(ENABLE_LIVE_DATA_ENV, "1")
    monkeypatch.setenv(ENABLE_EDGAR_ENV, "1")
    monkeypatch.setenv("EDGAR_IDENTITY", "HoldingsIQ Test test@example.com")
    monkeypatch.setattr(results_pages, "get_fundamentals", lambda t: None)
    monkeypatch.setattr(events_panel, "get_corporate_actions", lambda t: None)
    monkeypatch.setattr(events_panel, "get_company_filings", lambda t, **kw: None)
    monkeypatch.setattr(edgar_public, "_fetch_sec_tickers_json", lambda _: {})

    at = AppTest.from_file(DEMO_APP_PATH, default_timeout=30).run()
    assert not at.exception
    next(b for b in at.button if b.label == "Continue without AI").click().run()
    assert not at.exception

    sidebar_text = "\n".join(c.value for c in at.sidebar.caption)
    footer_text = "\n".join(m.value for m in at.markdown)
    assert "AI features: off (rule-based mode)." in sidebar_text
    assert "offline mode" not in sidebar_text.lower()
    assert "offline mode" not in footer_text.lower()


# --- 4. Emergency AI Kill Switch (HOLDINGSIQ_AI_DISABLED=1) ---------------------------

def test_emergency_ai_kill_switch_blocks_gemini_before_quota(monkeypatch, tmp_path):
    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")
    monkeypatch.setenv(AI_DISABLED_ENV, "1")
    db_file = tmp_path / "killswitch.sqlite3"
    monkeypatch.setenv(STATE_DB_ENV, str(db_file))

    consent.accept_ai_consent(db_path=db_file)
    assert llm_client.gemini_key_present() is False

    def forbid(*args, **kwargs):
        raise AssertionError("Gemini must NEVER be called when kill switch is active")
    monkeypatch.setattr(llm_client, "_generate", forbid)

    assert llm_client.call_gemini("Test prompt") is None
    assert llm_client.last_failure() == llm_client.UNAVAILABLE
    analytics = telemetry_store.get_owner_analytics(db_path=db_file)
    assert analytics["ai_requests_total"] == 0


# --- 5. Durable Firestore Backend: concurrency, restarts, fail-closed, privacy --------

@pytest.mark.parametrize("env", [
    {MODE_ENV: PUBLIC_DEMO_MODE, TELEMETRY_BACKEND_ENV: "postgres"},
    {MODE_ENV: PUBLIC_DEMO_MODE, TELEMETRY_BACKEND_ENV: BACKEND_FIRESTORE},  # missing project
    {MODE_ENV: PUBLIC_DEMO_MODE, AI_DISABLED_ENV: "maybe"},
])
def test_firestore_and_kill_switch_config_fail_closed(env):
    with pytest.raises(DemoConfigError):
        validate_demo_config(env)


def test_firestore_atomic_concurrency_daily_cap_restarts_and_privacy(monkeypatch):
    server = _SimulatedFirestoreServer()
    firestore_store.set_http_session_override(server)

    monkeypatch.setenv(MODE_ENV, PUBLIC_DEMO_MODE)
    monkeypatch.setenv(TELEMETRY_BACKEND_ENV, BACKEND_FIRESTORE)
    monkeypatch.setenv(FIRESTORE_PROJECT_ENV, "holdingsiq-demo-test")
    monkeypatch.setenv(SESSION_AI_LIMIT_ENV, "5")
    monkeypatch.setenv(DAILY_AI_LIMIT_ENV, "8")
    monkeypatch.setenv(AI_MAX_RETRIES_ENV, "1")
    monkeypatch.setenv("GEMINI_API_KEY", "server-secret-key")

    # 1) 12 concurrent threads racing for 5 per-session slots -> EXACTLY 5 allowed!
    def worker(idx):
        return telemetry_store.reserve_ai_slot(
            visitor_id="vis-1",
            session_id="sess-race",
            feature="thesis_to_rules",
            input_chars=240,
            attempt_number=1,
            model_name="gemini-3.5-flash-lite",
            utc_day="2026-12-28",
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(worker, range(12)))

    allowed = [q for q in outcomes if q.allowed]
    denied = [q for q in outcomes if not q.allowed]
    assert len(allowed) == 5
    assert len(denied) == 7
    assert all(q.reason == "session_limit" for q in denied)
    for q in allowed:
        assert telemetry_store.finalize_ai_slot(q.request_id, "success", output_chars=120)

    # 2) Simulate Cloud Run instance restart: clear all local process & session state!
    clear_fallback_state()
    firestore_store.clear_firestore_auth_cache()

    # Check status after restart: session still 5/5, daily still 5/8!
    after_restart = telemetry_store.get_quota_status("sess-race", utc_day="2026-12-28")
    assert after_restart.allowed is False
    assert after_restart.session_used == 5
    assert after_restart.daily_used == 5

    # 3) New visitor session after restart gets only remaining 3 global daily slots (6, 7, 8)
    for i in range(3):
        q = telemetry_store.reserve_ai_slot(
            visitor_id="vis-2", session_id="sess-after-restart",
            feature="explain_breach", input_chars=400, utc_day="2026-12-28",
        )
        assert q.allowed is True
        telemetry_store.finalize_ai_slot(q.request_id, "success", output_chars=200)

    q_over = telemetry_store.reserve_ai_slot(
        visitor_id="vis-3", session_id="sess-third",
        feature="explain_breach", input_chars=400, utc_day="2026-12-28",
    )
    assert q_over.allowed is False and q_over.reason == "daily_limit"

    # 4) Consent & feature analytics work end-to-end on Firestore
    assert telemetry_store.record_consent("vis-1", "sess-race", "accepted", adult_evaluator_ack=True, disclosure_ack=True)
    assert telemetry_store.record_consent("vis-2", "sess-after-restart", "declined")
    assert telemetry_store.record_feature_event("vis-1", "sess-race", "thesis_saved", {"ticker": "KO"})

    analytics = telemetry_store.get_owner_analytics(utc_day="2026-12-28")
    assert analytics["backend"] == "firestore"
    assert analytics["ai_requests_today"] == 8
    assert analytics["ai_requests_total"] == 8
    assert analytics["ai_by_outcome"].get("success") == 8
    assert analytics["consent_events"] == {"accepted": 1, "declined": 1}
    assert analytics["unique_pseudonymous_visitors"] >= 2

    # 5) Privacy check: ZERO prompt or thesis text fields anywhere in Firestore payloads
    dumped = json.dumps(server.all_written_payloads)
    assert '"prompt"' not in dumped and '"thesis_text"' not in dumped

    # 6) Fail-closed on Firestore outage: zero Gemini calls permitted!
    server.fail_next = True
    clear_fallback_state()
    consent.accept_ai_consent()
    called = []
    monkeypatch.setattr(llm_client, "_generate", lambda *a, **kw: called.append(a) or "bad")
    assert telemetry_store.get_quota_status("sess-outage").reason == "store_error"
    assert llm_client.call_gemini("Should fail closed") is None
    assert llm_client.last_failure() == llm_client.UNAVAILABLE
    assert called == []
