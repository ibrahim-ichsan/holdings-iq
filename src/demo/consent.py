"""Session-scoped pseudonymous identity and revocable AI consent state for public demo."""
import uuid
from datetime import datetime, timezone

from config.demo_mode import CONSENT_VERSION
from src.demo.session_state import _state_dict
from src.demo.telemetry_store import record_consent, record_feature_event

VISITOR_ID_KEY = "_demo_visitor_id"
SESSION_ID_KEY = "_demo_session_id"
CONSENT_STATUS_KEY = "_demo_consent_status"       # "pending" | "accepted" | "declined" | "withdrawn"
CONSENT_TIMESTAMP_KEY = "_demo_consent_timestamp"
CONSENT_VERSION_KEY = "_demo_consent_version"
DATA_SOURCE_KEY = "_demo_data_source"             # "synthetic" | "edgar"

STATUS_PENDING = "pending"
STATUS_ACCEPTED = "accepted"
STATUS_DECLINED = "declined"
STATUS_WITHDRAWN = "withdrawn"

DATA_SYNTHETIC = "synthetic"
DATA_EDGAR = "edgar"
DATA_LIVE = "live"


def ensure_session_identity():
    """Return (visitor_id, session_id) random pseudonymous UUIDs for this session."""
    state = _state_dict()
    if VISITOR_ID_KEY not in state:
        state[VISITOR_ID_KEY] = uuid.uuid4().hex
    if SESSION_ID_KEY not in state:
        state[SESSION_ID_KEY] = uuid.uuid4().hex
    return state[VISITOR_ID_KEY], state[SESSION_ID_KEY]


def consent_status():
    """Current session consent state: 'pending', 'accepted', 'declined', or 'withdrawn'."""
    state = _state_dict()
    return state.get(CONSENT_STATUS_KEY, STATUS_PENDING)


def has_ai_consent():
    """True ONLY when the visitor explicitly accepted AI consent in this session."""
    return consent_status() == STATUS_ACCEPTED


def consent_metadata():
    """Dict describing current session consent status, version, timestamp, and pseudonymous ID."""
    visitor_id, session_id = ensure_session_identity()
    state = _state_dict()
    return {
        "visitor_id": visitor_id,
        "session_id": session_id,
        "status": consent_status(),
        "version": state.get(CONSENT_VERSION_KEY, CONSENT_VERSION),
        "timestamp": state.get(CONSENT_TIMESTAMP_KEY),
    }


def accept_ai_consent(adult_ack=True, disclosure_ack=True, db_path=None):
    """Grant session-specific AI consent and persist the pseudonymous consent record."""
    visitor_id, session_id = ensure_session_identity()
    state = _state_dict()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state[CONSENT_STATUS_KEY] = STATUS_ACCEPTED
    state[CONSENT_TIMESTAMP_KEY] = now
    state[CONSENT_VERSION_KEY] = CONSENT_VERSION
    record_consent(
        visitor_id, session_id, STATUS_ACCEPTED,
        consent_version=CONSENT_VERSION,
        adult_evaluator_ack=adult_ack,
        disclosure_ack=disclosure_ack,
        db_path=db_path,
    )
    record_feature_event(visitor_id, session_id, "consent_accepted",
                         {"version": CONSENT_VERSION}, db_path=db_path)
    return True


def decline_ai_consent(db_path=None):
    """Decline AI consent and continue without AI (market data remains independent)."""
    visitor_id, session_id = ensure_session_identity()
    state = _state_dict()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state[CONSENT_STATUS_KEY] = STATUS_DECLINED
    state[CONSENT_TIMESTAMP_KEY] = now
    state[CONSENT_VERSION_KEY] = CONSENT_VERSION
    record_consent(
        visitor_id, session_id, STATUS_DECLINED,
        consent_version=CONSENT_VERSION,
        db_path=db_path,
    )
    record_feature_event(visitor_id, session_id, "consent_declined",
                         {"version": CONSENT_VERSION}, db_path=db_path)
    return True


def withdraw_ai_consent(db_path=None):
    """Revoke previously granted AI consent for this session and purge session AI cache."""
    visitor_id, session_id = ensure_session_identity()
    state = _state_dict()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state[CONSENT_STATUS_KEY] = STATUS_WITHDRAWN
    state[CONSENT_TIMESTAMP_KEY] = now
    state[CONSENT_VERSION_KEY] = CONSENT_VERSION
    # Immediately drop any cached AI explanations or unsaved suggestions
    for key in list(state.keys()):
        if key.startswith("ai_"):
            state.pop(key, None)
    record_consent(
        visitor_id, session_id, STATUS_WITHDRAWN,
        consent_version=CONSENT_VERSION,
        db_path=db_path,
    )
    record_feature_event(visitor_id, session_id, "consent_withdrawn",
                         {"version": CONSENT_VERSION}, db_path=db_path)
    return True


def track_feature(event_name, metadata=None, db_path=None):
    """Record a lightweight pseudonymous feature event in public demo mode."""
    visitor_id, session_id = ensure_session_identity()
    return record_feature_event(visitor_id, session_id, event_name, metadata, db_path=db_path)


def selected_data_source():
    """Active public-demo data source: 'live' (Yahoo Finance + SEC EDGAR) when enabled,
    'edgar' when EDGAR-only is configured, otherwise 'synthetic' (offline). Always
    independent of Gemini AI consent."""
    state = _state_dict()
    if DATA_SOURCE_KEY not in state:
        from config.demo_mode import is_live_market_data_enabled
        from src.data_sources.edgar_public import edgar_public_ready
        if is_live_market_data_enabled():
            return DATA_LIVE
        return DATA_EDGAR if edgar_public_ready() else DATA_SYNTHETIC
    source = state.get(DATA_SOURCE_KEY, DATA_SYNTHETIC)
    return source if source in (DATA_SYNTHETIC, DATA_EDGAR, DATA_LIVE) else DATA_SYNTHETIC


def set_data_source(source):
    """Switch active public-demo data source independently of AI consent."""
    state = _state_dict()
    chosen = source if source in (DATA_SYNTHETIC, DATA_EDGAR, DATA_LIVE) else DATA_SYNTHETIC
    state[DATA_SOURCE_KEY] = chosen
    return chosen


def live_yahoo_active():
    """True when Yahoo Finance live market data is active in public_demo mode."""
    from config.demo_mode import is_live_market_data_enabled
    return is_live_market_data_enabled() and selected_data_source() == DATA_LIVE


def live_edgar_active():
    """True when SEC EDGAR filings/fundamentals are active in public_demo mode."""
    from src.data_sources.edgar_public import edgar_public_ready
    return edgar_public_ready() and selected_data_source() in (DATA_LIVE, DATA_EDGAR)


def live_finnhub_active():
    """True when Finnhub company news is enabled and market data is not in offline mode."""
    from config.demo_mode import is_finnhub_enabled
    return is_finnhub_enabled() and selected_data_source() != DATA_SYNTHETIC


def live_marketaux_active():
    """True when Marketaux industry news is enabled and market data is not in offline mode."""
    from config.demo_mode import is_marketaux_enabled
    return is_marketaux_enabled() and selected_data_source() != DATA_SYNTHETIC
