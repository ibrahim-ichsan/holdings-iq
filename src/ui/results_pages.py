"""Rule check results on the Thesis page (CONTRACT section 10).

Each thesis's latest saved rules are checked against get_fundamentals when the page opens.
In local mode, successful fetches are cached for 1 hour via st.cache_data; failed ones are
retried after 5 minutes or on "Refresh now".
In public_demo mode, reads go through the read-only global market_cache (bounded
concurrency, single-flight, 1h positive TTL, 5m negative TTL, rate-limited Refresh data),
keeping portfolios, theses, and consent 100% session-isolated.
"""
import time
from datetime import datetime, timezone

import streamlit as st

from config.demo_mode import is_public_demo
from src.analysis.alerts import breached_rules
from src.analysis.rule_checker import (
    RESULT_NOT_MONITORED, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW, RESULT_UNAVAILABLE,
    check_rules, describe_row, overall_result)
from src.data_sources import market_cache
from src.data_sources.fundamentals import get_fundamentals
from src.ui import events_panel, news_tab, stock_chart
from src.validation.tickers import company_name

CACHE_SECONDS = 3600
RETRY_FAILED_AFTER = 300
FAILED_KEY = "fundamentals_failed_at"   # {ticker: time.time() of the last failed fetch}
FETCHED_KEY = "fundamentals_fetched_at"  # {ticker: time.time() of the last successful fetch}
CHECKED_KEY = "rules_checked_at"
COLOURS = {RESULT_PASS: "green", RESULT_PARTIAL: "orange", RESULT_REVIEW: "red",
           RESULT_UNAVAILABLE: "gray", RESULT_NOT_MONITORED: "gray"}
STATUS_COLOURS = {"pass": "green", "breach": "red", "n/a": "gray"}


class _NoData(Exception):
    """Raised inside the cached function so that a failed fetch is not cached."""


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def _cached_fundamentals(ticker):
    result = get_fundamentals(ticker)
    if result is None:
        raise _NoData(ticker)
    return result


def _recent(store_key, ticker, seconds):
    return time.time() - st.session_state.get(store_key, {}).get(ticker, 0) < seconds


def _demo_source_tag():
    from src.demo.consent import live_edgar_active, live_yahoo_active
    if live_yahoo_active():
        return "live_edgar" if live_edgar_active() else "live"
    return "edgar" if live_edgar_active() else "offline"


def _demo_fundamentals_live():
    return _demo_source_tag() != "offline"


def _demo_cache_key(ticker):
    return f"{_demo_source_tag()}:{ticker}"


def ticker_needs_fetch(ticker):
    """True if getting this ticker's figures will hit a live network provider."""
    if is_public_demo():
        if not _demo_fundamentals_live():
            return False
        return not market_cache.is_cached("fundamentals", _demo_cache_key(ticker))
    return not (_recent(FETCHED_KEY, ticker, CACHE_SECONDS)
                or _recent(FAILED_KEY, ticker, RETRY_FAILED_AFTER))


def needs_fetch(record):
    """True if checking this thesis will hit a live network provider (nothing usable kept yet).
    Used so the progress bar and spinner only appear when there is something to wait for."""
    return bool(record["rules"]) and ticker_needs_fetch(record["ticker"])


def figures_for(ticker):
    """Fundamentals result for any ticker, with a spinner only when fetching."""
    if ticker_needs_fetch(ticker):
        with st.spinner(f"Loading figures for {ticker}..."):
            return fundamentals_for(ticker)
    return fundamentals_for(ticker)


def fundamentals_for(ticker):
    """Fundamentals result from the cache or a live fetch, or None. Never raises."""
    if is_public_demo():
        if not _demo_fundamentals_live():
            return None
        cache_key = _demo_cache_key(ticker)
        return market_cache.get_or_fetch(
            "fundamentals", cache_key, lambda _k, sym=ticker: get_fundamentals(sym)
        )
    if _recent(FAILED_KEY, ticker, RETRY_FAILED_AFTER):
        return None
    try:
        result = _cached_fundamentals(ticker)
    except _NoData:
        st.session_state.setdefault(FAILED_KEY, {})[ticker] = time.time()
        return None
    fetched = st.session_state.setdefault(FETCHED_KEY, {})
    if not _recent(FETCHED_KEY, ticker, CACHE_SECONDS):
        fetched[ticker] = time.time()
    return result


def prefetch_fundamentals(tickers):
    """Fetch only uncached fundamentals concurrently (bounded) in public_demo mode."""
    if not is_public_demo() or not _demo_fundamentals_live():
        return {}
    tag = _demo_source_tag()
    keys = [f"{tag}:{t}" for t in dict.fromkeys(tickers)]
    key_to_ticker = {f"{tag}:{t}": t for t in dict.fromkeys(tickers)}
    fetched = market_cache.prefetch_batch(
        "fundamentals",
        keys,
        lambda k: get_fundamentals(key_to_ticker[k]),
        max_workers=market_cache.DEFAULT_WORKERS,
    )
    return {key_to_ticker[k]: v for k, v in fetched.items()}


def refresh(tickers=None):
    """Forget cached figures and failed fetches, selectively per ticker in public_demo."""
    if is_public_demo():
        from src.data_sources.edgar_public import clear_edgar_public_cache
        from src.demo.consent import ensure_session_identity
        _, session_id = ensure_session_identity()
        evicted = market_cache.mark_refreshed(session_id, tickers=tickers)
        if evicted:
            clear_edgar_public_cache(tickers=evicted)
        st.session_state[FAILED_KEY] = {}
        st.session_state[FETCHED_KEY] = {}
        st.session_state.pop(CHECKED_KEY, None)
        events_panel.refresh()
        stock_chart.refresh()
        news_tab.refresh()
        return
    _cached_fundamentals.clear()
    st.session_state[FAILED_KEY] = {}
    st.session_state[FETCHED_KEY] = {}
    events_panel.refresh()
    stock_chart.refresh()
    news_tab.refresh()


def check_thesis(record):
    """(rule check table or None, fundamentals or None). Theses without rules are not fetched."""
    if not record["rules"]:
        return [], None
    data = fundamentals_for(record["ticker"])
    return check_rules(record["rules"], data), data


def check_all(latest, bar_slot, on_progress=None):
    """Check every thesis, top to bottom. {ticker: (table, data)}."""
    results = {}
    if not latest:
        return results
    if is_public_demo():
        monitored = [t for t, rec in latest.items() if rec["rules"]]
        uncached = [t for t in monitored if ticker_needs_fetch(t)]
        if uncached:
            if bar_slot is not None:
                bar_slot.progress(
                    0.15,
                    text=f"Updating financial figures ({len(uncached)} "
                         f"{'company' if len(uncached) == 1 else 'companies'})...",
                )
            prefetch_fundamentals(uncached)
        for ticker, record in latest.items():
            results[ticker] = check_thesis(record)
        if bar_slot is not None:
            bar_slot.empty()
        if uncached or CHECKED_KEY not in st.session_state:
            st.session_state[CHECKED_KEY] = datetime.now(timezone.utc).strftime("%H:%M UTC")
        return results

    fetching = any(needs_fetch(record) for record in latest.values())
    if on_progress:
        on_progress(results)
    for number, (ticker, record) in enumerate(latest.items(), start=1):
        if fetching:
            bar_slot.progress((number - 1) / len(latest),
                              text=f"Checking rules: {ticker} ({number} of {len(latest)})")
        if fetching:   # same Yahoo request as validation; kept for the session
            company_name(ticker)
        results[ticker] = check_thesis(record)
        if on_progress:
            on_progress(results)
    bar_slot.empty()
    if fetching or CHECKED_KEY not in st.session_state:
        st.session_state[CHECKED_KEY] = datetime.now(timezone.utc).strftime("%H:%M UTC")
    return results


def result_label(result):
    return overall_result(result[0])


def broken_rules(checks):
    """{ticker: ["Revenue growth > 20%", ...]} of breached rules from check_all results."""
    return {t: breached_rules(result[0]) for t, result in checks.items()}


def render_alerts(labels, broken=None):
    """Alerts from {ticker: result label}, one ticker per line, each naming the rules that
    no longer hold when broken ({ticker: [rule]}, from broken_rules) is given."""
    review = [t for t, label in labels.items() if label == RESULT_REVIEW]
    unavailable = [t for t, label in labels.items() if label == RESULT_UNAVAILABLE]
    if review:
        lines = []
        for ticker in review:
            rules = (broken or {}).get(ticker)
            lines.append(f"- **{ticker}**" + (f": {', '.join(rules)}" if rules else ""))
        st.error("**Review your thesis.** These rules no longer hold:\n" + "\n".join(lines))
    if unavailable:
        st.warning("**No figures right now**, so these rules were not checked. "
                   + ("Use 'Refresh data' below to try again."
                      if is_public_demo() else "Try 'Refresh now' later.")
                   + "\n" + "\n".join(f"- **{t}**" for t in unavailable))


def render_refresh_row(key="demo_refresh_data", tickers=None):
    if is_public_demo():
        from src.demo.consent import ensure_session_identity
        checked_at = st.session_state.get(CHECKED_KEY)
        if _demo_fundamentals_live():
            _, session_id = ensure_session_identity()
            allowed, wait = market_cache.can_refresh(session_id, tickers=tickers)
            scope = (f"Refresh {tickers[0]} data" if tickers and len(tickers) == 1
                     else "Refresh data")
            left, right = st.columns([2.4, 1.4], vertical_alignment="center")
            if checked_at:
                left.caption(f"Updated {checked_at} · see About & data sources in sidebar for cache details.")
            if right.button(
                scope,
                key=key,
                disabled=not allowed,
                width="stretch",
                help=(f"Refresh available again in {wait}s."
                      if not allowed else
                      "Re-fetch live financial figures, event dates, prices, and SEC filings."),
            ):
                refresh(tickers=tickers)
                st.rerun(scope="app")
        else:
            st.caption("Offline mode active — enable Live market data in the sidebar to refresh.")
        return
    checked = st.session_state.get(CHECKED_KEY)
    st.caption(f"Rules checked at {checked}. Figures and event dates are kept for 1 hour, "
               "SEC filings for 6 hours, EPS from annual reports for 24 hours."
               if checked else "Rules not checked yet.")
    if st.button("Refresh now", help="Fetch the latest Yahoo Finance figures, event dates and "
                                     "SEC filings again. EPS from annual reports is kept for "
                                     "24 hours."):
        refresh()
        st.rerun()


def checked(record):
    """(table, fundamentals) for the open thesis, with a spinner only when fetching."""
    if needs_fetch(record):
        with st.spinner(f"Checking {record['ticker']}..."):
            return check_thesis(record)
    return check_thesis(record)


def render_rule_check(record, result=None):
    """Rule check tab of the open thesis: one line per rule, with the reason for any n/a.
    result is (table, fundamentals) from checked(); returns the result label."""
    table, data = result if result is not None else checked(record)
    if is_public_demo():
        from src.demo.demo_ui import render_demo_rule_check
        return render_demo_rule_check(record, (table, data), COLOURS, STATUS_COLOURS)
    label = overall_result(table)
    st.markdown(f"**Result:** :{COLOURS[label]}-badge[{label}]")
    st.caption("Checks the latest saved version of this thesis.")
    if label == RESULT_NOT_MONITORED:
        st.write("This thesis has no rules, so nothing is checked.")
        return label
    if table is None:
        st.write(f"Could not get the latest figures for {record['ticker']}. "
                 "Try 'Refresh now' at the bottom of the page.")
        return label
    st.markdown("\n".join(f"- :{STATUS_COLOURS[row['status']]}[{describe_row(row)}]"
                          for row in table))
    st.caption(f"Annual figures for the year ending {data['fiscal_year_end']} · "
               f"source: {data['source']} · {data['data_mode']} data "
               f"retrieved {data['as_of'][:16].replace('T', ' ')} UTC")
    return label
