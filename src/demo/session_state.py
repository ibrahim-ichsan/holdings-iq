"""Per-session isolated state for HoldingsIQ public demo mode.

Inside a Streamlit session (live browser or AppTest), all mutable portfolio and thesis
state lives in st.session_state as deep copies of the canonical `data/demo/` seed files,
so concurrent visitors never share edits, versions, or resets and zero files are written
to `data/user/` or `data/cache/`.

Portfolio-only reset (`reset_demo_portfolio`), theses-only reset (`reset_demo_theses`),
and full session reset (`reset_demo_session`) are kept strictly distinct.
"""
import copy
import threading

from src.demo.fixtures import load_demo_portfolio_fixture, load_demo_theses_fixture

DEMO_PORTFOLIO_KEY = "_demo_portfolio_store"
DEMO_THESES_KEY = "_demo_theses_store"
DEMO_INITIALIZED_KEY = "_demo_landing_initialized"

_fallback_local = threading.local()


def _state_dict():
    """Return the active Streamlit session_state when in a Streamlit run, else thread-local."""
    try:
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx() is not None:
            return st.session_state
    except Exception:
        pass
    if not hasattr(_fallback_local, "data"):
        _fallback_local.data = {}
    return _fallback_local.data


def clear_fallback_state():
    """Clear the non-Streamlit thread-local store (used by unit tests)."""
    _fallback_local.data = {}


def init_demo_portfolio():
    state = _state_dict()
    if DEMO_PORTFOLIO_KEY not in state:
        state[DEMO_PORTFOLIO_KEY] = load_demo_portfolio_fixture()
    return True


def get_demo_portfolio():
    state = _state_dict()
    if DEMO_PORTFOLIO_KEY not in state:
        return None
    return copy.deepcopy(state[DEMO_PORTFOLIO_KEY])


def set_demo_portfolio(holdings):
    state = _state_dict()
    state[DEMO_PORTFOLIO_KEY] = copy.deepcopy(holdings)
    return True


def reset_demo_portfolio():
    """Reset ONLY the session portfolio to the canonical seed (theses untouched)."""
    state = _state_dict()
    state[DEMO_PORTFOLIO_KEY] = load_demo_portfolio_fixture()
    return True


def init_demo_theses():
    state = _state_dict()
    if DEMO_THESES_KEY not in state:
        state[DEMO_THESES_KEY] = load_demo_theses_fixture()
    return True


def get_demo_theses():
    state = _state_dict()
    if DEMO_THESES_KEY not in state:
        return None
    return copy.deepcopy(state[DEMO_THESES_KEY])


def set_demo_theses(records):
    state = _state_dict()
    state[DEMO_THESES_KEY] = copy.deepcopy(records)
    return True


def reset_demo_theses():
    """Reset ONLY the session theses to the canonical seed (portfolio untouched)."""
    state = _state_dict()
    state[DEMO_THESES_KEY] = load_demo_theses_fixture()
    return True


def reset_demo_session(open_default=True):
    """Full session reset: restores portfolio, theses, and transient UI keys cleanly.

    Distinct from portfolio-only reset and theses-only reset.
    """
    state = _state_dict()
    state[DEMO_PORTFOLIO_KEY] = load_demo_portfolio_fixture()
    state[DEMO_THESES_KEY] = load_demo_theses_fixture()

    for key in list(state.keys()):
        if key.startswith((
            "rules_",
            "ai_",
            "last_",
            "fundamentals_",
            "events_",
            "not_live_",
            "confirm_",
            "remove_",
            "thesis_company_pick",
            "thesis_typed_ticker",
            "add_company_pick",
            "add_typed_ticker",
            "selected_ticker",
        )):
            state.pop(key, None)

    if open_default:
        state["pending_page"] = ("Portfolio", None, None)
        state[DEMO_INITIALIZED_KEY] = True
    return True
