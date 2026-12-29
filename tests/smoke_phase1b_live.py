"""Owner-run live API smoke check (NOT executed during `pytest -q`).

Run manually ONLY AFTER billing / quota authorization with server-side credentials set:

    $env:HOLDINGSIQ_MODE="public_demo"
    $env:GEMINI_API_KEY="..."
    $env:HOLDINGSIQ_ENABLE_EDGAR="1"
    $env:EDGAR_IDENTITY="Your Name your.email@example.com"
    python tests/smoke_phase1b_live.py

Makes at most 2 Gemini API calls (1 thesis_to_rules + 1 explain_breach) and SEC EDGAR
CompanyFacts/Filings checks for AAPL & MSFT, then prints owner analytics (without secrets).
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.demo_mode import ENABLE_EDGAR_ENV, MODE_ENV, PUBLIC_DEMO_MODE, STATE_DB_ENV
from src.analysis.rule_checker import check_rules, overall_result
from src.data_sources.edgar_public import (
    edgar_public_ready, get_edgar_public_filings, get_edgar_public_fundamentals)
from src.demo import consent, telemetry_store
from src.llm.client import gemini_key_present
from src.llm.explain_breach import explain_breach
from src.llm.thesis_to_rules import thesis_to_rules


def main():
    os.environ[MODE_ENV] = PUBLIC_DEMO_MODE
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "live_smoke.sqlite3"
        os.environ[STATE_DB_ENV] = str(db_path)

        print("1) Checking server-side Gemini availability...")
        if not gemini_key_present():
            print("SKIP: GEMINI_API_KEY is not set in environment. No paid API call made.")
            return 1

        consent.accept_ai_consent(adult_ack=True, disclosure_ack=True, db_path=db_path)

        print("2) Live thesis_to_rules smoke test (novel multi-condition thesis)...")
        novel = (
            "Durable consumer compounder with strong balance sheet. "
            "Revenue growth must stay above 10% and return on equity above 15%, "
            "while debt to equity remains below 0.8x."
        )
        rules_res = thesis_to_rules(novel, "KO")
        print("   Result:", json.dumps(rules_res, indent=2))
        assert rules_res and len(rules_res["rules"]) >= 2

        print("3) Live explain_breach smoke test (JPM 10% ROE vs > 12%)...")
        sample_metrics = {"fiscal_year_end": "2025-12-31", "metrics": {"roe": 0.10}, "notes": {}}
        thesis = {
            "ticker": "JPM",
            "version": 1,
            "status": "purchased",
            "text": "Best-run large US bank. I expect return on equity to stay above 12%.",
            "rules": [{"metric": "roe", "operator": ">", "value": 0.12}],
        }
        table = check_rules(thesis["rules"], sample_metrics)
        assert overall_result(table) == "Needs review"
        explanation = explain_breach(thesis, table, sample_metrics["fiscal_year_end"])
        print("   Explanation:", json.dumps(explanation, indent=2))
        assert explanation is not None

        if os.environ.get(ENABLE_EDGAR_ENV) == "1" and edgar_public_ready():
            print("4) Live SEC EDGAR 10-K CompanyFacts & Filings smoke test (AAPL & MSFT)...")
            for sym in ("AAPL", "MSFT"):
                edgar = get_edgar_public_fundamentals(sym)
                filings = get_edgar_public_filings(sym)
                assert edgar is not None and edgar["metrics"]["roe"] is not None
                assert filings is not None
                print(f"   {sym}: fiscal_year_end={edgar['fiscal_year_end']} "
                      f"ROE={edgar['metrics']['roe'] * 100:.2f}% "
                      f"filings={len(filings['filings'])}")
        else:
            print("4) SEC EDGAR smoke skipped (set HOLDINGSIQ_ENABLE_EDGAR=1 and EDGAR_IDENTITY).")

        print("5) Owner analytics summary:")
        print(json.dumps(telemetry_store.get_owner_analytics(db_path=db_path), indent=2))
    print("LIVE SMOKE PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
