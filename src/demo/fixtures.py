"""Canonical demo fixtures and deterministic rule-summary helpers for HoldingsIQ public demo.

Uses the exact original coursework seed files (`data/demo/demo_portfolio.json` and
`data/demo/demo_theses.json` from commit ed3dac5) as the single canonical source,
returning fresh deep copies per Streamlit session so sessions never share state or write
to `data/user/` or `data/cache/`.

No fake financial figures or simulated live price charts are fabricated for real companies.
"""
import copy
import json
from pathlib import Path

from config.demo_mode import DemoConfigError
from src.analysis.rule_checker import BREACH, describe_row
from src.llm.explain_breach import gap_text
from src.validation.thesis_rules import format_actual, format_rule, format_value

ROOT = Path(__file__).resolve().parents[2]
DEMO_DATA_DIR = ROOT / "data" / "demo"
PORTFOLIO_FIXTURE = DEMO_DATA_DIR / "demo_portfolio.json"
THESES_FIXTURE = DEMO_DATA_DIR / "demo_theses.json"

# Two original fictional headlines strictly for illustrating Preetham's News & sentiment UI
# when live Finnhub/Marketaux feeds are disabled in the public edition.
ILLUSTRATIVE_NEWS_PREVIEW = [
    {
        "title": "Sample Grid Corp. expands European software rollout after quarterly backlog rise",
        "summary": "Illustrative fictional headline demonstrating how positive headline sentiment appears in HoldingsIQ.",
        "url": "",
        "source": "Illustrative Sample (Fictional)",
        "published": "2026-12-22T14:30:00+00:00",
        "related": [],
        "sentiment": {"label": "positive", "score": 0.68},
        "is_mock_sentiment": True,
    },
    {
        "title": "Higher component lead times weigh on Sample Grid Corp. quarterly operating margin",
        "summary": "Illustrative fictional headline demonstrating how negative headline sentiment appears in HoldingsIQ.",
        "url": "",
        "source": "Illustrative Sample (Fictional)",
        "published": "2026-12-18T09:15:00+00:00",
        "related": [],
        "sentiment": {"label": "negative", "score": -0.61},
        "is_mock_sentiment": True,
    },
]


def _load_json_fixture(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DemoConfigError(f"Could not load canonical demo fixture {path.name}: {exc}") from exc
    if not isinstance(data, list):
        raise DemoConfigError(f"Demo fixture {path.name} must contain a JSON list.")
    return data


def load_demo_portfolio_fixture():
    """Fresh deep copy of the canonical ed3dac5 demo portfolio (8 holdings)."""
    return copy.deepcopy(_load_json_fixture(PORTFOLIO_FIXTURE))


def load_demo_theses_fixture():
    """Fresh deep copy of the canonical ed3dac5 demo theses (10 version records, 9 tickers)."""
    return copy.deepcopy(_load_json_fixture(THESES_FIXTURE))


def validate_fixtures():
    """Ensure canonical demo seed files exist and parse cleanly (fail closed)."""
    portfolio = load_demo_portfolio_fixture()
    theses = load_demo_theses_fixture()
    if not portfolio or not theses:
        raise DemoConfigError("Canonical demo seed files cannot be empty.")
    return True


def demo_news_preview(_symbol=None):
    """Return a deep copy of the two original fictional illustrative headlines."""
    return copy.deepcopy(ILLUSTRATIVE_NEWS_PREVIEW)


def breach_gap_sentence(row):
    """Plain-language sentence explaining a breached rule's exact gap to its threshold."""
    if row.get("status") != BREACH or row.get("actual") is None or row.get("target") is None:
        return None
    actual_txt = format_actual(row["metric"], row["actual"])
    target_txt = format_value(row["metric"], row["target"])
    label = format_rule({"metric": row["metric"], "operator": row["operator"],
                         "value": row["target"]})
    diff = row["actual"] - row["target"]
    if abs(diff) < 1e-12:
        if row["operator"] == ">":
            return (f"{label}: actual is {actual_txt}, equal to the {target_txt} threshold "
                    "(strict '>' requires a value strictly above it).")
        if row["operator"] == "<":
            return (f"{label}: actual is {actual_txt}, equal to the {target_txt} threshold "
                    "(strict '<' requires a value strictly below it).")
    gap = gap_text(row)
    direction = "below" if diff < 0 else "above"
    return f"{actual_txt} is {gap} {direction} the {target_txt} threshold ({label})."


def python_breach_summary(record, table, data):
    """Deterministic rule-based breach summary built from the evaluated rule table."""
    breached = [row for row in table or [] if row.get("status") == BREACH]
    if not breached:
        return None
    details = [breach_gap_sentence(row) or describe_row(row) for row in breached]
    fiscal = (data or {}).get("fiscal_year_end") or "the latest reporting period"
    return {
        "what_changed": " ".join(details),
        "why_it_matters": (
            f"Your saved thesis for {record['ticker']} states: \"{record['text']}\" "
            f"For the period ending {fiscal}, {len(breached)} monitored "
            f"{'rule no longer holds' if len(breached) == 1 else 'rules no longer hold'}."
        ),
        "look_next": (
            "Review the past fiscal years and recent filings, or update your reasoning and "
            "rules together on the Thesis tab if your view has changed."
        ),
    }
