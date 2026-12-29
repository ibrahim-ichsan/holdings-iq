"""Corporate events data for the Thesis page (CONTRACT section 11): caching, and the
"Next event" column of All theses. The Events tab itself is drawn in events_tab.py.

Earnings, dividends and splits come from yfinance and are cached for 1 hour; SEC filings
for 6 hours. A failed fetch is not cached in local mode (retried after 5 minutes), and is
negative-cached for 5 minutes in public_demo mode via the read-only global market_cache.
"""
import time

import streamlit as st

from config.demo_mode import is_public_demo
from src.analysis.event_calcs import next_event, today_utc
from src.data_sources import market_cache
from src.data_sources.company_filings import get_company_filings
from src.data_sources.events import get_corporate_actions

ACTIONS_SECONDS = 3600
FILINGS_SECONDS = 6 * 3600
RETRY_FAILED_AFTER = 300
FAILED_KEY = "events_failed_at"     # {"actions:AAPL": time.time() of the last failed fetch}
FETCHED_KEY = "events_fetched_at"
LAST_NEXT_KEY = "last_next_events"  # shown greyed out while events are loaded again
NO_DATE = "No date announced"
NOT_AVAILABLE = "Not available"


class _NoData(Exception):
    """Raised inside a cached function so that a failed fetch is not cached."""


@st.cache_data(ttl=ACTIONS_SECONDS, show_spinner=False)
def _cached_actions(ticker):
    result = get_corporate_actions(ticker)
    if result is None:
        raise _NoData(ticker)
    return result


@st.cache_data(ttl=FILINGS_SECONDS, show_spinner=False)
def _cached_filings(ticker):
    result = get_company_filings(ticker)
    if result is None:
        raise _NoData(ticker)
    return result


SOURCES = {"actions": (_cached_actions, ACTIONS_SECONDS),
           "filings": (_cached_filings, FILINGS_SECONDS)}


def _recent(store_key, key, seconds):
    return time.time() - st.session_state.get(store_key, {}).get(key, 0) < seconds


def _demo_kind_tag(kind):
    from src.demo.consent import live_edgar_active, live_yahoo_active
    if kind == "actions":
        return "live" if live_yahoo_active() else "offline"
    return "edgar" if live_edgar_active() else "offline"


def _demo_cache_key(kind, ticker):
    return f"{_demo_kind_tag(kind)}:{ticker}"


def _demo_fetcher(kind):
    return get_corporate_actions if kind == "actions" else get_company_filings


def needs_fetch(kind, ticker):
    """True if this will hit a live network provider (nothing usable cached yet)."""
    if is_public_demo():
        if _demo_kind_tag(kind) == "offline":
            return False
        return not market_cache.is_cached(kind, _demo_cache_key(kind, ticker))
    key, seconds = f"{kind}:{ticker}", SOURCES[kind][1]
    return not (_recent(FETCHED_KEY, key, seconds) or _recent(FAILED_KEY, key, RETRY_FAILED_AFTER))


def _demo_filings_fetch(ticker, include_buyback=False):
    try:
        return get_company_filings(ticker, include_buyback=include_buyback)
    except TypeError:
        return get_company_filings(ticker)


def events_for(kind, ticker, include_buyback=False):
    """Corporate actions ("actions") or Company filings ("filings") result, or None.

    In public_demo mode, 8-K press-release buyback scanning is strictly opt-in
    (include_buyback=True, used only on Stock -> Events and filings) so sidebar alerts
    and All theses never trigger exhibit downloads.
    """
    if is_public_demo():
        fetcher = (
            (lambda sym: _demo_filings_fetch(sym, include_buyback=include_buyback))
            if kind == "filings" else get_corporate_actions
        )
        tag = _demo_kind_tag(kind)
        if tag == "offline":
            # Still invoke fetcher (instant None when unpatched, honours test monkeypatches)
            return fetcher(ticker)
        cache_key = f"{tag}:{ticker}"
        if kind == "filings" and include_buyback:
            hit, existing = market_cache.get_cached(kind, cache_key)
            if hit and isinstance(existing, dict) and existing.get("_buyback_checked") is False:
                enriched = fetcher(ticker)
                if enriched is not None:
                    market_cache.put_cached(kind, cache_key, enriched)
                    return enriched
        return market_cache.get_or_fetch(kind, cache_key, lambda _k, sym=ticker: fetcher(sym))
    key, (cached, seconds) = f"{kind}:{ticker}", SOURCES[kind]
    if _recent(FAILED_KEY, key, RETRY_FAILED_AFTER):
        return None
    try:
        result = cached(ticker)
    except _NoData:
        st.session_state.setdefault(FAILED_KEY, {})[key] = time.time()
        return None
    if not _recent(FETCHED_KEY, key, seconds):
        st.session_state.setdefault(FETCHED_KEY, {})[key] = time.time()
    return result


def refresh():
    """Forget cached events and failed fetches ("Refresh now" / "Refresh data")."""
    if not is_public_demo():
        _cached_actions.clear()
        _cached_filings.clear()
    st.session_state[FAILED_KEY] = {}
    st.session_state[FETCHED_KEY] = {}


def cached_only(kind, ticker):
    """Pure cache lookup (NEVER triggers network). Returns cached result or None."""
    if is_public_demo():
        tag = _demo_kind_tag(kind)
        if tag == "offline":
            return None
        hit, value = market_cache.get_cached(kind, f"{tag}:{ticker}")
        return value if hit else None
    return None if needs_fetch(kind, ticker) else events_for(kind, ticker)


def load_all(kind, tickers, bar_slot, on_progress=None):
    """{ticker: result or None}. Uses bounded concurrency in public_demo mode."""
    ordered = list(dict.fromkeys(tickers))
    if not ordered:
        return {}
    if is_public_demo():
        tag = _demo_kind_tag(kind)
        fetcher = _demo_fetcher(kind)
        if tag == "offline":
            results = {t: fetcher(t) for t in ordered}
            if on_progress:
                on_progress(results)
            return results
        uncached = [t for t in ordered if needs_fetch(kind, t)]
        what = "earnings & dividend dates" if kind == "actions" else "SEC filings"
        if uncached and bar_slot is not None:
            bar_slot.progress(
                0.55 if kind == "actions" else 0.85,
                text=f"Loading {what} ({len(uncached)} "
                     f"{'company' if len(uncached) == 1 else 'companies'})...",
            )
        keys = [f"{tag}:{t}" for t in ordered]
        key_to_ticker = {f"{tag}:{t}": t for t in ordered}
        batch_fn = (
            (lambda sym: _demo_filings_fetch(sym, include_buyback=False))
            if kind == "filings" else fetcher
        )
        fetched = market_cache.prefetch_batch(
            kind,
            keys,
            lambda k: batch_fn(key_to_ticker[k]),
            max_workers=market_cache.DEFAULT_WORKERS,
        )
        results = {t: fetched.get(f"{tag}:{t}") for t in ordered}
        if bar_slot is not None:
            bar_slot.empty()
        if on_progress:
            on_progress(results)
        return results

    results = {}
    fetching = any(needs_fetch(kind, t) for t in ordered)
    what = "events" if kind == "actions" else "SEC filings"
    for number, ticker in enumerate(ordered, start=1):
        if fetching:
            bar_slot.progress((number - 1) / len(ordered),
                              text=f"Loading {what}: {ticker} ({number} of {len(ordered)})")
        results[ticker] = events_for(kind, ticker)
        if on_progress:
            on_progress(results)
    bar_slot.empty()
    return results


def next_event_text(actions):
    """Text of the Next event column (CONTRACT section 8)."""
    today = today_utc()
    event = next_event(actions, today)
    return event["text"] if event else NO_DATE if actions else NOT_AVAILABLE


def load_next_events(tickers, bar_slot, on_progress=None):
    """{ticker: Next event text}, filled one ticker at a time or in batch."""
    def progress(results):
        if on_progress:
            on_progress({t: next_event_text(a) for t, a in results.items()})
    texts = {t: next_event_text(a) for t, a in load_all("actions", tickers, bar_slot,
                                                       progress).items()}
    st.session_state[LAST_NEXT_KEY] = dict(texts)
    return texts
