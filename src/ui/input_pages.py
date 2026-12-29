"""Portfolio page (Person B): Add a stock at the top, the Portfolio and Watchlist tables
(portfolio_table.py), and Manage portfolio (remove holdings, clear, reset) at the bottom.

Add a stock uses the same company picker as New thesis, and Enter does not submit the
form. After a stock is added, a button offers to write its thesis (optional).
"""
from datetime import datetime, timezone

import streamlit as st

from config.demo_mode import is_public_demo
from src.data_sources.company_list import company_list, picker_options
from src.storage.portability import export_workspace_json, parse_workspace_json
from src.storage.portfolio_store import (
    add_holding, load_portfolio, reset_portfolio_to_demo, save_portfolio, validate_holding)
from src.storage.thesis_store import (
    latest_by_ticker, load_theses, replace_all_theses)
from src.ui.company_picker import render_company_picker, schedule_clear_picker_state
from src.ui.navigation import THESIS_TAB, open_stock, write_thesis
from src.ui.portfolio_table import money, render_portfolio_tables, shares_text

FLASH_KEY = "portfolio_message"
ADDED_FLASH_KEY = "portfolio_added_ticker"
CONFIRM_KEY = "confirm_manage"
IMPORT_CONFIRM_KEY = "confirm_import_workspace"
IMPORT_UPLOAD_VER_KEY = "workspace_import_upload_ver"
PICK_KEY = "add_company_pick"
TYPED_KEY = "add_typed_ticker"
REMOVE_KEY = "remove_holding"


def _flash(kind, text):
    """Keep a message ('success' or 'error') for the next rerun."""
    st.session_state[FLASH_KEY] = (kind, text)


def _show_flash():
    message = st.session_state.pop(FLASH_KEY, None)
    if message:
        kind, text = message
        getattr(st, kind)(text)


# --- add a stock ------------------------------------------------------------------

def _add_form(holdings, latest):
    """The form inside "Add a stock". Returns (ticker, shares, avg_cost) when submitted,
    else None."""
    companies = company_list()
    held = {h["ticker"] for h in holdings or []}
    demo = is_public_demo()
    # In public_demo mode, render the mutually exclusive company picker OUTSIDE the form so
    # switching Search vs Manual clears the opposite field immediately and prevents stale
    # manual tickers from overriding a selected company.
    picked_ticker = ""
    if demo:
        if companies:
            watchlist = [t for t in latest if t not in held]
            picked_ticker = render_company_picker(
                picker_options(companies, first=watchlist), PICK_KEY, TYPED_KEY,
                help_text="Search US stocks listed on Nasdaq, NYSE, or CBOE. Watchlist stocks "
                          "appear first. Adding an existing holding averages your cost.",
                typed_in_expander=False)
        else:
            picked_ticker = st.text_input("Ticker", placeholder="AAPL", key=TYPED_KEY).strip()

    # Enter must not submit: it would add the stock before the company is picked
    with st.form("add_holding_form", enter_to_submit=False, clear_on_submit=True):
        if demo:
            ticker = picked_ticker
        elif companies:
            watchlist = [t for t in latest if t not in held]
            ticker = render_company_picker(
                picker_options(companies, first=watchlist), PICK_KEY, TYPED_KEY,
                help_text="US stocks listed on Nasdaq, NYSE or CBOE. Your watchlist stocks "
                          "come first. Adding a stock you already hold adds the shares and "
                          "averages the cost.",
                typed_in_expander=False)
        else:   # the SEC list could not be read: type the ticker
            ticker = st.text_input("Ticker", placeholder="AAPL", key=TYPED_KEY).strip()
        shares_col, cost_col = st.columns(2)
        shares = shares_col.number_input("Shares", min_value=0.0, step=1.0, format="%g",
                                          value=None, placeholder="e.g. 40")
        avg_cost = cost_col.number_input("Average cost (USD)", min_value=0.0, step=0.01,
                                         format="%.2f", value=None, placeholder="e.g. 170.00")
        submitted = st.form_submit_button("Add stock", type="primary")
    return (ticker, shares, avg_cost) if submitted else None


def _save_holding(ticker, shares, avg_cost):
    """Validate and save. Returns (saved ticker, None) or (None, error message)."""
    if not ticker:
        return None, "Choose a company or type a ticker first. Nothing was added."
    with st.spinner("Checking ticker..."):
        clean, error = validate_holding(
            {"ticker": ticker, "shares": shares, "avg_cost": avg_cost})
        merged = add_holding(clean) if clean else None
    if error:
        return None, error
    if merged is None:
        return None, ("Your saved portfolio could not be read, so nothing was added. Use "
                      "'Reset to demo portfolio' under Manage portfolio.")
    if not save_portfolio(merged):
        return None, "Your portfolio could not be saved. Nothing was changed."
    return clean["ticker"], None


def _render_added(ticker, latest):
    """Success line with the next step: write a thesis (optional) or open the stock/thesis."""
    demo = is_public_demo()
    text, button = st.columns([2.5, 2.0] if demo else [3, 1.5], vertical_alignment="center")
    if ticker in latest:
        msg = (f"{ticker} added to your portfolio. Existing thesis kept."
               if demo else f"{ticker} added to your portfolio.")
        text.success(msg)
        if demo:
            button.button(f"Open {ticker} thesis", on_click=open_stock,
                          args=(ticker, THESIS_TAB), width="stretch")
        else:
            button.button(f"Open {ticker}", on_click=open_stock, args=(ticker,), width="stretch")
    else:
        msg = (f"{ticker} added. Write a thesis now or come back later."
               if demo else f"{ticker} added to your portfolio.")
        text.success(msg)
        button.button(f"Write a thesis for {ticker}", icon=":material/arrow_forward:",
                      on_click=write_thesis, args=(ticker,), width="stretch",
                      help="Optional. Opens New thesis on the Thesis page with this "
                           "stock filled in.")


def _draw_add_stock(holdings, latest):
    """Collapsed under the page title; open when the portfolio is empty."""
    with st.expander("Add a stock", icon=":material/add:", expanded=not holdings):
        submitted = _add_form(holdings, latest)
    if submitted is None:
        return
    ticker, error = _save_holding(*submitted)
    if error:
        st.error(error)
    else:
        if is_public_demo():
            schedule_clear_picker_state(PICK_KEY, TYPED_KEY)
            st.session_state[ADDED_FLASH_KEY] = ticker
            st.rerun(scope="app")
        else:
            _render_added(ticker, latest)


@st.fragment
def _add_stock_fragment(holdings, latest):
    """Isolated fragment so searching companies or toggling ticker mode never flickers the sidebar."""
    _draw_add_stock(holdings, latest)


def render_add_stock(holdings, latest):
    """Render Add a stock (fragment-isolated in public_demo mode) and post-add banner."""
    if is_public_demo():
        _add_stock_fragment(holdings, latest)
        added = st.session_state.pop(ADDED_FLASH_KEY, None)
        if added:
            _render_added(added, latest)
    else:
        _draw_add_stock(holdings, latest)


# --- manage -------------------------------------------------------------------------

def removed_text(gone):
    """"KO (60 shares at $58.00), BR (40 shares at $170.00)": enough to add them again."""
    return ", ".join(f"{h['ticker']} ({shares_text(h['shares'])} shares at "
                     f"{money(h['avg_cost'])})" for h in gone)


def _remove(holdings):
    """Button callback: remove the holdings picked in the multiselect."""
    picked = set(st.session_state.get(REMOVE_KEY) or [])
    gone = [h for h in holdings if h["ticker"] in picked]
    if not gone:
        return
    if save_portfolio([h for h in holdings if h["ticker"] not in picked]):
        _flash("success", f"Removed {removed_text(gone)}. Add them again to undo. Their "
                          "theses, if any, are kept." if len(gone) > 1 else
                          f"Removed {removed_text(gone)}. Add it again to undo. Its thesis, "
                          "if any, is kept.")
    else:
        _flash("error", "Nothing was removed: the portfolio could not be saved.")
    st.session_state[REMOVE_KEY] = []


def _clear_portfolio():
    if save_portfolio([]):
        _flash("success", "Portfolio cleared.")
    else:
        _flash("error", "The portfolio could not be cleared.")
    st.session_state[CONFIRM_KEY] = False


def _reset_portfolio():
    if reset_portfolio_to_demo():
        _flash("success", "Portfolio reset to the demo portfolio.")
    else:
        _flash("error", "The demo portfolio could not be restored.")
    st.session_state[CONFIRM_KEY] = False


def _clear_workspace_caches_after_restore():
    """Clear stale AI explanations, pending suggestions, and picker state after JSON restore."""
    from src.ui import thesis_ai
    st.session_state.pop(thesis_ai.EXPLAIN_KEY, None)
    st.session_state.pop(thesis_ai.SUGGEST_KEY, None)
    st.session_state.pop(thesis_ai.MESSAGE_KEY, None)
    st.session_state.pop(thesis_ai.CLARIFY_KEY, None)
    schedule_clear_picker_state(PICK_KEY, TYPED_KEY)


def render_backup_restore(holdings, records):
    """User-managed JSON export and validated restore (no accounts or server persistence)."""
    with st.expander("Backup & restore (JSON)", icon=":material/download:"):
        st.markdown("**Export workspace**")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        payload_text = export_workspace_json(holdings, records)
        st.download_button(
            "Download backup (.json)",
            data=payload_text.encode("utf-8"),
            file_name=f"holdingsiq-workspace-{today_str}.json",
            mime="application/json",
            key="workspace_export_btn",
            width="stretch",
        )
        st.caption(
            "Saves your portfolio, theses, rules, and full version history to your device or "
            "cloud drive. Never includes credentials, consent state, quota counters, or session IDs."
        )

        st.divider()
        st.markdown("**Restore from backup**")
        upload_ver = int(st.session_state.get(IMPORT_UPLOAD_VER_KEY, 0))
        uploaded = st.file_uploader(
            "Choose a HoldingsIQ JSON backup file",
            type=["json"],
            key=f"workspace_import_upload_{upload_ver}",
            help="Validated holdingsiq.workspace.v1 JSON file (max 512 KB).",
        )
        if uploaded is None:
            return
        bundle, error = parse_workspace_json(uploaded.getvalue())
        if error:
            st.error(f"Could not read backup: {error}")
            return
        summary = bundle["summary"]
        when_note = f" · exported {bundle['exported_at'][:16].replace('T', ' ')} UTC" if bundle["exported_at"] else ""
        st.info(
            f"Valid backup ready: **{summary['holdings_count']}** "
            f"{'holding' if summary['holdings_count'] == 1 else 'holdings'} and "
            f"**{summary['theses_versions']}** thesis "
            f"{'version' if summary['theses_versions'] == 1 else 'versions'} across "
            f"**{summary['theses_tickers']}** "
            f"{'company' if summary['theses_tickers'] == 1 else 'companies'}{when_note}."
        )
        confirmed = st.checkbox(
            "I confirm. This replaces my current portfolio and theses (including version history).",
            key=f"{IMPORT_CONFIRM_KEY}_{upload_ver}",
        )
        if st.button(
            "Restore workspace from JSON",
            key=f"workspace_restore_btn_{upload_ver}",
            type="primary",
            disabled=not confirmed,
            width="stretch",
        ):
            ok_p = save_portfolio(bundle["portfolio"])
            ok_t = replace_all_theses(bundle["theses"]) if ok_p else False
            if ok_p and ok_t:
                _clear_workspace_caches_after_restore()
                st.session_state[IMPORT_UPLOAD_VER_KEY] = upload_ver + 1
                _flash(
                    "success",
                    f"Restored {summary['holdings_count']} "
                    f"{'holding' if summary['holdings_count'] == 1 else 'holdings'} and "
                    f"{summary['theses_versions']} thesis "
                    f"{'version' if summary['theses_versions'] == 1 else 'versions'} from backup.",
                )
                st.rerun(scope="app") if is_public_demo() else st.rerun()
            else:
                st.error("Backup could not be restored. Nothing was changed.")


def render_manage_portfolio(holdings):
    with st.expander("Manage portfolio"):
        if holdings:
            st.markdown("**Remove holdings**")
            pick, button = st.columns([3, 1], vertical_alignment="bottom")
            pick.multiselect("Holdings to remove", [h["ticker"] for h in holdings],
                             key=REMOVE_KEY, placeholder="Choose one or more")
            button.button("Remove", on_click=_remove, args=(holdings,), width="stretch",
                          disabled=not st.session_state.get(REMOVE_KEY))
            st.caption("To change shares or cost, remove the holding and add it again.")
        st.markdown("**Whole portfolio**")
        st.checkbox("I confirm. This replaces my saved portfolio.", key=CONFIRM_KEY)
        confirmed = st.session_state.get(CONFIRM_KEY, False)
        col_clear, col_reset = st.columns(2)
        col_clear.button("Clear portfolio", on_click=_clear_portfolio, disabled=not confirmed)
        col_reset.button("Reset to demo portfolio", on_click=_reset_portfolio,
                         disabled=not confirmed)


def render_portfolio_page():
    _show_flash()
    st.subheader("Your portfolio")
    records = load_theses()
    latest = latest_by_ticker(records or [])
    render_add_stock(load_portfolio() or [], latest)
    holdings = load_portfolio()    # read again: a stock may have just been added
    if holdings is None:
        st.error("Your saved portfolio could not be read. Use 'Reset to demo portfolio' "
                 "under Manage portfolio to restore it.")
        render_manage_portfolio([])
        return
    if records is None:
        st.warning("Your saved theses could not be read, so no thesis results are shown. "
                   "Open the Thesis page to restore them.")
    render_portfolio_tables(holdings, records or [])
    if is_public_demo():
        render_backup_restore(holdings, records or [])
    render_manage_portfolio(holdings)
