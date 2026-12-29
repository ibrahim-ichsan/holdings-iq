"""Permitted public-domain real-world fundamentals, IPO disclosures, and filings from SEC EDGAR.

SEC EDGAR (`data.sec.gov` / `www.sec.gov`) provides public U.S. government filings with
no API key and permits public display and redistribution under SEC Fair Access rules:
- Send a descriptive User-Agent header (`EDGAR_IDENTITY`, e.g. "HoldingsIQ name@domain.com")
- Stay well below the 10 requests/second ceiling (throttled to <= 4 req/s)
- Cache responses locally and never imply endorsement by the SEC

Provides:
- Searchable SEC-filing company catalog (`edgar_company_list`, backed by SEC's public
  `company_tickers.json` when reachable plus a built-in fallback list of major US filers)
- Deterministic annual XBRL CompanyFacts fundamentals from 10-K/10-K/A and audited IPO
  registration/prospectus filings (S-1, S-1/A, F-1, F-1/A, 424B4) when present, with
  explicit filing form source attribution and negative caching for empty/missing responses
- Fast SEC annual EPS lookup (`get_edgar_annual_eps`) for Yahoo + SEC EDGAR fundamentals
- Recent 12-month SEC filings (`8-K`, `DEF 14A`, `SC TO-I`, `NT 10-K`, `NT 10-Q` +
  amendments, plus relevant IPO filings `S-1`, `S-1/A`, `F-1`, `F-1/A`, and IPO `424B4`)
  with real `sec.gov` links and 8-K press-release buyback detection.

Uses only Python stdlib (no edgartools required).
"""
import html as html_lib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

from config.demo_mode import is_edgar_enabled, is_live_market_data_enabled, is_public_demo
from config.filing_items import (
    BUYBACK_ITEMS, FILING_FORMS, IPO_PROSPECTUS_FORMS, IPO_REGISTRATION_FORMS)
from config.metrics import METRIC_NAMES
from src.analysis.event_calcs import buyback_sentence, filing_labels, item_codes
from src.analysis.metric_calcs import (
    ANNUAL_DAYS, growth, is_one_year_apart, negative_equity_notes, number, ratio, total_debt)
from src.validation.tickers import normalise_ticker

logger = logging.getLogger(__name__)

SEC_COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}/index.json"
SEC_FILING_DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}/{doc}"
DEFAULT_PUBLIC_EDGAR_IDENTITY = "HoldingsIQ Public Demo contact@holdingsiq.app"
EDGAR_SOURCE_LABEL = "SEC EDGAR (10-K filings)"
EDGAR_FILINGS_SOURCE = "SEC EDGAR"
TRAILING_PE_NOTE = "Not available from SEC filings (requires market price)."
HISTORY_YEARS = 3
FILINGS_WINDOW_DAYS = 365
MAX_FILINGS = 10
BUYBACK_FILINGS = 2
CACHE_TTL_SECONDS = 6 * 3600
CATALOG_TTL_SECONDS = 24 * 3600
FAILED_RETRY_SECONDS = 300    # negative cache TTL to prevent repeated fetches on empty/failed data
MIN_REQUEST_INTERVAL = 0.25   # <= 4 req/s, comfortably inside SEC's 10 req/s Fair Access limit
REQUEST_TIMEOUT = 12
BUYBACK_TIMEOUT = 8

PRIMARY_ANNUAL_FORMS = {"10-K", "10-K/A"}
IPO_ANNUAL_FORMS = {"S-1", "S-1/A", "F-1", "F-1/A", "424B4"}
ANNUAL_FACT_FORMS = PRIMARY_ANNUAL_FORMS | IPO_ANNUAL_FORMS

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.I | re.S)

# Built-in CIK directory for immediate availability and offline/mocked testing (no financial figures)
EDGAR_PUBLIC_COMPANIES = {
    "AAPL": {"cik": "0000320193", "name": "Apple Inc.", "sector": "Technology"},
    "MSFT": {"cik": "0000789019", "name": "Microsoft Corp.", "sector": "Technology"},
    "AMZN": {"cik": "0001018724", "name": "Amazon.com, Inc.", "sector": "Consumer Cyclical"},
    "GOOGL": {"cik": "0001652044", "name": "Alphabet Inc.", "sector": "Communication Services"},
    "META": {"cik": "0001326801", "name": "Meta Platforms, Inc.", "sector": "Communication Services"},
    "NVDA": {"cik": "0001045810", "name": "NVIDIA Corp.", "sector": "Technology"},
    "TSLA": {"cik": "0001318605", "name": "Tesla, Inc.", "sector": "Consumer Cyclical"},
    "JPM": {"cik": "0000019617", "name": "JPMorgan Chase & Co.", "sector": "Financial Services"},
    "KO": {"cik": "0000021344", "name": "The Coca-Cola Company", "sector": "Consumer Defensive"},
    "XOM": {"cik": "0000034088", "name": "Exxon Mobil Corp.", "sector": "Energy"},
    "BRK-B": {"cik": "0001067983", "name": "Berkshire Hathaway Inc.", "sector": "Financial Services"},
    "JNJ": {"cik": "0000200406", "name": "Johnson & Johnson", "sector": "Healthcare"},
    "V": {"cik": "0001403161", "name": "Visa Inc.", "sector": "Financial Services"},
    "PG": {"cik": "0000080424", "name": "Procter & Gamble Co.", "sector": "Consumer Defensive"},
    "COST": {"cik": "0000909832", "name": "Costco Wholesale Corp.", "sector": "Consumer Defensive"},
    "DIS": {"cik": "0001744489", "name": "The Walt Disney Company", "sector": "Communication Services"},
    "NFLX": {"cik": "0001065280", "name": "Netflix, Inc.", "sector": "Communication Services"},
    "AMD": {"cik": "0000002488", "name": "Advanced Micro Devices, Inc.", "sector": "Technology"},
    "RIVN": {"cik": "0001874178", "name": "Rivian Automotive, Inc.", "sector": "Consumer Cyclical"},
    "RDDT": {"cik": "0001713445", "name": "Reddit, Inc.", "sector": "Communication Services"},
    "ACAD": {"cik": "0001070494", "name": "Acadia Pharmaceuticals Inc.", "sector": "Healthcare"},
    "ANT": {"cik": "0002130357", "name": "Anthropic, PBC", "sector": "Technology"},
}

_REVENUE_CONCEPTS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "RevenuesNetOfInterestExpense",
)
_NET_INCOME_CONCEPTS = (
    "NetIncomeLoss",
    "NetIncomeLossAvailableToCommonStockholdersBasic",
    "ProfitLoss",
)
_EQUITY_CONCEPTS = (
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
)
_CURRENT_DEBT_CONCEPTS = (
    "ShortTermBorrowings",
    "DebtCurrent",
    "LongTermDebtCurrent",
    "CommercialPaper",
)
_LONG_TERM_DEBT_CONCEPTS = (
    "LongTermDebtNoncurrent",
    "LongTermDebt",
    "LongTermDebtAndCapitalLeaseObligations",
)
_EPS_DILUTED_CONCEPTS = ("EarningsPerShareDiluted",)
_EPS_BASIC_CONCEPTS = ("EarningsPerShareBasic",)

_lock = threading.Lock()
_last_fetch_at = 0.0
_facts_cache = {}      # symbol -> (monotonic_time, Fundamentals result)
_facts_failed = {}     # symbol -> monotonic_time of last failed or empty lookup
_filings_cache = {}    # symbol -> (monotonic_time, Company filings result)
_filings_failed = {}   # symbol -> monotonic_time of last failed or empty lookup
_eps_cache = {}        # symbol -> (monotonic_time, annual eps dict or None)
_catalog_cache = None  # (monotonic_time, {symbol: {"cik", "name", "sector"}})


def edgar_identity():
    """Valid SEC Fair Access User-Agent string from server env, or public demo default."""
    value = (os.environ.get("EDGAR_IDENTITY") or "").strip()
    if value and "username@email.com" not in value.lower() and "@" in value:
        return value
    if is_public_demo() and is_live_market_data_enabled() and is_edgar_enabled():
        return DEFAULT_PUBLIC_EDGAR_IDENTITY
    return None


def edgar_public_ready():
    """True when SEC EDGAR public data is enabled and has a valid Fair Access identity."""
    return is_edgar_enabled() and edgar_identity() is not None


def _throttle():
    global _last_fetch_at
    with _lock:
        wait = MIN_REQUEST_INTERVAL - (time.monotonic() - _last_fetch_at)
        if wait > 0:
            time.sleep(wait)
        _last_fetch_at = time.monotonic()


def _http_get_text(url, identity, accept="application/json", timeout=REQUEST_TIMEOUT):
    """Network: fetch text from SEC EDGAR with Fair Access User-Agent and rate throttle."""
    _throttle()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": identity,
            "Accept-Encoding": "identity",
            "Accept": accept,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_get_json(url, identity, timeout=REQUEST_TIMEOUT):
    """Network: fetch JSON from SEC EDGAR with Fair Access User-Agent and rate throttle."""
    return json.loads(_http_get_text(url, identity, accept="application/json", timeout=timeout))


def _fetch_sec_tickers_json(identity):
    return _http_get_json(SEC_TICKERS_URL, identity)


def _edgar_catalog():
    """Return {ticker: {'cik', 'name', 'sector'}} combining SEC's public list and built-ins."""
    global _catalog_cache
    now = time.monotonic()
    if _catalog_cache and now - _catalog_cache[0] < CATALOG_TTL_SECONDS:
        return _catalog_cache[1]
    merged = {t: dict(info) for t, info in EDGAR_PUBLIC_COMPANIES.items()}
    identity = edgar_identity()
    if is_edgar_enabled() and identity:
        try:
            raw = _fetch_sec_tickers_json(identity)
            if isinstance(raw, dict):
                for entry in raw.values():
                    if not isinstance(entry, dict):
                        continue
                    sym = normalise_ticker(entry.get("ticker"))
                    cik = entry.get("cik_str")
                    title = " ".join(str(entry.get("title") or "").split())
                    if sym and cik is not None and sym not in merged:
                        merged[sym] = {
                            "cik": str(int(cik)).zfill(10),
                            "name": title or sym,
                            "sector": None,
                        }
        except Exception as exc:
            logger.info("SEC public ticker directory unavailable, using built-in list: %s", exc)
    _catalog_cache = (now, merged)
    return merged


def edgar_company_list():
    """Sorted ((ticker, name), ...) of SEC EDGAR-supported companies."""
    catalog = _edgar_catalog()
    return tuple(sorted((t, info["name"]) for t, info in catalog.items()))


def is_edgar_ticker(symbol):
    return symbol in _edgar_catalog()


def edgar_company_name(symbol):
    info = _edgar_catalog().get(symbol)
    return info["name"] if info else None


def edgar_sector(symbol):
    info = _edgar_catalog().get(symbol)
    if info is None or not info.get("sector"):
        return None
    return {
        "ticker": symbol,
        "sector": info["sector"],
        "source": EDGAR_SOURCE_LABEL,
        "data_mode": "live",
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _parse_iso_day(text):
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def _extract_annual_series(us_gaap, concepts, unit, is_duration):
    """Extract ({fiscal_year_end_date: value}, concept, forms_used) from annual SEC facts.

    Accepts audited full-year periods (330-400 days for duration metrics) from 10-K / 10-K/A
    and IPO registration/prospectus filings (S-1, S-1/A, F-1, F-1/A, 424B4). Never relabels
    quarterly figures as annual. Prefers 10-K/10-K/A over IPO forms for the same period.
    """
    for concept in concepts:
        node = us_gaap.get(concept)
        if not isinstance(node, dict):
            continue
        entries = (node.get("units") or {}).get(unit) or []
        by_end = {}
        for item in entries:
            form = str(item.get("form") or "").strip().upper()
            if form not in ANNUAL_FACT_FORMS:
                continue
            end_day = _parse_iso_day(item.get("end"))
            val = number(item.get("val"))
            if end_day is None or val is None:
                continue
            if is_duration:
                start_day = _parse_iso_day(item.get("start"))
                if start_day is None:
                    continue
                span = (end_day - start_day).days
                if not (ANNUAL_DAYS[0] <= span <= ANNUAL_DAYS[1]):
                    continue
            priority = 1 if form in PRIMARY_ANNUAL_FORMS else 0
            filed = str(item.get("filed") or "")
            candidate = (priority, filed, form, val)
            prev = by_end.get(end_day)
            if prev is None or (priority, filed) >= (prev[0], prev[1]):
                by_end[end_day] = candidate
        if by_end:
            values = {day: tup[3] for day, tup in by_end.items()}
            forms_used = {tup[2] for tup in by_end.values()}
            return values, concept, forms_used
    return {}, None, set()


def _match_year_value(series, target_day):
    """Find value in series whose end date is within 7 days of target_day."""
    if not series or target_day is None:
        return None
    if target_day in series:
        return series[target_day]
    for day, value in series.items():
        if abs((day - target_day).days) <= 7:
            return value
    return None


def _compute_year_metrics(year, prev_year, rev, ni, eq, curr_debt, lt_debt, eps, eps_kind):
    r_now = _match_year_value(rev, year)
    r_prev = _match_year_value(rev, prev_year)
    ni_now = _match_year_value(ni, year)
    eq_now = _match_year_value(eq, year)
    cd_now = _match_year_value(curr_debt, year)
    ltd_now = _match_year_value(lt_debt, year)
    debt_val, _ = total_debt(cd_now, ltd_now, None)
    eps_now = _match_year_value(eps, year)
    eps_prev = _match_year_value(eps, prev_year)

    metrics = {
        "revenue_growth": growth(r_now, r_prev),
        "eps_growth": growth(eps_now, eps_prev),
        "net_margin": ratio(ni_now, r_now),
        "roe": ratio(ni_now, eq_now),
        "debt_to_equity": ratio(debt_val, eq_now),
        "trailing_pe": None,
    }
    notes = {}
    if metrics["revenue_growth"] is None:
        notes["revenue_growth"] = "Consecutive annual revenue figures unavailable in SEC filings."
    if metrics["eps_growth"] is None:
        notes["eps_growth"] = "Consecutive annual EPS figures unavailable in SEC filings."
    elif eps_kind == "basic":
        notes["eps_growth"] = "Based on Basic EPS from SEC filings (Diluted EPS unavailable)."
    if metrics["net_margin"] is None:
        notes["net_margin"] = "Annual net income or revenue unavailable in SEC filings."
    if metrics["roe"] is None:
        notes["roe"] = "Annual net income or stockholders' equity unavailable in SEC filings."
    if metrics["debt_to_equity"] is None:
        notes["debt_to_equity"] = "Annual debt or stockholders' equity unavailable in SEC filings."
    notes["trailing_pe"] = TRAILING_PE_NOTE

    for name, text in negative_equity_notes(ni_now, eq_now).items():
        if metrics[name] is not None:
            notes[name] = f"{notes[name]} {text}" if name in notes else text

    return metrics, notes


def _source_label_for_forms(forms_used):
    if not forms_used or forms_used & PRIMARY_ANNUAL_FORMS:
        return EDGAR_SOURCE_LABEL
    ordered = ", ".join(sorted(forms_used))
    return f"SEC EDGAR ({ordered} filing)"


def fundamentals_from_companyfacts(ticker, facts_json, as_of=None):
    """Pure deterministic parser: SEC EDGAR companyfacts JSON -> HoldingsIQ Fundamentals result."""
    symbol = normalise_ticker(ticker)
    if symbol is None or not isinstance(facts_json, dict):
        return None
    us_gaap = (facts_json.get("facts") or {}).get("us-gaap")
    if not isinstance(us_gaap, dict) or not us_gaap:
        return None

    rev, _, f_rev = _extract_annual_series(us_gaap, _REVENUE_CONCEPTS, "USD", is_duration=True)
    ni, _, f_ni = _extract_annual_series(us_gaap, _NET_INCOME_CONCEPTS, "USD", is_duration=True)
    eq, _, f_eq = _extract_annual_series(us_gaap, _EQUITY_CONCEPTS, "USD", is_duration=False)
    curr_debt, _, f_cd = _extract_annual_series(
        us_gaap, _CURRENT_DEBT_CONCEPTS, "USD", is_duration=False
    )
    lt_debt, _, f_lt = _extract_annual_series(
        us_gaap, _LONG_TERM_DEBT_CONCEPTS, "USD", is_duration=False
    )
    eps, _, f_eps = _extract_annual_series(
        us_gaap, _EPS_DILUTED_CONCEPTS, "USD/shares", is_duration=True
    )
    eps_kind = "diluted"
    if not eps:
        eps, _, f_eps = _extract_annual_series(
            us_gaap, _EPS_BASIC_CONCEPTS, "USD/shares", is_duration=True
        )
        eps_kind = "basic"

    anchor_years = sorted(set(ni) | set(rev) | set(eq), reverse=True)
    if not anchor_years:
        return None

    years = []
    for day in anchor_years:
        if not years or abs((years[-1] - day).days) > 7:
            years.append(day)

    latest = years[0]
    previous = years[1] if len(years) > 1 and is_one_year_apart(latest, years[1]) else None
    metrics, notes = _compute_year_metrics(
        latest, previous, rev, ni, eq, curr_debt, lt_debt, eps, eps_kind
    )

    history = []
    for idx, year in enumerate(years[1:HISTORY_YEARS + 1], start=1):
        prev = years[idx + 1] if idx + 1 < len(years) else None
        if prev is not None and not is_one_year_apart(year, prev):
            prev = None
        h_metrics, h_notes = _compute_year_metrics(
            year, prev, rev, ni, eq, curr_debt, lt_debt, eps, eps_kind
        )
        neg_only = {k: v for k, v in h_notes.items() if "negative" in v.lower()}
        history.append({
            "fiscal_year_end": year.isoformat(),
            "metrics": {name: h_metrics[name] for name in METRIC_NAMES},
            "notes": neg_only,
        })

    forms_used = f_rev | f_ni | f_eq | f_cd | f_lt | f_eps
    return {
        "ticker": symbol,
        "metrics": {name: metrics[name] for name in METRIC_NAMES},
        "notes": {name: notes[name] for name in METRIC_NAMES if name in notes},
        "fiscal_year_end": latest.isoformat(),
        "history": history,
        "source": _source_label_for_forms(forms_used),
        "data_mode": "live",
        "as_of": as_of or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _annual_eps_from_companyfacts(facts_json):
    """Extract {"kind", "eps", "eps_previous", "fiscal_year_end": date} from companyfacts JSON."""
    if not isinstance(facts_json, dict):
        return None
    us_gaap = (facts_json.get("facts") or {}).get("us-gaap")
    if not isinstance(us_gaap, dict) or not us_gaap:
        return None
    eps, _, _ = _extract_annual_series(
        us_gaap, _EPS_DILUTED_CONCEPTS, "USD/shares", is_duration=True
    )
    kind = "diluted"
    if len(eps) < 2:
        basic, _, _ = _extract_annual_series(
            us_gaap, _EPS_BASIC_CONCEPTS, "USD/shares", is_duration=True
        )
        if len(basic) >= 2:
            eps, kind = basic, "basic"
    years = sorted(eps, reverse=True)
    if len(years) < 2 or not is_one_year_apart(years[0], years[1]):
        return None
    return {
        "kind": kind,
        "eps": eps[years[0]],
        "eps_previous": eps[years[1]],
        "fiscal_year_end": years[0],
    }


def filings_from_submissions(ticker, submissions_json, today=None, as_of=None):
    """Pure deterministic parser: SEC EDGAR submissions JSON -> Company filings result.

    Includes standard corporate-event forms (8-K, DEF 14A, SC TO-I, NT 10-K, NT 10-Q)
    plus IPO registration statements (S-1, F-1) and final IPO prospectus (424B4) when the
    issuer is a recent IPO (has S-1/F-1 or no 10-K yet), avoiding routine structured-note
    prospectus supplements filed by large banks.
    """
    symbol = normalise_ticker(ticker)
    if symbol is None or not isinstance(submissions_json, dict):
        return None
    recent = (submissions_json.get("filings") or {}).get("recent")
    if not isinstance(recent, dict):
        return None

    cik_raw = str(submissions_json.get("cik") or "").lstrip("0") or "0"
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accessions = recent.get("accessionNumber") or []
    items_list = recent.get("items") or []

    ref_day = today or datetime.now(timezone.utc).date()
    since = (ref_day - timedelta(days=FILINGS_WINDOW_DAYS)).isoformat()
    allowed = set(FILING_FORMS) | set(IPO_REGISTRATION_FORMS)

    recent_base_forms = {str(f or "").strip().removesuffix("/A") for f in forms[:120]}
    is_recent_ipo = bool(recent_base_forms & set(IPO_REGISTRATION_FORMS)) or (
        "10-K" not in recent_base_forms and "424B4" in recent_base_forms
    )
    if is_recent_ipo:
        allowed |= set(IPO_PROSPECTUS_FORMS)

    rows = []
    for idx in range(min(len(forms), len(dates), len(accessions))):
        form = str(forms[idx] or "").strip()
        base = form.removesuffix("/A")
        filed = str(dates[idx] or "").strip()
        if base not in allowed or filed < since:
            continue
        acc = str(accessions[idx] or "").strip()
        acc_nodash = acc.replace("-", "")
        raw_items = items_list[idx] if idx < len(items_list) else ""
        items_str = (",".join(str(x).strip() for x in raw_items if str(x).strip())
                     if isinstance(raw_items, (list, tuple)) else raw_items)
        codes = item_codes(items_str)
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik_raw}/"
               f"{acc_nodash}/{acc}-index.htm") if acc_nodash else ""
        rows.append({
            "date": filed,
            "form": form,
            "items": codes,
            "labels": filing_labels(form, items_str),
            "url": url,
            "_accession": acc,
            "_cik_num": cik_raw,
        })

    rows.sort(key=lambda r: r["date"], reverse=True)
    cleaned = [
        {k: v for k, v in r.items() if not k.startswith("_")}
        for r in rows[:MAX_FILINGS]
    ]
    return {
        "ticker": symbol,
        "filings": cleaned,
        "buyback": None,
        "source": EDGAR_FILINGS_SOURCE,
        "data_mode": "live",
        "as_of": as_of or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _strip_html(raw_html):
    no_scripts = _SCRIPT_STYLE_RE.sub(" ", raw_html or "")
    text = _TAG_RE.sub(" ", no_scripts)
    return " ".join(html_lib.unescape(text).split())


def _fetch_filing_index_json(cik_num, acc_nodash, identity):
    return _http_get_json(
        SEC_FILING_INDEX_URL.format(cik_num=cik_num, acc_nodash=acc_nodash),
        identity,
        timeout=BUYBACK_TIMEOUT,
    )


def _fetch_filing_doc_text(cik_num, acc_nodash, filename, identity):
    return _http_get_text(
        SEC_FILING_DOC_URL.format(cik_num=cik_num, acc_nodash=acc_nodash, doc=filename),
        identity,
        accept="text/html, text/plain, */*",
        timeout=BUYBACK_TIMEOUT,
    )


def _find_buyback_from_filings(cik_num, filings_rows, identity):
    """Search up to BUYBACK_FILINGS recent 8-K exhibits (EX-99.x) for a buyback sentence."""
    searched = 0
    for row in filings_rows:
        if not str(row.get("form") or "").startswith("8-K"):
            continue
        if not (set(row.get("items") or []) & BUYBACK_ITEMS):
            continue
        url = row.get("url") or ""
        # Extract accession without dashes from index URL: .../data/{cik}/{acc_nodash}/{acc}-index.htm
        parts = url.rstrip("/").split("/")
        if len(parts) < 2:
            continue
        acc_nodash = parts[-2]
        searched += 1
        try:
            idx_json = _fetch_filing_index_json(cik_num, acc_nodash, identity)
            items = ((idx_json or {}).get("directory") or {}).get("item") or []
            ex_docs = [
                str(it.get("name") or "")
                for it in items
                if re.search(r"(ex[-_]?99|99[-_.]?1|press|release)", str(it.get("name") or ""), re.I)
                and str(it.get("name") or "").lower().endswith((".htm", ".html", ".txt"))
            ]
            for doc in ex_docs[:2]:
                raw = _fetch_filing_doc_text(cik_num, acc_nodash, doc, identity)
                sentence = buyback_sentence(_strip_html(raw))
                if sentence:
                    return {"date": row["date"], "text": sentence, "url": url}
        except Exception as exc:
            logger.info("Buyback exhibit lookup for %s failed: %s", acc_nodash, exc)
        if searched >= BUYBACK_FILINGS:
            break
    return None


def _fetch_companyfacts_json(cik, identity):
    return _http_get_json(SEC_COMPANYFACTS_URL.format(cik=str(cik).zfill(10)), identity)


def _fetch_submissions_json(cik, identity):
    return _http_get_json(SEC_SUBMISSIONS_URL.format(cik=str(cik).zfill(10)), identity)


def get_edgar_public_fundamentals(ticker):
    """Fetch and compute SEC EDGAR annual fundamentals for a permitted ticker, or None."""
    symbol = normalise_ticker(ticker)
    if symbol is None or not edgar_public_ready():
        return None
    info = _edgar_catalog().get(symbol)
    if info is None:
        return None

    now = time.monotonic()
    cached = _facts_cache.get(symbol)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    failed_at = _facts_failed.get(symbol, 0.0)
    if failed_at and now - failed_at < FAILED_RETRY_SECONDS:
        return None

    try:
        raw = _fetch_companyfacts_json(info["cik"], edgar_identity())
        result = fundamentals_from_companyfacts(symbol, raw)
        eps_pair = _annual_eps_from_companyfacts(raw)
        _eps_cache[symbol] = (time.monotonic(), eps_pair)
    except Exception as exc:
        _facts_failed[symbol] = time.monotonic()
        logger.warning("SEC EDGAR fundamentals for %s failed: %s: %s",
                       symbol, type(exc).__name__, exc)
        return None
    if result is not None:
        _facts_cache[symbol] = (time.monotonic(), result)
        _facts_failed.pop(symbol, None)
    else:
        _facts_failed[symbol] = time.monotonic()
    return result


def get_edgar_annual_eps(ticker):
    """Fast SEC EDGAR annual EPS pair from CompanyFacts JSON (cached 6h, negative cached 5m)."""
    symbol = normalise_ticker(ticker)
    if symbol is None or not edgar_public_ready():
        return None
    now = time.monotonic()
    cached_eps = _eps_cache.get(symbol)
    if cached_eps:
        ttl = CACHE_TTL_SECONDS if cached_eps[1] is not None else FAILED_RETRY_SECONDS
        if now - cached_eps[0] < ttl:
            return dict(cached_eps[1]) if cached_eps[1] is not None else None
    info = _edgar_catalog().get(symbol)
    if info is None:
        return None
    try:
        raw = _fetch_companyfacts_json(info["cik"], edgar_identity())
        pair = _annual_eps_from_companyfacts(raw)
    except Exception as exc:
        _eps_cache[symbol] = (time.monotonic(), None)
        logger.info("SEC EDGAR annual EPS for %s failed: %s", symbol, exc)
        return None
    _eps_cache[symbol] = (time.monotonic(), pair)
    return dict(pair) if pair is not None else None


def get_edgar_public_filings(ticker, include_buyback=False):
    """Fetch recent 12-month SEC filings via SEC submissions API.

    Defaults to include_buyback=False so batch All-theses / sidebar alert loads skip
    secondary 8-K press-release HTML downloads. Pass include_buyback=True only on the
    Stock -> Events and filings tab to enrich and cache the buyback sentence once per
    6-hour cache window.
    """
    symbol = normalise_ticker(ticker)
    if symbol is None or not edgar_public_ready():
        return None
    info = _edgar_catalog().get(symbol)
    if info is None:
        return None

    now = time.monotonic()
    cached = _filings_cache.get(symbol)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        result = cached[1]
        if include_buyback and not result.get("_buyback_checked") and result.get("filings"):
            identity = edgar_identity()
            cik_num = str(info["cik"]).lstrip("0") or "0"
            result["buyback"] = _find_buyback_from_filings(cik_num, result["filings"], identity)
            result["_buyback_checked"] = True
        return result
    failed_at = _filings_failed.get(symbol, 0.0)
    if failed_at and now - failed_at < FAILED_RETRY_SECONDS:
        return None

    identity = edgar_identity()
    try:
        raw = _fetch_submissions_json(info["cik"], identity)
        result = filings_from_submissions(symbol, raw)
        if result is not None:
            if include_buyback and result["filings"]:
                cik_num = str(raw.get("cik") or info["cik"]).lstrip("0") or "0"
                result["buyback"] = _find_buyback_from_filings(cik_num, result["filings"], identity)
                result["_buyback_checked"] = True
            else:
                result["_buyback_checked"] = not bool(result["filings"])
    except Exception as exc:
        _filings_failed[symbol] = time.monotonic()
        logger.warning("SEC EDGAR filings for %s failed: %s: %s",
                       symbol, type(exc).__name__, exc)
        return None
    if result is not None:
        _filings_cache[symbol] = (time.monotonic(), result)
        _filings_failed.pop(symbol, None)
    else:
        _filings_failed[symbol] = time.monotonic()
    return result


def clear_edgar_public_cache(tickers=None):
    """Clear all or selected tickers from in-memory SEC EDGAR caches."""
    global _catalog_cache
    if tickers is not None:
        targets = {normalise_ticker(t) for t in tickers}
        targets.discard(None)
        for sym in targets:
            _facts_cache.pop(sym, None)
            _facts_failed.pop(sym, None)
            _filings_cache.pop(sym, None)
            _filings_failed.pop(sym, None)
            _eps_cache.pop(sym, None)
        return
    _facts_cache.clear()
    _facts_failed.clear()
    _filings_cache.clear()
    _filings_failed.clear()
    _eps_cache.clear()
    _catalog_cache = None
