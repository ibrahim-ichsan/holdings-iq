"""The "Company or ticker" picker, shared by New thesis (Thesis page) and Add a stock
(Portfolio page), so both behave the same (CONTRACT section 10).

In public demo mode (Phase 2D P0 fix):
- Search selection and manual ticker entry are strictly mutually exclusive modes.
- Switching modes clears the opposite widget's state so a stale manual ticker (e.g. ANT)
  can NEVER silently override a selected company (e.g. ACAD), and vice versa.
- Prefilling sets the matching mode and clears the opposite field.
"""
import streamlit as st

from config.demo_mode import is_public_demo
from src.data_sources.company_list import SEPARATOR, option_label, ticker_from_option
from src.validation.tickers import normalise_ticker

PLACEHOLDER = "Type a company name or ticker, like Tesla or TSLA"
DEMO_PLACEHOLDER = "Search by company name or ticker, like KO, Coca-Cola, or AAPL"
TYPED_LABEL = "Not in the list? Type the ticker"

SEARCH_MODE = "Search companies"
MANUAL_MODE = "Enter ticker manually"
PICKER_MODES = (SEARCH_MODE, MANUAL_MODE)


def picker_mode_key(pick_key):
    return f"{pick_key}_mode"


def clear_picker_state(pick_key, typed_key):
    """Clear all widget state for a company picker (safe BEFORE widgets render or in callbacks)."""
    st.session_state.pop(pick_key, None)
    st.session_state.pop(typed_key, None)
    st.session_state.pop(picker_mode_key(pick_key), None)


def schedule_clear_picker_state(pick_key, typed_key):
    """Mark picker state to be cleared BEFORE widgets render on the next run (safe after submit)."""
    st.session_state[f"_clear_picker_{pick_key}"] = typed_key


def search_display_label(option, existing_tickers=None):
    """Display label used by Streamlit's contains filter while preserving canonical values."""
    if not isinstance(option, str):
        return str(option)
    parts = option.split(SEPARATOR, 1)
    ticker = parts[0].strip()
    name = parts[1].strip() if len(parts) > 1 else ""
    label = option
    if "-" in name:
        spaced = " ".join(name.replace("-", " ").split())
        if spaced.lower() != name.lower():
            label = f"{option} ({spaced})"
    if existing_tickers and ticker in existing_tickers:
        label = f"{label} · Thesis saved"
    return label


def prefill(ticker, companies, options, pick_key, typed_key):
    """Fill the picker (or, for a ticker not in the list, manual mode) with a ticker sent
    from another page. Clears the opposite field so stale state can never win."""
    label = option_label(ticker, dict(companies).get(ticker))
    mode_key = picker_mode_key(pick_key)
    if label in options:
        st.session_state[mode_key] = SEARCH_MODE
        st.session_state[pick_key] = label
        st.session_state[typed_key] = ""
    else:
        st.session_state[mode_key] = MANUAL_MODE
        st.session_state[pick_key] = None
        st.session_state[typed_key] = ticker


def _on_mode_change(pick_key, typed_key):
    mode = st.session_state.get(picker_mode_key(pick_key), SEARCH_MODE)
    if mode == SEARCH_MODE:
        st.session_state[typed_key] = ""
    else:
        st.session_state[pick_key] = None


def resolve_picker_selection(mode, choice, typed):
    """Pure resolution helper: returns ONLY the active mode's normalized ticker or ''."""
    if mode == MANUAL_MODE:
        raw = str(typed or "").strip().upper()
        return raw
    return ticker_from_option(choice)


def render_company_picker(options, pick_key, typed_key, help_text, typed_in_expander=True,
                          existing_tickers=None):
    """Mutually exclusive company search vs manual ticker entry in public_demo mode;
    preserves original coursework picker in local mode. Returns the ticker ('' when none)."""
    pending_clear = st.session_state.pop(f"_clear_picker_{pick_key}", None)
    if pending_clear is not None:
        clear_picker_state(pick_key, pending_clear)
    demo = is_public_demo()
    if demo:
        from src.demo.consent import live_yahoo_active
        mode_key = picker_mode_key(pick_key)
        allow_manual = live_yahoo_active()
        if not allow_manual:
            st.session_state[mode_key] = SEARCH_MODE
            st.session_state[typed_key] = ""
            mode = SEARCH_MODE
        else:
            if mode_key not in st.session_state:
                # Default to manual mode ONLY if typed_key was prefilled and pick_key is empty
                st.session_state[mode_key] = (
                    MANUAL_MODE
                    if (str(st.session_state.get(typed_key) or "").strip()
                        and not st.session_state.get(pick_key))
                    else SEARCH_MODE
                )
            mode = st.radio(
                "How to choose a stock",
                PICKER_MODES,
                horizontal=True,
                key=mode_key,
                label_visibility="collapsed",
                on_change=_on_mode_change,
                args=(pick_key, typed_key),
            )

        if mode == SEARCH_MODE:
            # Ensure stale manual text is cleared whenever search mode is active
            if st.session_state.get(typed_key):
                st.session_state[typed_key] = ""
            choice = st.selectbox(
                "Company or ticker",
                options,
                index=None,
                filter_mode="contains",
                key=pick_key,
                placeholder=DEMO_PLACEHOLDER,
                help=help_text,
                format_func=lambda opt: search_display_label(opt, existing_tickers=existing_tickers),
            )
            resolved = resolve_picker_selection(SEARCH_MODE, choice, "")
            if resolved:
                st.caption(f"Selected: **{choice}**")
            return resolved

        # MANUAL_MODE
        if st.session_state.get(pick_key) is not None:
            st.session_state[pick_key] = None
        typed = st.text_input(
            "Ticker symbol",
            placeholder="e.g. ANT or BRK-B",
            key=typed_key,
            help="Enter any US stock ticker (for recent IPOs or listings not yet in the search list).",
        )
        resolved = resolve_picker_selection(MANUAL_MODE, None, typed)
        if resolved:
            norm = normalise_ticker(resolved)
            if norm:
                st.caption(f"Manual ticker: **{norm}** (verified before saving)")
            else:
                st.warning(f"`{resolved}` does not look like a valid ticker symbol (letters, "
                           "digits, or hyphen, e.g. AAPL or BRK-B).")
        return resolved

    # Local coursework mode preserved unchanged
    choice = st.selectbox("Company or ticker", options, index=None, filter_mode="contains",
                          key=pick_key, placeholder=PLACEHOLDER, help=help_text)
    typed_help = "Used instead of the company picked above."
    if typed_in_expander:
        with st.expander(TYPED_LABEL, expanded=bool(st.session_state.get(typed_key))):
            typed = st.text_input("Ticker", placeholder="TSLA", key=typed_key, help=typed_help)
    else:
        typed = st.text_input(TYPED_LABEL, placeholder="TSLA", key=typed_key, help=typed_help)
    return typed.strip() or ticker_from_option(choice)
