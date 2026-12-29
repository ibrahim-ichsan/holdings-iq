"""Thesis page: write a new thesis, the overview of all theses with their results (a row
opens the stock on the Stock page), and clear/reset. The thesis form (new thesis or a new
version) and the Rule check tab are also used by the Stock page, where an existing thesis
is opened.

Rules are entered by hand or suggested from the thesis text with Gemini (thesis_ai.py).
The past years of the rule check are in past_years.py; earnings, dividends and SEC filings
are in events_panel.py.
"""
import math

import pandas as pd
import streamlit as st

from config.demo_mode import is_public_demo
from config.metrics import ALLOWED_OPERATORS, METRIC_NAMES, METRICS
from src.data_sources.company_list import company_list, display_name, option_label, picker_options
from src.storage.portfolio_store import load_portfolio
from src.storage.thesis_store import (
    clear_theses, latest_by_ticker, load_theses, reset_theses_to_demo, save_thesis,
    status_mismatch, validate_thesis)
from src.analysis.rule_checker import (
    RESULT_NOT_MONITORED, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW, RESULT_UNAVAILABLE)
from src.ui import thesis_ai
from src.ui.company_picker import (
    clear_picker_state, prefill, render_company_picker, schedule_clear_picker_state)
from src.ui.navigation import (
    PAGE_KEY, PREFILL_KEY, RULE_TAB, STOCK_PAGE, THESIS_PAGE, THESIS_TAB,
    open_stock, request_page)
from src.ui.past_years import render_past_years
from src.ui.results_pages import render_rule_check
from src.ui.thesis_help import render_rules_guide
from src.ui.thesis_history import when
from src.ui.thesis_overview import ANCHOR as OVERVIEW_ANCHOR, render_overview
from src.validation.thesis_rules import (
    STATUSES, from_display, is_percent, to_display)
from src.validation.tickers import normalise_ticker

FLASH_KEY = "thesis_messages"
CONFIRM_KEY = "confirm_manage_theses"
NOT_SAVED = " Nothing was saved."
TOP_ANCHOR = "investment-theses"
EVENTS_PLACEHOLDER_HEIGHT = 600
SMOOTH_SCROLL = "<style>[data-testid='stMain'] { scroll-behavior: smooth; }</style>"
COLUMNS = ["Metric", "Operator", "Value"]
# Editor labels carry the unit the user types in, e.g. "Revenue growth (%)".
METRIC_OPTION = {m: f"{METRICS[m]['label']} ({'%' if is_percent(m) else 'x'})"
                 for m in METRIC_NAMES}
OPTION_METRIC = {option: m for m, option in METRIC_OPTION.items()}
PICK_KEY = "thesis_company_pick"
TYPED_KEY = "thesis_typed_ticker"


def _flash(*messages):
    """Keep (kind, text) messages for the next rerun."""
    st.session_state[FLASH_KEY] = list(messages)


def show_flash():
    """Messages kept by _save. Shown on the Thesis page and on the Stock page."""
    for kind, text in st.session_state.pop(FLASH_KEY, []):
        getattr(st, kind)(text)


# --- the thesis form ---------------------------------------------------------

def _editor_table(rules):
    rows = [{"Metric": METRIC_OPTION[r["metric"]], "Operator": r["operator"],
             "Value": to_display(r["metric"], r["value"])} for r in rules]
    return pd.DataFrame(rows, columns=COLUMNS).astype({"Value": float})


def _is_blank(value):
    return value is None or value == "" or (isinstance(value, float) and math.isnan(value))


def _rules_from_editor(table):
    """Rules in CONTRACT units from the editor rows. Empty rows are skipped. Part-filled
    rows are caught by _incomplete_row first; any left keep their missing fields out,
    so validation still reports them."""
    rules = []
    for row in table.to_dict("records"):
        rule = {}
        metric = OPTION_METRIC.get(row["Metric"])
        if metric:
            rule["metric"] = metric
        if not _is_blank(row["Operator"]):
            rule["operator"] = row["Operator"]
        if not _is_blank(row["Value"]):
            rule["value"] = from_display(metric, row["Value"]) if metric else row["Value"]
        if rule:
            rules.append(rule)
    return rules


def _incomplete_row(table):
    """Error naming the first row that is only partly filled in (rows are counted as the
    user sees them, empty rows included), or None."""
    for number, row in enumerate(table.to_dict("records"), start=1):
        filled = {column: not _is_blank(row[column]) for column in COLUMNS}
        if any(filled.values()) and not all(filled.values()):
            missing = [column.lower() for column, ok in filled.items() if not ok]
            metric = OPTION_METRIC.get(row["Metric"])
            name = METRICS[metric]["label"] if metric else "no metric yet"
            return f"Row {number} ({name}): fill in the " + " and the ".join(missing) + "."
    return None


def _save(draft, current, latest):
    if current is None and not str(draft["ticker"] or "").strip():
        st.error("Choose a company or type a ticker first." + NOT_SAVED)
        return
    if current is None and normalise_ticker(draft["ticker"]) in latest:
        st.error(f"{normalise_ticker(draft['ticker'])} already has a thesis. "
                 "Open it from All theses below to edit it." + NOT_SAVED)
        return
    with st.spinner("Checking thesis..."):
        clean, result = validate_thesis(draft)
    if clean is None:
        st.error(result + NOT_SAVED)
        return
    saved = save_thesis(clean["ticker"], clean["text"], clean["rules"], clean["status"])
    if saved is None:
        st.error("The thesis could not be saved. Nothing was changed.")
        return
    if current is not None and saved["version"] == current["version"]:
        messages = [("info", "No changes, so no new version was saved.")]
    else:
        messages = [("success", f"Saved {saved['ticker']} thesis, version {saved['version']}.")]
    holdings = load_portfolio()
    held = {h["ticker"] for h in holdings} if holdings is not None else set()
    # An edited thesis has its own mismatch box above the form, so it is not repeated
    shown_above = status_mismatch(saved["ticker"], saved["status"], held) if current else None
    messages += [("warning", text) for text in result if text != shown_above]
    _flash(*messages)
    thesis_ai.forget("new" if current is None else f"{current['ticker']}_{current['version']}")
    if current is None:   # a new thesis: show its rule check result on the Stock page
        schedule_clear_picker_state(PICK_KEY, TYPED_KEY)
        request_page(STOCK_PAGE, saved["ticker"], RULE_TAB)
    st.rerun(scope="app") if is_public_demo() else st.rerun()


def _pick_ticker(latest):
    companies = company_list()
    ticker = st.session_state.pop(PREFILL_KEY, None)
    if not companies:
        if ticker:
            st.session_state[TYPED_KEY] = ticker
        return st.text_input("Ticker", placeholder="AAPL", key=TYPED_KEY)
    holdings = load_portfolio() or []
    demo = is_public_demo()
    if demo:
        # Include existing-thesis companies too so searching e.g. KO never hits a dead end:
        # un-thesized holdings first, then other un-thesized companies, then saved theses.
        unthesized_holdings = [h["ticker"] for h in holdings if h["ticker"] not in latest]
        without_thesis = picker_options(companies, exclude=latest, first=unthesized_holdings)
        with_thesis = [option_label(t, name) for t, name in companies if t in latest]
        options = without_thesis + with_thesis
        if ticker:
            prefill(ticker, companies, options, PICK_KEY, TYPED_KEY)
        return render_company_picker(
            options, PICK_KEY, TYPED_KEY,
            help_text="Search by company name or ticker (for example KO, Coca-Cola, or AAPL). "
                      "Holdings without a thesis appear first; companies with a saved thesis "
                      "offer a direct button to open and edit it.",
            existing_tickers=set(latest),
        )
    options = picker_options(companies, exclude=latest,
                             first=[h["ticker"] for h in holdings])
    if ticker:
        prefill(ticker, companies, options, PICK_KEY, TYPED_KEY)
    return render_company_picker(
        options, PICK_KEY, TYPED_KEY,
        help_text="US stocks listed on Nasdaq, NYSE or CBOE. Your holdings without a thesis "
                  "come first. Stocks that already have a thesis are not listed: open them "
                  "from All theses below.")


def _prefill_for_thesis(ticker):
    st.session_state[PREFILL_KEY] = ticker


def _open_existing_thesis(ticker):
    clear_picker_state(PICK_KEY, TYPED_KEY)
    open_stock(ticker, THESIS_TAB)


def _render_holdings_without_thesis(holdings, latest):
    """Compact list of portfolio holdings that do not have a saved thesis yet."""
    missing = [h for h in (holdings or []) if h["ticker"] not in latest]
    if not missing:
        return
    with st.container(border=True):
        st.markdown("**Holdings without a thesis**")
        st.caption("Pick any holding below to prefill the New thesis form.")
        for h in missing:
            t = h["ticker"]
            name = display_name(t)
            left, right = st.columns([3.5, 1.3], vertical_alignment="center")
            left.markdown(f"**{t}**" + (f" · :gray[{name}]" if name else ""))
            right.button(
                "Write thesis",
                key=f"missing_thesis_{t}",
                on_click=_prefill_for_thesis,
                args=(t,),
                width="stretch",
            )


def render_editor(current, latest):
    """Form for a new thesis (current is None) or a new version of an existing one."""
    demo = is_public_demo()

    def _draw_form():
        if demo and current is None and st.session_state.get(PAGE_KEY) != THESIS_PAGE:
            st.rerun(scope="app")

        # In public demo mode on New thesis, render the company picker inside the isolated
        # fragment (outside the st.form) so searching/switching ticker modes never flickers
        # the sidebar, while selecting an existing-thesis company offers a direct button.
        picked_ticker = None
        if current is None and demo:
            picked_ticker = _pick_ticker(latest)
            norm = normalise_ticker(picked_ticker)
            if norm and norm in latest:
                existing = latest[norm]
                name = display_name(norm)
                title = f"{norm} ({name})" if name and name != norm else norm
                rule_summary = (f"{len(existing['rules'])} rule{'s' if len(existing['rules']) != 1 else ''}"
                                if existing["rules"] else "Thesis saved · No rules yet")
                st.info(
                    f"**{title}** already has a saved thesis (v{existing['version']} · {rule_summary}). "
                    "Open it to view or edit your rationale instead of creating a duplicate."
                )
                st.button(
                    f"Open {norm} thesis",
                    key=f"open_existing_thesis_{norm}",
                    type="primary",
                    on_click=_open_existing_thesis,
                    args=(norm,),
                )
                return

        suffix = "new" if current is None else f"{current['ticker']}_{current['version']}"
        rules, version = thesis_ai.editor_seed(suffix, current["rules"] if current else [])
        text_key = f"thesis_text_{suffix}"
        if text_key not in st.session_state:
            st.session_state[text_key] = current["text"] if current else ""

        # Enter must not submit: it would press the first button, "Suggest rules from text"
        with st.form(f"thesis_form_{suffix}", enter_to_submit=False):
            if current is None:
                ticker = picked_ticker if demo else _pick_ticker(latest)
            else:
                ticker = current["ticker"]
                st.markdown(f"**{ticker}** · version {current['version']} · "
                            f"saved {when(current['created'])}")
            status = st.radio("Status", STATUSES, horizontal=True, format_func=str.capitalize,
                              index=STATUSES.index(current["status"]) if current else 0)
            text = st.text_area("Why did you buy, or why are you considering, this stock?",
                                key=text_key, height=120)
            ai_enabled = True
            provider_ready = True
            quota_caption = ""
            if demo:
                from config.demo_mode import is_ai_disabled
                from src.demo.consent import ensure_session_identity, has_ai_consent
                from src.demo.telemetry_store import get_quota_status
                from src.llm.client import gemini_key_present
                ai_enabled = has_ai_consent()
                provider_ready = gemini_key_present() and not is_ai_disabled()
                if ai_enabled and provider_ready:
                    from src.demo.demo_ui import sync_sidebar_quota
                    _, session_id = ensure_session_identity()
                    q = get_quota_status(session_id)
                    quota_caption = f" · AI quota: {q.session_remaining}/{q.session_limit} left"
                    sync_sidebar_quota()
            suggested = st.form_submit_button(
                "Suggest rules from text", icon=thesis_ai.AI_ICON,
                disabled=demo and (not ai_enabled or not provider_ready),
                help=("Enable AI features in the sidebar to suggest rules from text, or add rules manually below."
                      if demo and not ai_enabled else
                      "AI rule suggestions are currently unavailable. Add or edit rules manually below."
                      if demo and not provider_ready else
                      "Reads your text and proposes measurable rules below. "
                      "Nothing is saved until you press Save thesis. Write numbers as digits (20%, not twenty percent)."))
            if demo and not ai_enabled:
                st.caption("Enable AI features in the sidebar for rule suggestions, or edit rules manually below.")
            elif demo and not provider_ready:
                st.caption("AI rule suggestions are currently unavailable. You can still add and edit rules manually below.")
            elif demo and ai_enabled:
                st.caption(f"Write numeric conditions (e.g. 'revenue growth above 10% and ROE above 15%') "
                           f"and review every rule before saving{quota_caption}.")
            if demo:
                st.html('<div id="hiq-suggest-rules-anchor" style="height:1px;"></div>')
            st.markdown("**Rules** (conditions that should stay true)")
            st.caption("Percentages as plain numbers (15 means 15%). Leave empty for a text-only thesis.")
            render_rules_guide(METRIC_OPTION)
            table = st.data_editor(
                _editor_table(rules), num_rows="dynamic",
                hide_index=True, key=f"rules_{suffix}_{version}",
                column_config={
                    "Metric": st.column_config.SelectboxColumn(
                        "Metric", options=list(METRIC_OPTION.values()), width="medium"),
                    "Operator": st.column_config.SelectboxColumn(
                        "Operator", options=ALLOWED_OPERATORS, width="small"),
                    "Value": st.column_config.NumberColumn("Value", width="small"),
                })
            submitted = st.form_submit_button("Save thesis", type="primary")
        if demo:
            st.html('<div id="hiq-suggest-feedback-anchor" style="height:1px;"></div>')
        thesis_ai.render_messages(suffix)
        thesis_ai.render_clarification(suffix, text_key)
        if demo:
            thesis_ai.render_suggest_scroll_if_needed()
        if suggested or submitted:
            incomplete = _incomplete_row(table)
            if incomplete:
                st.error(incomplete + (NOT_SAVED if submitted else " Nothing was added."))
                return
        if suggested:
            thesis_ai.suggest(suffix, text, ticker, _rules_from_editor(table))
            st.rerun(scope="fragment") if demo else st.rerun()
        if submitted:
            draft = {"ticker": ticker, "status": status, "text": text,
                     "rules": _rules_from_editor(table)}
            _save(draft, current, latest)

    if demo and current is None:
        @st.fragment
        def _editor_fragment():
            _draw_form()
        _editor_fragment()
    else:
        _draw_form()


# --- clear and reset ----------------------------------------------------------

def _clear():
    if clear_theses():
        _flash(("success", "All theses cleared."))
    else:
        _flash(("error", "The theses could not be cleared."))
    st.session_state[CONFIRM_KEY] = False


def _reset():
    if reset_theses_to_demo():
        _flash(("success", "Theses replaced with the demo theses."))
    else:
        _flash(("error", "The demo theses could not be restored."))
    st.session_state[CONFIRM_KEY] = False


def render_manage_theses():
    with st.expander("Manage theses"):
        st.checkbox("I confirm. This replaces all my saved theses and their versions.",
                    key=CONFIRM_KEY)
        confirmed = st.session_state.get(CONFIRM_KEY, False)
        col_clear, col_reset = st.columns(2)
        col_clear.button("Clear all theses", on_click=_clear, disabled=not confirmed)
        col_reset.button("Replace all theses with demo theses", on_click=_reset,
                         disabled=not confirmed)


def render_rule_check_tab(current, result):
    """Rule check tab: rule lines, past years, and on-demand Explain with AI.
    In public_demo mode, Explain with AI is available for BOTH breached AND passing
    (including Pass with missing data) theses, with clear notes for unmonitored/unavailable."""
    label_now = render_rule_check(current, result)
    render_past_years(current, result)
    if not is_public_demo():
        if label_now == RESULT_REVIEW:
            thesis_ai.render_explain(current, result)
        return
    if label_now in (RESULT_REVIEW, RESULT_PASS, RESULT_PARTIAL):
        from src.demo.consent import has_ai_consent
        if has_ai_consent():
            thesis_ai.render_explain(current, result)
    elif label_now in (RESULT_NOT_MONITORED, RESULT_UNAVAILABLE):
        thesis_ai.render_explain(current, result)


def render_lazy(tab, render, loading_text):
    """Runs render() only while the tab is open. A closed tab holds an empty placeholder of
    the same height, so the sections below it do not flash up when it opens."""
    if tab.open:
        render()
    else:
        with st.container(height=EVENTS_PLACEHOLDER_HEIGHT, border=False):
            st.caption(loading_text)


def render_thesis_page():
    st.html(SMOOTH_SCROLL)   # "Jump to all theses" and "Back to top" glide instead of jumping
    st.subheader("Investment theses", anchor=TOP_ANCHOR)
    # Fixed slots keep the page layout the same on every run, so Streamlit updates the
    # table in place instead of showing the previous run's table as a second copy.
    with st.empty().container():
        show_flash()
    records = load_theses()
    if records is None:
        st.error("Your saved theses could not be read. Use 'Replace all theses with demo "
                 "theses' below to restore them.")
        render_manage_theses()
        return
    latest = latest_by_ticker(records)
    holdings = load_portfolio()
    held = {h["ticker"] for h in holdings} if holdings is not None else None
    if is_public_demo():
        _render_holdings_without_thesis(holdings, latest)
    st.markdown("**New thesis**")
    st.caption(f"To change a thesis, open it from All theses. [Jump to all theses ↓]"
               f"(#{OVERVIEW_ANCHOR})")
    render_editor(None, latest)
    render_overview(latest, held)
    render_manage_theses()
    st.caption(f"[↑ Back to top](#{TOP_ANCHOR})")
