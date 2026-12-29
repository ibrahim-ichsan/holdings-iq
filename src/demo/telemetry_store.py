"""Persistent SQLite store for consent records, server-side AI quotas, and owner analytics.

Designed to withstand concurrent Streamlit sessions, browser refreshes, and container
restarts (when backed by persistent storage / mounted volume). Uses only Python's stdlib
sqlite3 with WAL mode and BEGIN IMMEDIATE transactions for atomic quota enforcement.

Privacy minimization: stores only random pseudonymous visitor/session IDs, consent state,
feature counters, and aggregate request/token/cost estimates. No user registration,
emails, names, IP addresses, or prompt/thesis text are stored here.
"""
import json
import logging
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from config.demo_mode import (
    BACKEND_FIRESTORE, CONSENT_VERSION, EST_INPUT_USD_PER_1M, EST_OUTPUT_USD_PER_1M,
    daily_ai_limit, session_ai_limit, state_db_path, telemetry_backend)

logger = logging.getLogger(__name__)

COUNTED_OUTCOMES = ("reserved", "success", "busy", "failed", "validation_rejected")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS consent_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visitor_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    consent_version TEXT NOT NULL,
    adult_evaluator_ack INTEGER NOT NULL DEFAULT 0,
    disclosure_ack INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visitor_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    utc_day TEXT NOT NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    outcome TEXT NOT NULL,
    input_chars INTEGER NOT NULL DEFAULT 0,
    est_input_tokens INTEGER NOT NULL DEFAULT 0,
    est_output_tokens INTEGER NOT NULL DEFAULT 0,
    est_cost_usd REAL NOT NULL DEFAULT 0.0,
    model_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_requests_session ON ai_requests(session_id, outcome);
CREATE INDEX IF NOT EXISTS idx_ai_requests_day ON ai_requests(utc_day, outcome);

CREATE TABLE IF NOT EXISTS feature_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visitor_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_name TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_daily_usage (
    provider TEXT NOT NULL,
    utc_day TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, utc_day)
);
"""


@dataclass(frozen=True)
class QuotaStatus:
    allowed: bool
    session_used: int
    session_limit: int
    daily_used: int
    daily_limit: int
    reason: str | None = None      # None | "session_limit" | "daily_limit" | "store_error"
    request_id: int | str | None = None

    @property
    def session_remaining(self):
        return max(0, self.session_limit - self.session_used)

    @property
    def daily_remaining(self):
        return max(0, self.daily_limit - self.daily_used)


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_utc_str():
    return datetime.now(timezone.utc).date().isoformat()


def estimate_tokens(char_count):
    """Conservative token estimate (~4 chars/token, minimum 1 for non-empty text)."""
    chars = max(0, int(char_count or 0))
    return 0 if chars == 0 else max(1, math.ceil(chars / 4))


def estimate_cost_usd(input_tokens, output_tokens):
    """Estimated USD cost at standard Gemini Flash-Lite paid-tier reference rates."""
    return round(
        (max(0, int(input_tokens)) / 1_000_000) * EST_INPUT_USD_PER_1M
        + (max(0, int(output_tokens)) / 1_000_000) * EST_OUTPUT_USD_PER_1M,
        8,
    )


def _connect(db_path=None):
    path = Path(db_path) if db_path is not None else state_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.executescript(_SCHEMA)
    return conn


def _use_firestore(db_path):
    """Route to Firestore when configured as backend and no explicit SQLite db_path is passed."""
    return db_path is None and telemetry_backend() == BACKEND_FIRESTORE


def record_consent(visitor_id, session_id, status, consent_version=CONSENT_VERSION,
                   adult_evaluator_ack=False, disclosure_ack=False, db_path=None):
    """Append an immutable consent event ('accepted', 'declined', or 'withdrawn')."""
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.record_consent(
            visitor_id, session_id, status, consent_version=consent_version,
            adult_evaluator_ack=adult_evaluator_ack, disclosure_ack=disclosure_ack,
        )
    if status not in ("accepted", "declined", "withdrawn"):
        raise ValueError(f"Unsupported consent status: {status!r}")
    try:
        conn = _connect(db_path)
        try:
            conn.execute(
                "INSERT INTO consent_events "
                "(visitor_id, session_id, status, consent_version, adult_evaluator_ack, "
                "disclosure_ack, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (str(visitor_id), str(session_id), status, str(consent_version),
                 int(bool(adult_evaluator_ack)), int(bool(disclosure_ack)), _now_iso()),
            )
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Could not persist consent event: %s", exc)
        return False


def record_feature_event(visitor_id, session_id, event_name, metadata=None, db_path=None):
    """Record a lightweight pseudonymous feature usage counter event."""
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.record_feature_event(
            visitor_id, session_id, event_name, metadata=metadata,
        )
    try:
        payload = json.dumps(metadata or {}, sort_keys=True)
        conn = _connect(db_path)
        try:
            conn.execute(
                "INSERT INTO feature_events "
                "(visitor_id, session_id, event_name, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (str(visitor_id), str(session_id), str(event_name), payload, _now_iso()),
            )
            return True
        finally:
            conn.close()
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("Could not persist feature event %s: %s", event_name, exc)
        return False


def get_quota_status(session_id, db_path=None, utc_day=None):
    """Read current server-side session and global daily AI usage counts."""
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.get_quota_status(session_id, utc_day=utc_day)
    s_limit = session_ai_limit()
    d_limit = daily_ai_limit()
    day = utc_day or _today_utc_str()
    placeholders = ",".join("?" for _ in COUNTED_OUTCOMES)
    try:
        conn = _connect(db_path)
        try:
            s_used = conn.execute(
                f"SELECT COUNT(*) FROM ai_requests WHERE session_id = ? "
                f"AND outcome IN ({placeholders})",
                (str(session_id), *COUNTED_OUTCOMES),
            ).fetchone()[0]
            d_used = conn.execute(
                f"SELECT COUNT(*) FROM ai_requests WHERE utc_day = ? "
                f"AND outcome IN ({placeholders})",
                (day, *COUNTED_OUTCOMES),
            ).fetchone()[0]
        finally:
            conn.close()
        reason = None
        if s_used >= s_limit:
            reason = "session_limit"
        elif d_used >= d_limit:
            reason = "daily_limit"
        return QuotaStatus(
            allowed=reason is None,
            session_used=int(s_used),
            session_limit=s_limit,
            daily_used=int(d_used),
            daily_limit=d_limit,
            reason=reason,
        )
    except sqlite3.Error as exc:
        logger.error("Quota status read failed (failing closed): %s", exc)
        return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")


def reserve_ai_slot(visitor_id, session_id, feature, input_chars=0, attempt_number=1,
                    model_name="", db_path=None, utc_day=None):
    """Atomically check and reserve one AI request slot (including retry attempts).

    Fails closed if either the per-session limit, the global daily limit, or the
    persistence store denies the request.
    """
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.reserve_ai_slot(
            visitor_id=visitor_id, session_id=session_id, feature=feature,
            input_chars=input_chars, attempt_number=attempt_number,
            model_name=model_name, utc_day=utc_day,
        )
    s_limit = session_ai_limit()
    d_limit = daily_ai_limit()
    day = utc_day or _today_utc_str()
    in_tokens = estimate_tokens(input_chars)
    placeholders = ",".join("?" for _ in COUNTED_OUTCOMES)
    try:
        conn = _connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            s_used = conn.execute(
                f"SELECT COUNT(*) FROM ai_requests WHERE session_id = ? "
                f"AND outcome IN ({placeholders})",
                (str(session_id), *COUNTED_OUTCOMES),
            ).fetchone()[0]
            d_used = conn.execute(
                f"SELECT COUNT(*) FROM ai_requests WHERE utc_day = ? "
                f"AND outcome IN ({placeholders})",
                (day, *COUNTED_OUTCOMES),
            ).fetchone()[0]

            reason = None
            if s_used >= s_limit:
                reason = "session_limit"
            elif d_used >= d_limit:
                reason = "daily_limit"

            if reason is not None:
                conn.execute(
                    "INSERT INTO ai_requests (visitor_id, session_id, feature, utc_day, "
                    "attempt_number, outcome, input_chars, est_input_tokens, est_output_tokens, "
                    "est_cost_usd, model_name, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'quota_denied', ?, ?, 0, 0.0, ?, ?)",
                    (str(visitor_id), str(session_id), str(feature), day, int(attempt_number),
                     int(input_chars), in_tokens, str(model_name), _now_iso()),
                )
                conn.execute("COMMIT")
                return QuotaStatus(
                    allowed=False,
                    session_used=int(s_used),
                    session_limit=s_limit,
                    daily_used=int(d_used),
                    daily_limit=d_limit,
                    reason=reason,
                )

            cur = conn.execute(
                "INSERT INTO ai_requests (visitor_id, session_id, feature, utc_day, "
                "attempt_number, outcome, input_chars, est_input_tokens, est_output_tokens, "
                "est_cost_usd, model_name, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?, 0, ?, ?, ?)",
                (str(visitor_id), str(session_id), str(feature), day, int(attempt_number),
                 int(input_chars), in_tokens, estimate_cost_usd(in_tokens, 0),
                 str(model_name), _now_iso()),
            )
            req_id = cur.lastrowid
            conn.execute("COMMIT")
            return QuotaStatus(
                allowed=True,
                session_used=int(s_used) + 1,
                session_limit=s_limit,
                daily_used=int(d_used) + 1,
                daily_limit=d_limit,
                reason=None,
                request_id=int(req_id),
            )
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.error("Quota reservation failed (failing closed): %s", exc)
        return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")


def finalize_ai_slot(request_id, outcome, output_chars=0, db_path=None):
    """Update a reserved AI request row with its final outcome and estimated cost."""
    if request_id is None:
        return False
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.finalize_ai_slot(request_id, outcome, output_chars=output_chars)
    out_tokens = estimate_tokens(output_chars)
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT est_input_tokens FROM ai_requests WHERE id = ?", (int(request_id),)
            ).fetchone()
            in_tokens = int(row[0]) if row else 0
            cost = estimate_cost_usd(in_tokens, out_tokens)
            conn.execute(
                "UPDATE ai_requests SET outcome = ?, est_output_tokens = ?, est_cost_usd = ? "
                "WHERE id = ?",
                (str(outcome), out_tokens, cost, int(request_id)),
            )
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Could not finalize AI request %s: %s", request_id, exc)
        return False


def consume_provider_quota(provider, daily_limit, utc_day=None, db_path=None):
    """Atomically check and consume 1 request from a durable UTC-day provider budget.

    Persists to Firestore in production or SQLite locally so container restarts and
    scale-to-zero events never reset provider daily quotas. Fails closed on store error.
    """
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.consume_provider_quota(provider, daily_limit, utc_day=utc_day)
    name = str(provider).strip().lower()
    day = utc_day or _today_utc_str()
    limit = int(daily_limit)
    try:
        conn = _connect(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT used FROM provider_daily_usage WHERE provider = ? AND utc_day = ?",
                (name, day),
            ).fetchone()
            used = int(row[0]) if row else 0
            if used >= limit:
                conn.execute("COMMIT")
                return False
            conn.execute(
                "INSERT INTO provider_daily_usage (provider, utc_day, used, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(provider, utc_day) DO UPDATE SET used = excluded.used, "
                "updated_at = excluded.updated_at",
                (name, day, used + 1, _now_iso()),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.error("Provider quota reservation for %s failed (failing closed): %s", name, exc)
        return False


def get_provider_quota_used(provider, utc_day=None, db_path=None):
    """Read durable UTC-day usage count for an external data provider."""
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.get_provider_quota_used(provider, utc_day=utc_day)
    name = str(provider).strip().lower()
    day = utc_day or _today_utc_str()
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT used FROM provider_daily_usage WHERE provider = ? AND utc_day = ?",
                (name, day),
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Could not read provider quota for %s: %s", name, exc)
        return 0


def get_owner_analytics(db_path=None, utc_day=None):
    """Lightweight owner-only aggregate analytics snapshot (no visitor PII)."""
    if _use_firestore(db_path):
        from src.demo import firestore_store
        return firestore_store.get_owner_analytics(utc_day=utc_day)
    day = utc_day or _today_utc_str()
    placeholders = ",".join("?" for _ in COUNTED_OUTCOMES)
    conn = _connect(db_path)
    try:
        consent_rows = conn.execute(
            "SELECT status, COUNT(*) FROM consent_events GROUP BY status"
        ).fetchall()
        consent_counts = {status: int(count) for status, count in consent_rows}

        unique_visitors = conn.execute(
            "SELECT COUNT(DISTINCT visitor_id) FROM ("
            "SELECT visitor_id FROM consent_events "
            "UNION SELECT visitor_id FROM feature_events "
            "UNION SELECT visitor_id FROM ai_requests)"
        ).fetchone()[0]

        ai_by_outcome = {
            outcome: int(count)
            for outcome, count in conn.execute(
                "SELECT outcome, COUNT(*) FROM ai_requests GROUP BY outcome"
            ).fetchall()
        }
        ai_today = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(est_cost_usd), 0.0) FROM ai_requests "
            f"WHERE utc_day = ? AND outcome IN ({placeholders})",
            (day, *COUNTED_OUTCOMES),
        ).fetchone()
        ai_total = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(est_input_tokens), 0), "
            f"COALESCE(SUM(est_output_tokens), 0), COALESCE(SUM(est_cost_usd), 0.0) "
            f"FROM ai_requests WHERE outcome IN ({placeholders})",
            (*COUNTED_OUTCOMES,),
        ).fetchone()
        feature_counts = {
            name: int(count)
            for name, count in conn.execute(
                "SELECT event_name, COUNT(*) FROM feature_events GROUP BY event_name"
            ).fetchall()
        }
        provider_usage = {
            name: int(used)
            for name, used in conn.execute(
                "SELECT provider, used FROM provider_daily_usage WHERE utc_day = ?",
                (day,),
            ).fetchall()
        }
        return {
            "utc_day": day,
            "limits": {
                "session_ai_limit": session_ai_limit(),
                "daily_ai_limit": daily_ai_limit(),
            },
            "unique_pseudonymous_visitors": int(unique_visitors),
            "consent_events": consent_counts,
            "ai_requests_today": int(ai_today[0]),
            "ai_est_cost_today_usd": round(float(ai_today[1]), 6),
            "ai_requests_total": int(ai_total[0]),
            "ai_est_input_tokens_total": int(ai_total[1]),
            "ai_est_output_tokens_total": int(ai_total[2]),
            "ai_est_cost_total_usd": round(float(ai_total[3]), 6),
            "ai_by_outcome": ai_by_outcome,
            "feature_counts": feature_counts,
            "provider_daily_usage": provider_usage,
        }
    finally:
        conn.close()


if __name__ == "__main__":
    print(json.dumps(get_owner_analytics(), indent=2))
