"""Thread-safe, read-only global market-data cache for HoldingsIQ public demo mode.

Stores ONLY public market data (fundamentals, corporate actions, SEC filings, prices,
price histories, sectors) — never portfolios, theses, consent records, or user/session
state. Provides:
- Bounded size (LRU eviction at MAX_ENTRIES)
- Per-kind positive TTLs and negative caching (FAILED_TTL_SECONDS) so unavailable symbols
  or empty payloads are not re-fetched repeatedly
- Single-flight deduplication so concurrent sessions requesting the same ticker trigger
  at most one upstream call
- Process-wide upstream concurrency limit (MAX_CONCURRENT_UPSTREAM) and shared upstream
  pacing so concurrent visitors cannot burst Yahoo Finance or SEC EDGAR
- Selective per-ticker refresh with BOTH per-session cooldown AND shared global refresh
  rate limiting (so a fresh anonymous session cannot bypass refresh controls or evict
  unrelated cached symbols globally)
"""
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading
import time

MAX_ENTRIES = 512
DEFAULT_WORKERS = 4
MAX_CONCURRENT_UPSTREAM = 6
FAILED_TTL_SECONDS = 300
REFRESH_COOLDOWN_SECONDS = 30
GLOBAL_REFRESH_COOLDOWN_SECONDS = 15
GLOBAL_REFRESH_WINDOW_SECONDS = 300
GLOBAL_REFRESH_MAX_PER_WINDOW = 6

# Minimum spacing between upstream calls per kind to smooth bursts across concurrent sessions
UPSTREAM_MIN_INTERVAL = {
    "fundamentals": 0.05,
    "actions": 0.05,
    "price": 0.05,
    "history": 0.05,
    "sector": 0.05,
    "filings": 0.15,
    "company_news": 0.20,
    "industry_news": 0.25,
}

TTL_BY_KIND = {
    "fundamentals": 3600,
    "actions": 3600,
    "filings": 6 * 3600,
    "price": 3600,
    "history": 3600,
    "sector": 7 * 24 * 3600,
    "company_news": 3600,
    "industry_news": 6 * 3600,
    "finbert_sentiment": 24 * 3600,
}

# Note: industry_news and finbert_sentiment are intentionally excluded from Refresh data
# to preserve Marketaux daily limits and avoid redundant CPU FinBERT scoring.
REFRESHABLE_KINDS = ("fundamentals", "actions", "filings", "price", "history", "company_news")

_lock = threading.Lock()
_entries = OrderedDict()        # (kind, key) -> (stored_monotonic, ttl, value)
_inflight = {}                  # (kind, key) -> threading.Event
_last_refresh_by_session = {}   # session_id -> monotonic timestamp
_last_refresh_by_ticker = {}    # ticker -> monotonic timestamp (shared across ALL sessions)
_global_refresh_times = deque() # recent global refresh timestamps inside window
_provider_minute_windows = {}   # provider -> deque of monotonic timestamps within 60s
_upstream_sem = threading.BoundedSemaphore(MAX_CONCURRENT_UPSTREAM)
_pace_lock = threading.Lock()
_last_upstream_by_kind = {}     # kind -> monotonic timestamp


def _ttl_for(kind, value):
    if value is None:
        return FAILED_TTL_SECONDS
    return TTL_BY_KIND.get(kind, 3600)


def _prune_locked():
    while len(_entries) > MAX_ENTRIES:
        _entries.popitem(last=False)


def _ticker_from_cache_key(key):
    """Extract normalized ticker suffix from keys like 'live:AAPL' or 'edgar:BRK-B'."""
    text = str(key or "")
    return text.rsplit(":", 1)[-1].upper() if ":" in text else text.upper()


def _pace_upstream(kind):
    interval = UPSTREAM_MIN_INTERVAL.get(kind, 0.0)
    if interval <= 0:
        return
    with _pace_lock:
        now = time.monotonic()
        wait = interval - (now - _last_upstream_by_kind.get(kind, 0.0))
        if wait > 0:
            time.sleep(wait)
        _last_upstream_by_kind[kind] = time.monotonic()


def is_cached(kind, key):
    """True when a non-expired positive OR negative entry is already in memory."""
    now = time.monotonic()
    with _lock:
        entry = _entries.get((kind, key))
        if entry is None:
            return False
        stored_at, ttl, _ = entry
        if now - stored_at < ttl:
            return True
        _entries.pop((kind, key), None)
        return False


def get_cached(kind, key):
    """Pure cache lookup (NEVER triggers network). Returns (hit: bool, value)."""
    now = time.monotonic()
    with _lock:
        entry = _entries.get((kind, key))
        if entry is None:
            return False, None
        stored_at, ttl, value = entry
        if now - stored_at < ttl:
            _entries.move_to_end((kind, key))
            return True, value
        _entries.pop((kind, key), None)
        return False, None


def put_cached(kind, key, value, ttl=None):
    """Store a value (including negative None cache entries) with bounded LRU eviction."""
    use_ttl = _ttl_for(kind, value) if ttl is None else ttl
    with _lock:
        _entries[(kind, key)] = (time.monotonic(), use_ttl, value)
        _entries.move_to_end((kind, key))
        _prune_locked()


def get_or_fetch(kind, key, fetcher):
    """Return cached value or invoke fetcher(key) with single-flight deduplication and
    process-wide upstream concurrency / pacing controls."""
    cache_key = (kind, key)
    while True:
        now = time.monotonic()
        with _lock:
            entry = _entries.get(cache_key)
            if entry is not None:
                stored_at, ttl, value = entry
                if now - stored_at < ttl:
                    _entries.move_to_end(cache_key)
                    return value
                _entries.pop(cache_key, None)
            wait_event = _inflight.get(cache_key)
            if wait_event is None:
                wait_event = threading.Event()
                _inflight[cache_key] = wait_event
                owner = True
            else:
                owner = False

        if not owner:
            wait_event.wait(timeout=30)
            continue

        value = None
        try:
            with _upstream_sem:
                _pace_upstream(kind)
                value = fetcher(key)
        except Exception:
            value = None
        finally:
            with _lock:
                _entries[cache_key] = (time.monotonic(), _ttl_for(kind, value), value)
                _entries.move_to_end(cache_key)
                _prune_locked()
                event = _inflight.pop(cache_key, None)
                if event is not None:
                    event.set()
        return value


def prefetch_batch(kind, keys, fetcher, max_workers=DEFAULT_WORKERS):
    """Fetch only uncached keys concurrently (bounded globally) and return {key: value}."""
    ordered = list(dict.fromkeys(keys))
    results = {}
    missing = []
    for key in ordered:
        hit, value = get_cached(kind, key)
        if hit:
            results[key] = value
        else:
            missing.append(key)

    if not missing:
        return results

    workers = max(1, min(int(max_workers), MAX_CONCURRENT_UPSTREAM, len(missing)))
    if workers == 1:
        for key in missing:
            results[key] = get_or_fetch(kind, key, fetcher)
        return results

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {key: pool.submit(get_or_fetch, kind, key, fetcher) for key in missing}
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except Exception:
                results[key] = None
    return results


def _prune_global_refresh_window(now):
    cutoff = now - GLOBAL_REFRESH_WINDOW_SECONDS
    while _global_refresh_times and _global_refresh_times[0] < cutoff:
        _global_refresh_times.popleft()


def can_refresh(session_id, tickers=None, cooldown=REFRESH_COOLDOWN_SECONDS,
                global_cooldown=GLOBAL_REFRESH_COOLDOWN_SECONDS):
    """Return (allowed: bool, wait_seconds: int) enforcing BOTH per-session AND shared
    global refresh controls so a new anonymous session cannot bypass upstream rate limits."""
    now = time.monotonic()
    target_tickers = [str(t).strip().upper() for t in (tickers or []) if str(t).strip()]
    with _lock:
        # 1) Per-session cooldown
        last_sess = _last_refresh_by_session.get(session_id, 0.0)
        if last_sess and now - last_sess < cooldown:
            return False, max(1, int(cooldown - (now - last_sess) + 0.999))

        # 2) Shared global sliding-window budget across ALL sessions
        _prune_global_refresh_window(now)
        if len(_global_refresh_times) >= GLOBAL_REFRESH_MAX_PER_WINDOW:
            oldest = _global_refresh_times[0]
            wait = GLOBAL_REFRESH_WINDOW_SECONDS - (now - oldest)
            return False, max(1, int(wait + 0.999))

        # 3) Shared per-ticker / global cooldown across ALL sessions
        if target_tickers:
            # Block if EVERY requested ticker was just refreshed globally within global_cooldown
            waits = [
                global_cooldown - (now - _last_refresh_by_ticker.get(t, 0.0))
                for t in target_tickers
            ]
            if waits and all(w > 0 for w in waits):
                return False, max(1, int(min(waits) + 0.999))
        elif _global_refresh_times:
            elapsed_global = now - _global_refresh_times[-1]
            if elapsed_global < global_cooldown:
                return False, max(1, int(global_cooldown - elapsed_global + 0.999))

        return True, 0


def mark_refreshed(session_id, tickers=None, global_cooldown=GLOBAL_REFRESH_COOLDOWN_SECONDS):
    """Selectively evict only the requested tickers (never unrelated cached symbols) and
    record both per-session and shared global refresh timestamps.

    Returns the list of tickers actually evicted.
    """
    now = time.monotonic()
    target_set = (
        {str(t).strip().upper() for t in tickers if str(t).strip()}
        if tickers is not None else None
    )
    evicted_tickers = []
    with _lock:
        _prune_global_refresh_window(now)
        _last_refresh_by_session[session_id] = now
        _global_refresh_times.append(now)

        if target_set is not None:
            eligible = {
                t for t in target_set
                if now - _last_refresh_by_ticker.get(t, 0.0) >= global_cooldown
            }
            for t in sorted(eligible):
                _last_refresh_by_ticker[t] = now
                evicted_tickers.append(t)
            for k in list(_entries.keys()):
                if k[0] in REFRESHABLE_KINDS and _ticker_from_cache_key(k[1]) in eligible:
                    _entries.pop(k, None)
        else:
            for k in list(_entries.keys()):
                if k[0] in REFRESHABLE_KINDS:
                    t = _ticker_from_cache_key(k[1])
                    _last_refresh_by_ticker[t] = now
                    evicted_tickers.append(t)
                    _entries.pop(k, None)
    return sorted(set(evicted_tickers))


def consume_provider_minute_budget(provider, minute_limit, window_seconds=60.0):
    """Enforce a shared process-wide per-minute request limit for an external provider."""
    name = str(provider).strip().lower()
    limit = int(minute_limit)
    now = time.monotonic()
    cutoff = now - float(window_seconds)
    with _lock:
        window = _provider_minute_windows.setdefault(name, deque())
        while window and window[0] < cutoff:
            window.popleft()
        if len(window) >= limit:
            return False
        window.append(now)
        return True


def consume_provider_budget(provider, daily_limit, utc_day=None, minute_limit=None):
    """Atomically check and consume 1 request from a shared provider budget.

    Enforces any process-wide per-minute limit first (without burning a daily slot when
    minute-limited), then persists/enforces the UTC-day limit durably via telemetry_store
    (Cloud Firestore in production, SQLite locally) so container restarts never reset it.
    """
    if minute_limit is not None:
        if not consume_provider_minute_budget(provider, minute_limit):
            return False
    from src.demo import telemetry_store
    return telemetry_store.consume_provider_quota(provider, daily_limit, utc_day=utc_day)


def provider_budget_used(provider, utc_day=None):
    from src.demo import telemetry_store
    return telemetry_store.get_provider_quota_used(provider, utc_day=utc_day)


def clear_market_cache(kinds=None):
    """Clear all (or selected) cached market entries and rate-limit history (for tests)."""
    with _lock:
        if kinds is None:
            _entries.clear()
            _last_refresh_by_session.clear()
            _last_refresh_by_ticker.clear()
            _global_refresh_times.clear()
            _provider_minute_windows.clear()
        else:
            kind_set = set(kinds)
            for k in list(_entries.keys()):
                if k[0] in kind_set:
                    _entries.pop(k, None)
    with _pace_lock:
        _last_upstream_by_kind.clear()
