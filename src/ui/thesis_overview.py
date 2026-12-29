"""All theses table on the Thesis page: one row per thesis with its rule check result,
alerts and next event (CONTRACT sections 10 to 12). Each row has a button in the LEFTMOST
PINNED column (Review for a thesis that needs review, Open / Open thesis for the others) so
visitors can open any thesis without scrolling horizontally.

In public_demo mode:
- Cached/previous values render immediately before fetching any uncached tickers.
- Uncached fundamentals, corporate actions, and SEC filings load in bounded concurrent
  batches under a single compact progress indicator, updating cleanly once without table
  flicker or permanent Loading states.
- All columns are preserved with clear visual hierarchy between Review and Open actions
  and readable status indicators.
"""
import pandas as pd
import streamlit as st

from config.demo_mode import is_public_demo
from src.analysis.alerts import (
    alert_text, earnings_soon, earnings_when, filing_text, important_filings)
from src.analysis.event_calcs import today_utc
from src.analysis.rule_checker import (
    RESULT_NOT_MONITORED, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW, RESULT_UNAVAILABLE)
from src.data_sources.company_list import display_name
from src.ui.events_panel import (
    LAST_NEXT_KEY, load_all, needs_fetch as events_needs_fetch, next_event_text)
from src.ui.navigation import RULE_TAB, THESIS_TAB, open_stock
from src.ui.results_pages import (
    broken_rules, check_all, needs_fetch as rules_needs_fetch, render_alerts,
    render_refresh_row, result_label)
from src.ui.thesis_help import position
from src.ui.thesis_history import rules_text, when

LAST_RESULTS_KEY = "last_rule_results"   # shown greyed out while rules are re-checked
LAST_ALERTS_KEY = "last_alerts"
LAST_BROKEN_KEY = "last_broken_rules"
ANCHOR = "all-theses"
GREY = "color: #9aa0a6"
RESULT_WIDTH = 160   # px: "Pass with missing data" stays readable next to the Company column
CLICK_KEY = "all_theses_open"      # the clicked row of the button column
ACTION = "Action"                  # name of the button column (no header is shown)

_RESULT_STYLES = {
    RESULT_REVIEW: "color: #c5221f; font-weight: 600",
    RESULT_PASS: "color: #137333; font-weight: 600",
    RESULT_PARTIAL: "color: #b06000; font-weight: 600",
    "Thesis saved · No rules yet": "color: #5f6368",
    RESULT_NOT_MONITORED: "color: #5f6368",
    RESULT_UNAVAILABLE: "color: #5f6368",
}


def open_clicked(tickers, text_only=()):
    """Callback of the leftmost pinned button column: opens the clicked row's stock on
    Stock -> Thesis for text-only theses (exposing the saved rationale directly), or
    Rule check otherwise."""
    click = st.session_state.get(CLICK_KEY)
    if click is not None:
        ticker = tickers[click["row"]]
        tab = THESIS_TAB if (is_public_demo() and ticker in text_only) else RULE_TAB
        open_stock(ticker, tab)


def action_label(result):
    if result == RESULT_REVIEW:
        return "\u00A0⚠ Review\u00A0" if is_public_demo() else "Review"
    if is_public_demo() and result == RESULT_NOT_MONITORED:
        return "Open thesis"
    return "\u00A0\u00A0\u00A0Open\u00A0\u00A0\u00A0" if is_public_demo() else "Open"


def _display_result(label):
    if is_public_demo() and label == RESULT_NOT_MONITORED:
        return "Thesis saved · No rules yet"
    return label


def render_event_alerts(actions, filings, labels, today):
    """Boxes above the table: earnings within 30 days, important filings in the last 30."""
    soon = {t: earnings_soon(a, today) for t, a in actions.items()}
    soon = {t: s for t, s in soon.items() if s}
    if soon:
        lines = [f"- **{t}** {earnings_when(s, today)}"
                 + (" (also needs review)" if labels.get(t) == RESULT_REVIEW else "")
                 for t, s in sorted(soon.items(), key=lambda item: item[1]["date"])]
        st.warning("**Earnings coming up.** Review your thesis before the results:\n"
                   + "\n".join(lines))
    found = {t: important_filings(f, today) for t, f in filings.items()}
    found = {t: f for t, f in found.items() if f}
    if found:
        lines = [f"- **{t}**: " + ", ".join(filing_text(f, today) for f in rows)
                 for t, rows in found.items()]
        st.info("**Recent SEC filings that can change a thesis.** The documents are in each "
                "thesis's Events tab:\n" + "\n".join(lines))


def _style_row(row, done, demo):
    styles = []
    is_review = row["Result"] == RESULT_REVIEW
    for column in row.index:
        if column in done and row["Ticker"] not in done[column]:
            styles.append(GREY)
            continue
        cell_parts = []
        if demo and is_review:
            cell_parts.append("background-color: rgba(217, 48, 37, 0.06)")
        if demo and column == "Result":
            res_style = _RESULT_STYLES.get(row["Result"])
            if res_style:
                cell_parts.append(res_style)
        elif demo and column == "Ticker":
            cell_parts.append("font-weight: 600")
        elif demo and column == "Alerts" and row["Alerts"]:
            cell_parts.append("color: #174ea6; font-weight: 500")
        styles.append("; ".join(cell_parts))
    return styles


def render_overview(latest, held):
    st.subheader("All theses", anchor=ANCHOR)
    if not latest:
        st.info("You have no theses yet. Write one with New thesis above.")
        return
    alert_slot, event_alert_slot, bar_slot, table_slot = (
        st.empty(), st.empty(), st.empty(), st.empty()
    )
    previous = st.session_state.get(LAST_RESULTS_KEY, {})
    previous_events = st.session_state.get(LAST_NEXT_KEY, {})
    previous_alerts = st.session_state.get(LAST_ALERTS_KEY, {})
    previous_broken = st.session_state.get(LAST_BROKEN_KEY, {})
    with alert_slot.container():   # previous alerts stay up while rules are re-checked
        render_alerts({t: label for t, label in previous.items() if t in latest},
                      previous_broken)
    checks, actions, filings = {}, {}, {}
    today = today_utc()
    demo = is_public_demo()

    def draw(_=None, final=False):
        """final: the last drawing, the only one with working buttons (a widget can be drawn
        once per run). Earlier drawings show the same leftmost pinned column as grey text."""
        results = {t: (result_label(checks[t]) if t in checks else previous.get(t, "Checking..."))
                   for t in latest}
        text_only = {t for t, r in latest.items() if not r["rules"]}
        rows = [{ACTION: action_label(results[ticker]), "Ticker": ticker,
                 "Company": display_name(ticker) or "",
                 "Result": _display_result(results[ticker]),
                 "Next event": (next_event_text(actions[ticker]) if ticker in actions
                                else previous_events.get(ticker, "Loading...")),
                 "Position": position(r, held), "Rules": rules_text(r["rules"]),
                 "Alerts": (alert_text(actions.get(ticker), filings.get(ticker), today)
                            if ticker in filings else previous_alerts.get(ticker, "")),
                 "Updated": f"v{r['version']} · {when(r['created'])}"}
                for ticker, r in latest.items()]
        done = {"Result": checks, "Alerts": filings, "Next event": actions,
                ACTION: checks if final else {}}
        table = pd.DataFrame(rows).style.apply(lambda row: _style_row(row, done, demo), axis=1)
        action = (st.column_config.ButtonColumn(
                      " ", key=CLICK_KEY, on_click=open_clicked,
                      args=(list(latest), text_only),
                      pinned=True, width=124 if demo else None,
                      help="Open this thesis on the Stock page (needs-review rows open Rule "
                           "check; text-only rows open Thesis).")
                  if final else st.column_config.TextColumn(
                      " ", pinned=True, width=124 if demo else None))
        col_cfg = {
            ACTION: action,
            "Ticker": st.column_config.TextColumn(width=76 if demo else None),
            "Company": st.column_config.TextColumn(width=185 if demo else "medium"),
            "Result": st.column_config.TextColumn(
                width=225 if demo else RESULT_WIDTH
            ),
            "Next event": st.column_config.TextColumn(width=275 if demo else "medium"),
            "Position": st.column_config.TextColumn(width="medium"),
            "Alerts": st.column_config.TextColumn(width=245 if demo else "medium"),
            "Updated": st.column_config.TextColumn(width=145 if demo else None),
        }
        kwargs = {"hide_index": True, "column_config": col_cfg, "width": "stretch"}
        if demo:
            kwargs["row_height"] = 40
        table_slot.dataframe(table, **kwargs)

    tickers = list(latest)
    if demo:
        needs_any = (
            any(rules_needs_fetch(r) for r in latest.values())
            or any(events_needs_fetch("actions", t) for t in tickers)
            or any(events_needs_fetch("filings", t) for t in tickers)
        )
        if needs_any:
            # Show saved rows / cached values immediately while the single concurrent refresh runs
            draw(final=False)
        checks.update(check_all(latest, bar_slot, on_progress=None))
        labels = {t: result_label(r) for t, r in checks.items()}
        st.session_state[LAST_RESULTS_KEY] = labels
        broken = broken_rules(checks)
        st.session_state[LAST_BROKEN_KEY] = broken
        if labels != previous or broken != previous_broken:
            with alert_slot.container():
                render_alerts(labels, broken)
        actions.update(load_all("actions", tickers, bar_slot, on_progress=None))
        st.session_state[LAST_NEXT_KEY] = {t: next_event_text(a) for t, a in actions.items()}
        filings.update(load_all("filings", tickers, bar_slot, on_progress=None))
        st.session_state[LAST_ALERTS_KEY] = {t: alert_text(actions.get(t), filings.get(t), today)
                                             for t in tickers}
        bar_slot.empty()
        draw(final=True)
    else:
        checks.update(check_all(latest, bar_slot, on_progress=lambda r: (checks.update(r), draw())))
        labels = {t: result_label(r) for t, r in checks.items()}
        st.session_state[LAST_RESULTS_KEY] = labels
        broken = broken_rules(checks)
        st.session_state[LAST_BROKEN_KEY] = broken
        if labels != previous or broken != previous_broken:   # redraw only on change: no flicker
            with alert_slot.container():
                render_alerts(labels, broken)
        actions.update(load_all("actions", tickers, bar_slot,
                                on_progress=lambda r: (actions.update(r), draw())))
        st.session_state[LAST_NEXT_KEY] = {t: next_event_text(a) for t, a in actions.items()}
        filings.update(load_all("filings", tickers, bar_slot,
                                on_progress=lambda r: (filings.update(r), draw())))
        st.session_state[LAST_ALERTS_KEY] = {t: alert_text(actions.get(t), filings.get(t), today)
                                             for t in tickers}
        draw(final=True)

    with event_alert_slot.container():
        render_event_alerts(actions, filings, labels, today)
    if demo:
        with st.expander("About this table"):
            st.caption(
                "Buttons stay pinned on the left so you can open any thesis without scrolling "
                "horizontally. **Alerts** highlight earnings in the next 30 days and notable SEC "
                "filings from the last 30 days. **Next event** shows the nearest earnings or "
                "dividend date. **Position** compares your thesis status with your portfolio."
            )
    else:
        st.caption("Review or Open opens the stock on the Stock page. Buttons stay pinned on the "
                   "left so you can open any thesis without scrolling horizontally. Alerts: "
                   "earnings in the next 30 days, and SEC filings of the last 30 days that can "
                   "change a thesis (e.g. a private share sale, new debt, a late report). Next "
                   "event is the nearest earnings or dividend date. Position compares the status "
                   "you chose with your portfolio.")
    render_refresh_row(key="all_theses_refresh", tickers=tickers)
