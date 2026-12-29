"""Product-first UI components for HoldingsIQ public edition (Phase 2D).

- Clean product-first presentation (no repetitive public-demo banners).
- Compact, mobile-optimized consent onboarding with progressive full disclosure.
- Responsive Portfolio cards at mobile widths (<=640px) preserving the desktop table.
- App-style sidebar active-navigation styling.
- Calm, honest financial data quality copy separating fallback-derived metrics
  (e.g. Operating Revenue) from truly missing figures.
"""
import streamlit as st

from config.demo_mode import (
    CONSENT_VERSION, DEMO_CREDITS, daily_ai_limit, is_ai_disabled, session_ai_limit)
from src.analysis.rule_checker import (
    BREACH, NOT_AVAILABLE, PASS, RESULT_NOT_MONITORED, RESULT_REVIEW,
    overall_result)
from src.demo.consent import (
    STATUS_PENDING, accept_ai_consent, consent_status,
    decline_ai_consent, has_ai_consent, live_edgar_active, live_yahoo_active,
    track_feature)
from src.demo.finbert_preview import (
    FINBERT_ATTRIBUTION, finbert_runtime_available, score_headlines_cpu)
from src.demo.fixtures import (
    breach_gap_sentence, demo_news_preview, python_breach_summary)
from src.llm.client import gemini_key_present
from src.llm.explain_breach import gap_text
from src.ui.navigation import THESIS_TAB, open_stock
from src.validation.thesis_rules import format_actual, format_rule, format_value

DEMO_RESPONSIVE_CSS = """
<style>
[data-testid="stAppViewContainer"], [data-testid="stMain"] {
    overflow-x: hidden;
}
[data-testid="stAppDeployButton"], .stAppDeployButton {
    display: none !important;
}
@media (min-width: 768px) {
    [data-testid="stMainBlockContainer"] {
        max-width: 960px !important;
    }
}
/* Keep sidebar visually stable during legitimate reruns (prevent dimming/blinking) */
section[data-testid="stSidebar"] [data-stale="true"] {
    opacity: 1 !important;
    transition: none !important;
}
/* Consistent vertical spacing & button dimensions across Portfolio / Stock / Thesis nav */
section[data-testid="stSidebar"] .st-key-hiq_nav_group [data-testid="stVerticalBlock"] {
    gap: 0.45rem !important;
}
section[data-testid="stSidebar"] .st-key-nav_portfolio button,
section[data-testid="stSidebar"] .st-key-nav_stock button,
section[data-testid="stSidebar"] .st-key-nav_thesis button {
    min-height: 2.45rem !important;
    padding-top: 0.4rem !important;
    padding-bottom: 0.4rem !important;
    margin: 0 !important;
}
/* Desktop portfolio table: hide mobile-only labels */
.hiq-m-label {
    display: none;
}
.hiq-m-pair {
    display: inline;
    font-size: 0.95rem;
}
.hiq-desktop-header-marker, .hiq-portfolio-table-marker,
.hiq-holding-row-marker, .hiq-watchlist-row-marker {
    display: none;
}
/* Mobile responsive layout (360px / 390px / 440px): compact cards within ~3 viewport heights */
@media (max-width: 640px) {
    [data-testid="stMainBlockContainer"] {
        padding-left: 0.65rem !important;
        padding-right: 0.65rem !important;
        padding-top: 3.1rem !important;
    }
    /* Hide stacked desktop header row on mobile */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-desktop-header-marker) {
        display: none !important;
    }
    /* Remove outer container double border & padding around portfolio/watchlist cards on mobile */
    [data-testid="stVerticalBlockBorderWrapper"]:has(.hiq-portfolio-table-marker),
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-portfolio-table-marker) {
        border: none !important;
        padding: 0 !important;
        background: transparent !important;
        gap: 0.4rem !important;
    }
    /* Compact per-holding card */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker),
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) {
        border: 1px solid rgba(49, 51, 63, 0.14);
        border-radius: 9px;
        padding: 0.45rem 0.6rem;
        margin-bottom: 0.1rem;
        background: rgba(248, 250, 252, 0.72);
        gap: 0 !important;
    }
    /* Hide zero-height marker containers inside cards so flexbox/grid adds no phantom gap */
    [data-testid="stElementContainer"]:has(> .stHtml .hiq-holding-row-marker),
    [data-testid="stElementContainer"]:has(> .stHtml .hiq-watchlist-row-marker),
    [data-testid="stElementContainer"]:has(> .stHtml .hiq-portfolio-table-marker) {
        display: none !important;
    }
    /* Holding card: 3-column compact CSS grid (Row 1: Stock; Row 2: Shares/Avg/Basis; Row 3: Badge + Button) */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] {
        display: grid !important;
        grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
        grid-template-rows: minmax(1.65rem, auto) auto auto !important;
        gap: 0.35rem 0.45rem !important;
        align-items: center !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        width: auto !important;
        min-width: 0 !important;
        height: auto !important;
        min-height: fit-content !important;
        flex: unset !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stColumn"] [data-testid="stVerticalBlock"],
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stColumn"] [data-testid="stVerticalBlock"] {
        height: auto !important;
        gap: 0 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) {
        grid-column: 1 / 4 !important;
        grid-row: 1 !important;
        padding-bottom: 0.2rem !important;
        border-bottom: 1px solid rgba(49, 51, 63, 0.08) !important;
        align-self: stretch !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2) {
        grid-column: 1 / 2 !important;
        grid-row: 2 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3) {
        grid-column: 2 / 3 !important;
        grid-row: 2 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(4) {
        grid-column: 3 / 4 !important;
        grid-row: 2 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(5) {
        grid-column: 1 / 3 !important;
        grid-row: 3 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(6) {
        grid-column: 3 / 4 !important;
        grid-row: 3 !important;
    }
    /* Watchlist card: 3-column compact CSS grid (Row 1: Stock; Row 2: Status + Badge + Button) */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] {
        display: grid !important;
        grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
        grid-template-rows: minmax(1.65rem, auto) auto !important;
        gap: 0.35rem 0.45rem !important;
        align-items: center !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        width: auto !important;
        min-width: 0 !important;
        height: auto !important;
        min-height: fit-content !important;
        flex: unset !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(1) {
        grid-column: 1 / 4 !important;
        grid-row: 1 !important;
        padding-bottom: 0.2rem !important;
        border-bottom: 1px solid rgba(49, 51, 63, 0.08) !important;
        align-self: stretch !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(2) {
        grid-column: 1 / 2 !important;
        grid-row: 2 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(3) {
        grid-column: 2 / 3 !important;
        grid-row: 2 !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:nth-child(4) {
        grid-column: 3 / 4 !important;
        grid-row: 2 !important;
    }
    /* Tighten paragraph margins & button size inside mobile cards */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) p,
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) p {
        margin-bottom: 0 !important;
        line-height: 1.25 !important;
        font-size: 0.9rem !important;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-holding-row-marker) button,
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .hiq-watchlist-row-marker) button {
        min-height: 2rem !important;
        height: 2rem !important;
        padding: 0.15rem 0.5rem !important;
        font-size: 0.82rem !important;
    }
    /* Paired label + value cells stacked tightly in 3-col strip */
    .hiq-m-pair {
        display: flex;
        flex-direction: column;
        gap: 0.04rem;
        padding: 0.05rem 0;
        line-height: 1.2;
    }
    .hiq-m-label {
        display: block;
        color: #5f6368;
        font-size: 0.72rem;
    }
    .hiq-m-val {
        display: block;
        font-weight: 600;
        font-size: 0.84rem;
        color: inherit;
    }
}
</style>
"""

_SIDEBAR_QUOTA_SLOT_KEY = "_hiq_sidebar_quota_slot"


def sidebar_quota_markdown(session_id):
    """Authoritative sidebar AI status + quota markdown backed by telemetry_store."""
    from src.demo.telemetry_store import get_quota_status
    if is_ai_disabled():
        return (
            ":orange-badge[AI paused]  \n"
            ":gray[AI assistance is temporarily paused. Market data and rule checks remain active.]"
        )
    if gemini_key_present():
        quota = get_quota_status(session_id)
        return (
            f":blue-badge[AI ready]  \n"
            f":gray[Quota: {quota.session_used}/{quota.session_limit} used "
            f"({quota.session_remaining} left)]"
        )
    return (
        ":orange-badge[AI unavailable]  \n"
        ":gray[AI service is unavailable right now.]"
    )


def render_sidebar_quota(slot, session_id):
    """Render sidebar AI quota into a persistent empty() placeholder and remember it for
    in-place fragment synchronization (zero full-app flicker)."""
    st.session_state[_SIDEBAR_QUOTA_SLOT_KEY] = slot
    slot.markdown(sidebar_quota_markdown(session_id))


def sync_sidebar_quota():
    """Update the sidebar quota placeholder in place right after a completed AI request."""
    slot = st.session_state.get(_SIDEBAR_QUOTA_SLOT_KEY)
    if slot is None or not has_ai_consent():
        return
    try:
        from src.demo.consent import ensure_session_identity
        _, session_id = ensure_session_identity()
        slot.markdown(sidebar_quota_markdown(session_id))
    except Exception:
        pass


def render_demo_banner():
    """Inject responsive CSS, app-style sidebar styling, and mobile card rules (no noisy
    top demo banner)."""
    st.html(DEMO_RESPONSIVE_CSS)


def render_onboarding_card():
    """Compact, mobile-friendly onboarding & revocable AI consent choice.

    Zero external AI calls occur before the visitor explicitly clicks 'Accept & continue'.
    Full versioned disclosure is immediately accessible inside the card.
    """
    if consent_status() != STATUS_PENDING:
        return
    if is_ai_disabled():
        status_note = " AI assistance is currently paused; live data and rule checks remain active."
    elif not gemini_key_present():
        status_note = " AI assistance is currently unavailable; rule checks and manual editing remain active."
    else:
        status_note = ""

    with st.container(border=True):
        st.markdown("**Choose your HoldingsIQ experience**")
        st.markdown(
            "- **Thesis to rules:** Turn plain-English reasoning into measurable financial rules.\n"
            "- **Live monitoring:** Track rules against real financials, filings, and news.\n"
            "- **AI explanations:** Optional grounded summaries for passing or breached theses."
        )
        st.caption(
            f"Optional AI (Google Gemini) sends only your submitted thesis, ticker, and computed "
            f"figures. Intended for adult evaluators (18+) · {session_ai_limit()} requests/session "
            f"· revocable anytime in the sidebar. Live market data works either way.{status_note}"
        )
        col_accept, col_decline = st.columns(2)
        col_accept.button(
            "Accept & continue",
            key="demo_consent_accept",
            type="primary",
            width="stretch",
            on_click=accept_ai_consent,
            kwargs={"adult_ack": True, "disclosure_ack": True},
        )
        col_decline.button(
            "Continue without AI",
            key="demo_consent_decline",
            width="stretch",
            on_click=decline_ai_consent,
        )
        with st.expander(f"Full data disclosure & limits (v{CONSENT_VERSION})"):
            st.caption(
                f"**Version {CONSENT_VERSION}:** Accepting enables server-side Google Gemini "
                "calls (no API key or account signup required) and sends only the thesis text "
                "you submit, the selected ticker/status, computed financial rule figures, and "
                "recent public news headlines (when available for explanation context). "
                "Automated headline sentiment runs locally on public headlines only and is "
                "independent of Gemini consent — declining or withdrawing Gemini consent never "
                "sends your thesis data externally. Limits: "
                f"{session_ai_limit()} AI requests per session ({daily_ai_limit()} per UTC day "
                "globally). Intended for adult (18+) evaluators. Session-scoped and revocable "
                "anytime in the sidebar."
            )


def render_demo_footer():
    """Single clean product footer crediting both developers with truthful session notice."""
    st.markdown(
        f"---\n{DEMO_CREDITS}  \n"
        ":gray[Session-only workspace — portfolio and thesis changes reset on reload.]"
    )


def friendly_metric_note(note):
    """Calm, accurate user-facing wording for fallback-derived financial metrics."""
    if not note:
        return None
    text = str(note).strip()
    low = text.lower()
    if "operating revenue" in low:
        return "Based on Operating Revenue"
    if "total debt" in low:
        return "Based on Total Debt (may include leases)"
    if "ordinary shares" in low or "net income" in low:
        return "Derived from net income and shares"
    return text


def _clean_rule_line(row):
    """Concise rule line separating metric pass/breach from fallback provenance notes."""
    rule = format_rule({"metric": row["metric"], "operator": row["operator"],
                        "value": row["target"]})
    if row["status"] == NOT_AVAILABLE:
        return f"{rule}: unavailable"
    return f"{rule}: now {format_actual(row['metric'], row['actual'])} ({row['status']})"


def _pass_margin_sentence(row):
    """Concise confirmation when a rule passes."""
    if row.get("status") != PASS or row.get("actual") is None or row.get("target") is None:
        return None
    actual_txt = format_actual(row["metric"], row["actual"])
    target_txt = format_value(row["metric"], row["target"])
    label = format_rule({"metric": row["metric"], "operator": row["operator"],
                         "value": row["target"]})
    gap = gap_text(row)
    diff = row["actual"] - row["target"]
    if abs(diff) < 1e-12:
        return f"{actual_txt} matches the {target_txt} threshold ({label})."
    direction = "above" if diff > 0 else "below"
    return f"{actual_txt} is {gap} {direction} the {target_txt} threshold ({label})."


def render_demo_rule_check(record, result, colours, status_colours):
    """Rule check tab preserving the coherent saved-thesis workflow with clean copy."""
    table, data = result
    label = overall_result(table)
    shown_label = "Thesis saved · No rules yet" if label == RESULT_NOT_MONITORED else label

    st.markdown(f"**Result:** :{colours[label]}-badge[{shown_label}]")
    st.caption(f"Checking saved thesis v{record['version']}.")

    fallback_notes = []
    with st.container(border=True):
        st.markdown(f"**Thesis (v{record['version']})**  \n{record['text']}")

        if label == RESULT_NOT_MONITORED:
            st.caption("This thesis is saved as text only with no automated rules yet. "
                       "Open the Thesis tab to add measurable rules.")
        elif table is None:
            if live_yahoo_active() or live_edgar_active():
                st.warning(
                    f"Annual financial figures are not yet available for {record['ticker']} "
                    "(recent listings may not have published full annual statements yet)."
                )
            else:
                st.warning(
                    f"Financial figures for {record['ticker']} are unavailable in offline mode. "
                    "Enable Live market data in the sidebar to evaluate rules."
                )
        else:
            for row in table:
                colour = status_colours[row["status"]]
                note = row.get("note")
                short_note = friendly_metric_note(note) if row["status"] != NOT_AVAILABLE else None
                suffix = f" · :gray[{short_note}]" if short_note else ""
                if short_note and note:
                    fallback_notes.append((row["metric"], short_note, note))
                st.markdown(f"- :{colour}[**{_clean_rule_line(row)}**]{suffix}")
                if row["status"] == BREACH:
                    sentence = breach_gap_sentence(row)
                    if sentence:
                        st.error(sentence)
                elif row["status"] == PASS:
                    sentence = _pass_margin_sentence(row)
                    if sentence:
                        st.success(sentence)
                elif row["status"] == NOT_AVAILABLE:
                    st.warning(
                        f"{format_rule({'metric': row['metric'], 'operator': row['operator'], 'value': row['target']})}: "
                        f"no reported figure available ({note or 'missing from filings'}), "
                        "so this thesis cannot receive a clean Pass."
                    )
            st.caption(
                f"FY ending {data['fiscal_year_end']} · {data['source']} · "
                f"updated {data['as_of'][:16].replace('T', ' ')} UTC"
            )
            if fallback_notes:
                with st.expander("Data quality notes"):
                    seen = set()
                    for _, short, raw in fallback_notes:
                        if short in seen:
                            continue
                        seen.add(short)
                        if "Operating Revenue" in short:
                            st.caption(
                                "**Operating Revenue:** Yahoo Finance does not separately report "
                                "Total Revenue for this issuer, so HoldingsIQ derives revenue "
                                "metrics from Operating Revenue. Operating Revenue can differ "
                                "materially from Total Revenue when non-operating revenue is "
                                "significant. Truly missing metrics are shown as `n/a`."
                            )
                        else:
                            st.caption(f"**{short}:** {raw}")

    btn_label = ("Edit thesis or add rules" if label == RESULT_NOT_MONITORED
                 else "Edit thesis & rules")
    st.button(
        btn_label,
        key=f"edit_thesis_from_rules_{record['ticker']}",
        on_click=open_stock,
        args=(record["ticker"], THESIS_TAB),
        help="Opens the Thesis tab so you can update your reasoning and rules together "
             "as a new saved version.",
    )

    if label == RESULT_REVIEW and not has_ai_consent():
        render_demo_breach_explanation(record, table, data)

    return label


def render_demo_breach_explanation(record, table, data):
    """Rule-based breach summary shown when AI consent has not been accepted."""
    summary = python_breach_summary(record, table, data)
    if summary is None:
        return
    with st.container(border=True):
        st.markdown(f"**Why {record['ticker']} needs review** :gray-badge[Rule-based summary]")
        st.markdown(f"**What changed**  \n{summary['what_changed']}")
        st.markdown(f"**Why it matters for your thesis**  \n{summary['why_it_matters']}")
        st.markdown(f"**What to look at next**  \n{summary['look_next']}")
        st.caption(
            "Built directly from your saved rules and reported figures. "
            "Enable AI features in the sidebar for AI-written explanations."
        )


def render_demo_news_preview(ticker):
    """Legacy helper retained for unit-test compatibility; live public News tab uses news_tab.py."""
    st.markdown(f"#### News & sentiment · {ticker}")
    finbert_ready = finbert_runtime_available()
    st.info(
        "Live company and industry news feeds (Finnhub, Marketaux) are disabled in this preview. "
        f"{FINBERT_ATTRIBUTION}"
    )
    articles = demo_news_preview(ticker)
    if finbert_ready:
        custom_headline = st.text_input(
            "Test a fictional headline",
            placeholder="e.g. Sample Grid Corp. raises full-year margin guidance on backlog growth",
            key=f"demo_finbert_input_{ticker}",
        )
        if st.button("Analyze headlines", key=f"demo_finbert_btn_{ticker}"):
            titles = [a["title"] for a in articles]
            if custom_headline.strip():
                titles = [custom_headline.strip()] + titles
            with st.spinner("Analyzing headline sentiment..."):
                scored, latency_ms = score_headlines_cpu(titles)
            if scored is None:
                st.warning("Sentiment analysis could not run right now.")
            else:
                st.session_state[f"_demo_finbert_scored_{ticker}"] = (scored, latency_ms)
                track_feature("finbert_scored", {"count": len(scored), "latency_ms": latency_ms})
        live_result = st.session_state.get(f"_demo_finbert_scored_{ticker}")
        if live_result:
            scored_rows, latency_ms = live_result
            st.success(f"Analyzed {len(scored_rows)} headline(s) in {latency_ms} ms.")
            for row in scored_rows:
                label = row["label"].capitalize()
                colour = {"Positive": "green", "Negative": "red"}.get(label, "gray")
                with st.container(border=True):
                    st.markdown(f"**{row['title']}**")
                    st.markdown(f":{colour}-badge[Sentiment · {label} {row['score']:+.2f}]")
            return
    for article in articles:
        sent = article.get("sentiment") or {}
        label = str(sent.get("label", "neutral")).capitalize()
        score = sent.get("score", 0.0)
        colour = {"Positive": "green", "Negative": "red"}.get(label, "gray")
        with st.container(border=True):
            st.markdown(f"**{article['title']}**")
            st.markdown(
                f":gray[{article['source']} · {article['published'][:10]}] "
                f":{colour}-badge[Mock example · {label} {score:+.2f}]"
            )
            st.caption(article["summary"])
