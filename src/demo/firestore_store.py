"""Durable Cloud Firestore v1 REST backend for HoldingsIQ production quotas & analytics.

Provides atomic multi-document transactions across Cloud Run restarts and redeployments
using ONLY `google-auth` and `requests` (already installed via `requirements-demo.txt`,
zero heavy gRPC/C++ extensions required):
- Atomic per-session AI limit (default 5/session) and global UTC-day AI limit (default 50/day)
- Automatic retry on Firestore optimistic-concurrency conflicts (HTTP 409 ABORTED)
- Per-attempt retry accounting and final outcome/cost finalization
- Immutable pseudonymous consent records (accepted / declined / withdrawn) and feature events
- Strict fail-closed behavior: any Firestore auth, network, or persistence error returns
  QuotaStatus(allowed=False, reason="store_error") so AI calls are NEVER made uncounted
- Privacy minimization: never stores raw thesis text, prompts, names, emails, or IPs
- Works with Cloud Run Application Default Credentials (`google.auth.default`) AND
  automatically supports `FIRESTORE_EMULATOR_HOST` for local emulator testing.
"""
import json
import logging
import os
import random
import threading
import time
import uuid
from datetime import datetime, timezone

import requests

from config.demo_mode import (
    CONSENT_VERSION, daily_ai_limit, firestore_database, firestore_prefix,
    firestore_project, session_ai_limit)

logger = logging.getLogger(__name__)

DATASTORE_SCOPE = "https://www.googleapis.com/auth/datastore"
REQUEST_TIMEOUT = 10.0
MAX_TX_RETRIES = 6

_auth_lock = threading.Lock()
_cached_credentials = None
_http_session_override = None


class FirestoreStoreError(RuntimeError):
    """Raised on any Firestore communication, auth, or transaction failure."""


def set_http_session_override(session):
    """Inject a custom requests-compatible session (for deterministic unit/concurrency tests)."""
    global _http_session_override
    _http_session_override = session


def clear_firestore_auth_cache():
    global _cached_credentials
    with _auth_lock:
        _cached_credentials = None


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_utc_str():
    return datetime.now(timezone.utc).date().isoformat()


def _base_url():
    emulator = (os.environ.get("FIRESTORE_EMULATOR_HOST") or "").strip()
    if emulator:
        scheme = "" if emulator.startswith(("http://", "https://")) else "http://"
        return f"{scheme}{emulator.rstrip('/')}/v1"
    return "https://firestore.googleapis.com/v1"


def _db_root():
    project = firestore_project()
    if not project:
        raise FirestoreStoreError("Firestore project is not configured.")
    database = firestore_database()
    return f"projects/{project}/databases/{database}"


def _doc_name(collection, doc_id):
    return f"{_db_root()}/documents/{collection}/{doc_id}"


def _col(suffix):
    return f"{firestore_prefix()}_{suffix}"


def _auth_headers():
    if (os.environ.get("FIRESTORE_EMULATOR_HOST") or "").strip():
        return {"Authorization": "Bearer owner", "Content-Type": "application/json"}
    if _http_session_override is not None:
        return {"Authorization": "Bearer test-token", "Content-Type": "application/json"}
    global _cached_credentials
    try:
        import google.auth
        from google.auth.transport.requests import Request as AuthRequest
    except ImportError as exc:
        raise FirestoreStoreError(f"google-auth unavailable: {exc}") from exc

    with _auth_lock:
        if _cached_credentials is None:
            creds, _ = google.auth.default(scopes=[DATASTORE_SCOPE])
            _cached_credentials = creds
        if not _cached_credentials.valid or _cached_credentials.expired:
            _cached_credentials.refresh(AuthRequest())
        token = _cached_credentials.token
    if not token:
        raise FirestoreStoreError("Could not acquire Google Cloud access token for Firestore.")
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _http_post(path, payload):
    url = f"{_base_url()}/{path.lstrip('/')}"
    headers = _auth_headers()
    client = _http_session_override or requests
    try:
        resp = client.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
    except Exception as exc:
        raise FirestoreStoreError(f"Firestore POST {path} failed: {exc}") from exc
    return resp


def _http_get(path):
    url = f"{_base_url()}/{path.lstrip('/')}"
    headers = _auth_headers()
    client = _http_session_override or requests
    try:
        resp = client.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    except Exception as exc:
        raise FirestoreStoreError(f"Firestore GET {path} failed: {exc}") from exc
    return resp


# --- Firestore JSON value encoding/decoding -------------------------------------------

def _to_fs_value(value):
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": float(value)}
    return {"stringValue": str(value)}


def _to_fs_fields(mapping):
    return {str(k): _to_fs_value(v) for k, v in mapping.items()}


def _from_fs_value(val):
    if not isinstance(val, dict):
        return None
    if "integerValue" in val:
        return int(val["integerValue"])
    if "doubleValue" in val:
        return float(val["doubleValue"])
    if "booleanValue" in val:
        return bool(val["booleanValue"])
    if "stringValue" in val:
        return str(val["stringValue"])
    if "nullValue" in val:
        return None
    return None


def _from_fs_doc(doc):
    if not isinstance(doc, dict):
        return {}
    fields = doc.get("fields") or {}
    return {k: _from_fs_value(v) for k, v in fields.items()}


def _increment_transform(doc_path, increments):
    return {
        "transform": {
            "document": doc_path,
            "fieldTransforms": [
                {"fieldPath": field, "increment": _to_fs_value(delta)}
                for field, delta in increments.items()
            ],
        }
    }


def _update_write(doc_path, fields, update_mask=None):
    write = {"update": {"name": doc_path, "fields": _to_fs_fields(fields)}}
    if update_mask:
        write["updateMask"] = {"fieldPaths": list(update_mask)}
    return write


def _batch_get(doc_paths, transaction=None):
    payload = {"documents": list(doc_paths)}
    if transaction is not None:
        payload["transaction"] = transaction
    resp = _http_post(f"{_db_root()}/documents:batchGet", payload)
    if resp.status_code >= 400:
        raise FirestoreStoreError(f"Firestore batchGet HTTP {resp.status_code}: {resp.text[:200]}")
    items = resp.json()
    found = {}
    if isinstance(items, list):
        for item in items:
            doc = item.get("found")
            if isinstance(doc, dict) and doc.get("name"):
                found[doc["name"]] = _from_fs_doc(doc)
    return found


def _begin_tx():
    resp = _http_post(
        f"{_db_root()}/documents:beginTransaction",
        {"options": {"readWrite": {}}},
    )
    if resp.status_code >= 400:
        raise FirestoreStoreError(f"Firestore beginTransaction HTTP {resp.status_code}")
    tx = (resp.json() or {}).get("transaction")
    if not tx:
        raise FirestoreStoreError("Firestore beginTransaction returned empty token.")
    return tx


def _rollback_tx(tx):
    try:
        _http_post(f"{_db_root()}/documents:rollback", {"transaction": tx})
    except Exception:
        pass


def _commit_writes(writes, transaction=None):
    payload = {"writes": writes}
    if transaction is not None:
        payload["transaction"] = transaction
    return _http_post(f"{_db_root()}/documents:commit", payload)


# --- Public TelemetryStore Interface (mirrors sqlite backend) -------------------------

def record_consent(visitor_id, session_id, status, consent_version=CONSENT_VERSION,
                   adult_evaluator_ack=False, disclosure_ack=False):
    """Append an immutable pseudonymous consent record and increment aggregate counters."""
    if status not in ("accepted", "declined", "withdrawn"):
        raise ValueError(f"Unsupported consent status: {status!r}")
    event_id = uuid.uuid4().hex
    now = _now_iso()
    writes = [
        _update_write(
            _doc_name(_col("consent_events"), event_id),
            {
                "visitor_id": str(visitor_id),
                "session_id": str(session_id),
                "status": status,
                "consent_version": str(consent_version),
                "adult_evaluator_ack": bool(adult_evaluator_ack),
                "disclosure_ack": bool(disclosure_ack),
                "created_at": now,
            },
        ),
        _update_write(
            _doc_name(_col("visitors"), str(visitor_id)),
            {"visitor_id": str(visitor_id), "last_seen": now},
        ),
        _increment_transform(_doc_name(_col("meta"), "summary"), {f"consent_{status}": 1}),
    ]
    try:
        resp = _commit_writes(writes)
        if resp.status_code >= 400:
            logger.warning("Firestore record_consent failed HTTP %s", resp.status_code)
            return False
        return True
    except FirestoreStoreError as exc:
        logger.warning("Could not persist consent event to Firestore: %s", exc)
        return False


def record_feature_event(visitor_id, session_id, event_name, metadata=None):
    """Record a lightweight pseudonymous feature usage counter event (no PII/thesis text)."""
    event_id = uuid.uuid4().hex
    now = _now_iso()
    safe_name = "".join(c if c.isalnum() or c == "_" else "_" for c in str(event_name))[:64]
    try:
        payload_json = json.dumps(metadata or {}, sort_keys=True)
    except (TypeError, ValueError) as exc:
        logger.warning("Invalid feature event metadata for %s: %s", event_name, exc)
        return False
    writes = [
        _update_write(
            _doc_name(_col("feature_events"), event_id),
            {
                "visitor_id": str(visitor_id),
                "session_id": str(session_id),
                "event_name": str(event_name),
                "metadata_json": payload_json,
                "created_at": now,
            },
        ),
        _update_write(
            _doc_name(_col("visitors"), str(visitor_id)),
            {"visitor_id": str(visitor_id), "last_seen": now},
        ),
        _increment_transform(_doc_name(_col("meta"), "summary"), {f"feature_{safe_name}": 1}),
    ]
    try:
        resp = _commit_writes(writes)
        if resp.status_code >= 400:
            logger.warning("Firestore record_feature_event failed HTTP %s", resp.status_code)
            return False
        return True
    except FirestoreStoreError as exc:
        logger.warning("Could not persist feature event to Firestore: %s", exc)
        return False


def get_quota_status(session_id, utc_day=None):
    """Read current server-side session and global UTC-day AI usage counts (fail closed)."""
    from src.demo.telemetry_store import QuotaStatus
    s_limit = session_ai_limit()
    d_limit = daily_ai_limit()
    day = utc_day or _today_utc_str()
    try:
        s_doc = _doc_name(_col("sessions"), str(session_id))
        d_doc = _doc_name(_col("daily"), day)
        docs = _batch_get([s_doc, d_doc])
        s_used = int((docs.get(s_doc) or {}).get("used") or 0)
        d_used = int((docs.get(d_doc) or {}).get("used") or 0)
        reason = None
        if s_used >= s_limit:
            reason = "session_limit"
        elif d_used >= d_limit:
            reason = "daily_limit"
        return QuotaStatus(
            allowed=reason is None,
            session_used=s_used,
            session_limit=s_limit,
            daily_used=d_used,
            daily_limit=d_limit,
            reason=reason,
        )
    except FirestoreStoreError as exc:
        logger.error("Firestore quota status read failed (failing closed): %s", exc)
        return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")


def reserve_ai_slot(visitor_id, session_id, feature, input_chars=0, attempt_number=1,
                    model_name="", utc_day=None):
    """Atomically check and reserve one AI request slot inside a Firestore transaction.

    Retries automatically on HTTP 409 ABORTED contention. Fails closed on any store error.
    """
    from src.demo.telemetry_store import QuotaStatus, estimate_cost_usd, estimate_tokens
    s_limit = session_ai_limit()
    d_limit = daily_ai_limit()
    day = utc_day or _today_utc_str()
    in_tokens = estimate_tokens(input_chars)
    base_cost = estimate_cost_usd(in_tokens, 0)

    for attempt in range(MAX_TX_RETRIES):
        tx = None
        try:
            tx = _begin_tx()
            s_doc = _doc_name(_col("sessions"), str(session_id))
            d_doc = _doc_name(_col("daily"), day)
            meta_doc = _doc_name(_col("meta"), "summary")
            docs = _batch_get([s_doc, d_doc], transaction=tx)
            s_used = int((docs.get(s_doc) or {}).get("used") or 0)
            d_used = int((docs.get(d_doc) or {}).get("used") or 0)
            d_cost = float((docs.get(d_doc) or {}).get("est_cost_usd") or 0.0)

            reason = None
            if s_used >= s_limit:
                reason = "session_limit"
            elif d_used >= d_limit:
                reason = "daily_limit"

            req_id = uuid.uuid4().hex
            req_doc = _doc_name(_col("ai_requests"), req_id)
            now = _now_iso()

            if reason is not None:
                writes = [
                    _update_write(
                        req_doc,
                        {
                            "request_id": req_id,
                            "visitor_id": str(visitor_id),
                            "session_id": str(session_id),
                            "feature": str(feature),
                            "utc_day": day,
                            "attempt_number": int(attempt_number),
                            "outcome": "quota_denied",
                            "input_chars": int(input_chars),
                            "est_input_tokens": in_tokens,
                            "est_output_tokens": 0,
                            "est_cost_usd": 0.0,
                            "model_name": str(model_name),
                            "created_at": now,
                        },
                    ),
                    _increment_transform(meta_doc, {"outcome_quota_denied": 1}),
                ]
                resp = _commit_writes(writes, transaction=tx)
                if resp.status_code == 409:
                    time.sleep(0.02 * (attempt + 1) + random.uniform(0.0, 0.02))
                    continue
                if resp.status_code >= 400:
                    raise FirestoreStoreError(f"Commit denied record HTTP {resp.status_code}")
                return QuotaStatus(
                    allowed=False,
                    session_used=s_used,
                    session_limit=s_limit,
                    daily_used=d_used,
                    daily_limit=d_limit,
                    reason=reason,
                )

            writes = [
                _update_write(
                    s_doc,
                    {"session_id": str(session_id), "used": s_used + 1, "updated_at": now},
                ),
                _update_write(
                    d_doc,
                    {
                        "utc_day": day,
                        "used": d_used + 1,
                        "est_cost_usd": round(d_cost + base_cost, 8),
                        "updated_at": now,
                    },
                ),
                _update_write(
                    req_doc,
                    {
                        "request_id": req_id,
                        "visitor_id": str(visitor_id),
                        "session_id": str(session_id),
                        "feature": str(feature),
                        "utc_day": day,
                        "attempt_number": int(attempt_number),
                        "outcome": "reserved",
                        "input_chars": int(input_chars),
                        "est_input_tokens": in_tokens,
                        "est_output_tokens": 0,
                        "est_cost_usd": base_cost,
                        "model_name": str(model_name),
                        "created_at": now,
                    },
                ),
                _update_write(
                    _doc_name(_col("visitors"), str(visitor_id)),
                    {"visitor_id": str(visitor_id), "last_seen": now},
                ),
                _increment_transform(
                    meta_doc,
                    {
                        "ai_requests_total": 1,
                        "ai_est_input_tokens_total": in_tokens,
                        "ai_est_cost_total_usd": base_cost,
                        "outcome_reserved": 1,
                    },
                ),
            ]
            resp = _commit_writes(writes, transaction=tx)
            if resp.status_code == 409:
                time.sleep(0.02 * (attempt + 1) + random.uniform(0.0, 0.02))
                continue
            if resp.status_code >= 400:
                raise FirestoreStoreError(f"Firestore commit HTTP {resp.status_code}")
            return QuotaStatus(
                allowed=True,
                session_used=s_used + 1,
                session_limit=s_limit,
                daily_used=d_used + 1,
                daily_limit=d_limit,
                reason=None,
                request_id=req_id,
            )
        except FirestoreStoreError as exc:
            if tx is not None:
                _rollback_tx(tx)
            logger.error("Firestore quota reservation failed (failing closed): %s", exc)
            return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")
        except Exception as exc:
            if tx is not None:
                _rollback_tx(tx)
            logger.error("Unexpected Firestore quota error (failing closed): %s", exc)
            return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")

    logger.error("Firestore quota reservation exhausted retries (failing closed).")
    return QuotaStatus(False, s_limit, s_limit, d_limit, d_limit, reason="store_error")


def finalize_ai_slot(request_id, outcome, output_chars=0):
    """Update a reserved Firestore AI request with final outcome, output tokens, and cost."""
    if request_id is None:
        return False
    from src.demo.telemetry_store import estimate_cost_usd, estimate_tokens
    out_tokens = estimate_tokens(output_chars)
    safe_outcome = "".join(c if c.isalnum() or c == "_" else "_" for c in str(outcome))[:40]
    try:
        req_doc = _doc_name(_col("ai_requests"), str(request_id))
        docs = _batch_get([req_doc])
        existing = docs.get(req_doc) or {}
        in_tokens = int(existing.get("est_input_tokens") or 0)
        prev_cost = float(existing.get("est_cost_usd") or 0.0)
        prev_out = int(existing.get("est_output_tokens") or 0)
        prev_outcome = str(existing.get("outcome") or "reserved")
        day = str(existing.get("utc_day") or _today_utc_str())

        new_cost = estimate_cost_usd(in_tokens, out_tokens)
        cost_delta = round(new_cost - prev_cost, 8)
        out_delta = out_tokens - prev_out

        meta_doc = _doc_name(_col("meta"), "summary")
        d_doc = _doc_name(_col("daily"), day)
        meta_inc = {}
        if out_delta:
            meta_inc["ai_est_output_tokens_total"] = out_delta
        if abs(cost_delta) > 1e-12:
            meta_inc["ai_est_cost_total_usd"] = cost_delta
        if prev_outcome != safe_outcome:
            meta_inc[f"outcome_{prev_outcome}"] = -1
            meta_inc[f"outcome_{safe_outcome}"] = 1

        writes = [
            _update_write(
                req_doc,
                {
                    "outcome": safe_outcome,
                    "est_output_tokens": out_tokens,
                    "est_cost_usd": new_cost,
                },
                update_mask=["outcome", "est_output_tokens", "est_cost_usd"],
            ),
        ]
        if abs(cost_delta) > 1e-12:
            writes.append(_increment_transform(d_doc, {"est_cost_usd": cost_delta}))
        if meta_inc:
            writes.append(_increment_transform(meta_doc, meta_inc))

        resp = _commit_writes(writes)
        return resp.status_code < 400
    except FirestoreStoreError as exc:
        logger.warning("Could not finalize Firestore AI request %s: %s", request_id, exc)
        return False


def _provider_doc_id(provider, utc_day):
    safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in str(provider).strip().lower())
    return f"{safe}_{utc_day}"


def consume_provider_quota(provider, daily_limit, utc_day=None):
    """Atomically check and consume 1 request from a durable Firestore UTC-day provider
    quota (e.g. Marketaux 20/day, Finnhub 500/day). Fails closed on any Firestore error."""
    day = utc_day or _today_utc_str()
    limit = int(daily_limit)
    doc_path = _doc_name(_col("provider_daily"), _provider_doc_id(provider, day))
    name = str(provider).strip().lower()

    for attempt in range(MAX_TX_RETRIES):
        tx = None
        try:
            tx = _begin_tx()
            docs = _batch_get([doc_path], transaction=tx)
            used = int((docs.get(doc_path) or {}).get("used") or 0)
            if used >= limit:
                _rollback_tx(tx)
                return False
            writes = [
                _update_write(
                    doc_path,
                    {
                        "provider": name,
                        "utc_day": day,
                        "used": used + 1,
                        "daily_limit": limit,
                        "updated_at": _now_iso(),
                    },
                ),
            ]
            resp = _commit_writes(writes, transaction=tx)
            if resp.status_code == 409:
                time.sleep(0.02 * (attempt + 1) + random.uniform(0.0, 0.02))
                continue
            if resp.status_code >= 400:
                raise FirestoreStoreError(f"Firestore provider quota commit HTTP {resp.status_code}")
            return True
        except FirestoreStoreError as exc:
            if tx is not None:
                _rollback_tx(tx)
            logger.error("Firestore provider quota for %s failed (failing closed): %s", name, exc)
            return False
        except Exception as exc:
            if tx is not None:
                _rollback_tx(tx)
            logger.error("Unexpected Firestore provider quota error for %s (failing closed): %s", name, exc)
            return False

    logger.error("Firestore provider quota for %s exhausted retries (failing closed).", name)
    return False


def get_provider_quota_used(provider, utc_day=None):
    """Read durable Firestore UTC-day usage count for an external provider."""
    day = utc_day or _today_utc_str()
    doc_path = _doc_name(_col("provider_daily"), _provider_doc_id(provider, day))
    try:
        docs = _batch_get([doc_path])
        return int((docs.get(doc_path) or {}).get("used") or 0)
    except FirestoreStoreError as exc:
        logger.warning("Could not read Firestore provider quota for %s: %s", provider, exc)
        return 0


def get_owner_analytics(utc_day=None):
    """Read lightweight aggregate owner analytics from Firestore (no visitor PII)."""
    day = utc_day or _today_utc_str()
    meta_doc = _doc_name(_col("meta"), "summary")
    d_doc = _doc_name(_col("daily"), day)
    fh_doc = _doc_name(_col("provider_daily"), _provider_doc_id("finnhub", day))
    mx_doc = _doc_name(_col("provider_daily"), _provider_doc_id("marketaux", day))
    docs = _batch_get([meta_doc, d_doc, fh_doc, mx_doc])
    summary = docs.get(meta_doc) or {}
    daily = docs.get(d_doc) or {}
    provider_usage = {
        "finnhub": int((docs.get(fh_doc) or {}).get("used") or 0),
        "marketaux": int((docs.get(mx_doc) or {}).get("used") or 0),
    }

    consent_counts = {}
    ai_by_outcome = {}
    feature_counts = {}
    for key, value in summary.items():
        if key.startswith("consent_") and int(value or 0) > 0:
            consent_counts[key.removeprefix("consent_")] = int(value)
        elif key.startswith("outcome_") and int(value or 0) > 0:
            ai_by_outcome[key.removeprefix("outcome_")] = int(value)
        elif key.startswith("feature_") and int(value or 0) > 0:
            feature_counts[key.removeprefix("feature_")] = int(value)

    # Count distinct pseudonymous visitor documents (capped page size for lightweight query)
    unique_visitors = 0
    try:
        resp = _http_get(f"{_db_root()}/documents/{_col('visitors')}?pageSize=1000&mask.fieldPaths=visitor_id")
        if resp.status_code < 400:
            unique_visitors = len((resp.json() or {}).get("documents") or [])
    except FirestoreStoreError:
        unique_visitors = 0

    return {
        "backend": "firestore",
        "utc_day": day,
        "limits": {
            "session_ai_limit": session_ai_limit(),
            "daily_ai_limit": daily_ai_limit(),
        },
        "unique_pseudonymous_visitors": int(unique_visitors),
        "consent_events": consent_counts,
        "ai_requests_today": int(daily.get("used") or 0),
        "ai_est_cost_today_usd": round(float(daily.get("est_cost_usd") or 0.0), 6),
        "ai_requests_total": int(summary.get("ai_requests_total") or 0),
        "ai_est_input_tokens_total": int(summary.get("ai_est_input_tokens_total") or 0),
        "ai_est_output_tokens_total": int(summary.get("ai_est_output_tokens_total") or 0),
        "ai_est_cost_total_usd": round(float(summary.get("ai_est_cost_total_usd") or 0.0), 6),
        "ai_by_outcome": ai_by_outcome,
        "feature_counts": feature_counts,
        "provider_daily_usage": provider_usage,
    }
