"""HoldingsIQ - entry point. Start with: streamlit run app.py"""
import logging

import streamlit as st

from config.demo_mode import (
    DEMO_CREDITS, DemoConfigError, is_ai_disabled, is_live_market_data_enabled,
    is_public_demo, validate_demo_config)
from config.news import FINBERT_LICENSE, FINBERT_MODEL, FINBERT_REVISION
from src.data_sources.edgar_public import edgar_public_ready
from src.demo.consent import (
    DATA_EDGAR, DATA_LIVE, DATA_SYNTHETIC, STATUS_PENDING, consent_status,
    ensure_session_identity, has_ai_consent, selected_data_source,
    set_data_source, withdraw_ai_consent)
from src.demo.demo_ui import (
    render_demo_banner, render_demo_footer, render_onboarding_card, render_sidebar_quota)
from src.demo.fixtures import validate_fixtures
from src.demo.session_state import DEMO_INITIALIZED_KEY, reset_demo_session
from src.demo.telemetry_store import get_quota_status
from src.llm.client import gemini_key_present
from src.storage.portfolio_store import initialize_portfolio
from src.storage.thesis_store import initialize_theses
from src.ui import sidebar_alerts
from src.ui.input_pages import render_portfolio_page
from src.ui.navigation import (
    MOBILE_CLOSE_KEY, PAGE_KEY, PORTFOLIO_PAGE, STOCK_PAGE, THESIS_PAGE,
    apply_requested_page, navigate_to)
from src.ui.stock_page import render_stock_page
from src.ui.thesis_pages import render_thesis_page

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

PAGES = {PORTFOLIO_PAGE: render_portfolio_page, STOCK_PAGE: render_stock_page,
         THESIS_PAGE: render_thesis_page}
NAV_ICONS = {
    PORTFOLIO_PAGE: ":material/pie_chart:",
    STOCK_PAGE: ":material/show_chart:",
    THESIS_PAGE: ":material/description:",
}
_LAST_CLOSED_SEQ_KEY = "_mobile_sidebar_closed_seq"


def _init_demo_landing():
    """Land on the original Portfolio page on a fresh public-demo session (matching ed3dac5)."""
    if not st.session_state.get(DEMO_INITIALIZED_KEY):
        st.session_state.setdefault(PAGE_KEY, PORTFOLIO_PAGE)
        st.session_state[DEMO_INITIALIZED_KEY] = True


def _inject_pwa_head_and_mobile_closer():
    """Inject standards-compliant PWA manifest/meta links into document <head> and, when a
    navigation action occurred on a mobile viewport (<=768px), collapse the sidebar overlay
    without affecting desktop viewports."""
    seq = int(st.session_state.get(MOBILE_CLOSE_KEY, 0))
    last_seq = int(st.session_state.get(_LAST_CLOSED_SEQ_KEY, 0))
    should_close = seq > last_seq
    if should_close:
        st.session_state[_LAST_CLOSED_SEQ_KEY] = seq
    close_flag = "true" if should_close else "false"
    st.html(
        f"""
        <script data-hiq-seq="{seq}">
        (function() {{
            try {{
                var doc = document;
                var head = doc.head;
                if (head && !doc.querySelector('link[rel="manifest"]')) {{
                    var addLink = function(rel, href, sizes) {{
                        var el = doc.createElement('link');
                        el.rel = rel;
                        el.href = href;
                        if (sizes) el.sizes = sizes;
                        head.appendChild(el);
                    }};
                    var addMeta = function(name, content) {{
                        if (doc.querySelector('meta[name="' + name + '"]')) return;
                        var el = doc.createElement('meta');
                        el.name = name;
                        el.content = content;
                        head.appendChild(el);
                    }};
                    addLink('manifest', '/app/static/manifest.webmanifest');
                    addLink('apple-touch-icon', '/app/static/apple-touch-icon.png', '180x180');
                    addMeta('theme-color', '#0f4c81');
                    addMeta('apple-mobile-web-app-capable', 'yes');
                    addMeta('mobile-web-app-capable', 'yes');
                    addMeta('apple-mobile-web-app-title', 'HoldingsIQ');
                    addMeta('apple-mobile-web-app-status-bar-style', 'default');
                }}
                var closeMobileSidebar = function() {{
                    if (window.innerWidth > 768) return;
                    var btn = doc.querySelector('[data-testid="stSidebarCollapseButton"] button[aria-expanded="true"]')
                        || doc.querySelector('button[aria-label="Collapse sidebar"][aria-expanded="true"]')
                        || doc.querySelector('[data-testid="stSidebarHeader"] button[aria-expanded="true"]');
                    if (btn) btn.click();
                }};
                if (!window.__hiqMobileNavBound) {{
                    window.__hiqMobileNavBound = true;
                    doc.addEventListener('click', function(ev) {{
                        if (window.innerWidth > 768) return;
                        var t = ev.target && ev.target.closest ? ev.target.closest('section[data-testid="stSidebar"] button') : null;
                        if (!t) return;
                        if (t.closest('[data-testid="stSidebarHeader"]') || t.closest('[data-testid="stSidebarCollapseButton"]')) return;
                        var txt = (t.innerText || '').trim();
                        if (/^(Portfolio|Stock|Thesis|Review\\s)/i.test(txt)) {{
                            setTimeout(closeMobileSidebar, 140);
                            setTimeout(closeMobileSidebar, 360);
                        }}
                    }}, true);
                }}
                if ({close_flag} && window.innerWidth <= 768) {{
                    setTimeout(closeMobileSidebar, 60);
                    setTimeout(closeMobileSidebar, 220);
                }}
            }} catch (e) {{}}
        }})();
        </script>
        """,
        unsafe_allow_javascript=True,
    )


def _render_sidebar_about():
    """Progressive disclosure: data sources, cache policy, licensing & credits."""
    with st.sidebar.expander("About & data sources", icon=":material/info:"):
        st.markdown(
            f"{DEMO_CREDITS}\n\n"
            "**Data sources**\n"
            "- Prices, financials & events: Yahoo Finance & SEC EDGAR.\n"
            "- News & sentiment: Finnhub (company), Marketaux (industry), and "
            f"`{FINBERT_MODEL}` (rev `{FINBERT_REVISION[:8]}`, {FINBERT_LICENSE}, "
            "non-commercial).\n"
            "- Optional AI: Google Gemini (consent-gated, revocable).\n\n"
            "**Caching & privacy**\n"
            "- Market figures & events refresh every 1h; SEC filings every 6h.\n"
            "- Portfolio and thesis edits stay isolated to this browser session and reset on reload."
        )


def render_sidebar(demo=False):
    """App name, navigation, alerts slot, and compact controls."""
    if demo:
        _init_demo_landing()
    apply_requested_page()
    st.sidebar.title("HoldingsIQ")

    if demo:
        active_page = st.session_state.get(PAGE_KEY, PORTFOLIO_PAGE)
        if active_page not in PAGES:
            active_page = PORTFOLIO_PAGE
            st.session_state[PAGE_KEY] = active_page
        active_key = active_page.lower()
        # Highlight only the active nav button via Streamlit's deterministic key class
        # (zero extra marker DOM containers inside the nav stack -> pixel-uniform spacing).
        st.html(
            f"<style>"
            f"section[data-testid='stSidebar'] .st-key-nav_{active_key} button {{"
            f"background-color: rgba(15, 76, 129, 0.12) !important;"
            f"border-color: rgba(15, 76, 129, 0.35) !important;"
            f"color: #0f4c81 !important;"
            f"font-weight: 600 !important;"
            f"}}"
            f"</style>"
        )
        with st.sidebar.container(key="hiq_nav_group"):
            for name in PAGES:
                st.button(
                    name,
                    key=f"nav_{name.lower()}",
                    icon=NAV_ICONS[name],
                    width="stretch",
                    type="secondary",
                    on_click=navigate_to,
                    args=(name,),
                )
        page = active_page
    else:
        page = st.sidebar.radio("Navigation", list(PAGES), key=PAGE_KEY)

    st.sidebar.divider()
    alerts_slot = st.sidebar.empty()
    if sidebar_alerts.ready():
        sidebar_alerts.render_sidebar_alerts(alerts_slot, page)
    else:
        sidebar_alerts.render_waiting(alerts_slot)
    st.sidebar.divider()

    if demo:
        _, session_id = ensure_session_identity()
        if has_ai_consent():
            quota_slot = st.sidebar.empty()
            render_sidebar_quota(quota_slot, session_id)
            st.sidebar.button(
                "Withdraw AI consent", width="stretch",
                key="sidebar_withdraw_consent",
                on_click=withdraw_ai_consent,
                help="Revoke AI consent for this session (market data and rule checks stay active).",
            )
        elif consent_status() != STATUS_PENDING:
            st.sidebar.caption("AI features: off (rule-based mode).")
            if st.sidebar.button("Enable AI features…", width="stretch",
                                 key="sidebar_enable_ai"):
                st.session_state["_demo_consent_status"] = STATUS_PENDING
                st.rerun()

        if is_live_market_data_enabled():
            st.sidebar.divider()
            current_src = selected_data_source()
            live_on = st.sidebar.toggle(
                "Live market data",
                value=(current_src != DATA_SYNTHETIC),
                key="sidebar_live_toggle",
                help="Independent of AI consent. Turn off to browse without live fetches.",
            )
            st.sidebar.caption(
                "Yahoo Finance & SEC EDGAR" if live_on else "Offline mode (no live fetches)"
            )
            target_src = DATA_LIVE if live_on else DATA_SYNTHETIC
            if target_src != current_src:
                set_data_source(target_src)
                st.rerun()
        elif edgar_public_ready():
            st.sidebar.divider()
            current_src = selected_data_source()
            edgar_on = st.sidebar.toggle(
                "Live SEC EDGAR filings",
                value=(current_src == DATA_EDGAR),
                key="sidebar_edgar_toggle",
                help="Independent of AI consent.",
            )
            target_src = DATA_EDGAR if edgar_on else DATA_SYNTHETIC
            if target_src != current_src:
                set_data_source(target_src)
                st.rerun()

        st.sidebar.divider()
        st.sidebar.button(
            "Reset demo session", width="stretch",
            on_click=reset_demo_session, kwargs={"open_default": True},
            help="Restore the sample portfolio and theses for this browser session only.",
        )
        _render_sidebar_about()
        st.sidebar.caption("Session-only workspace (resets on reload).")
    else:
        st.sidebar.subheader("System status")
        st.sidebar.write("Storage: local JSON files")
        st.sidebar.write("Gemini API key: " + ("configured" if gemini_key_present() else "missing"))
    return page, alerts_slot


def main():
    st.set_page_config(page_title="HoldingsIQ", page_icon="static/icon-192.png")
    try:
        validate_demo_config()
        demo = is_public_demo()
        if demo:
            validate_fixtures()
    except DemoConfigError as exc:
        st.error(f"HoldingsIQ configuration error (fail-closed): {exc}")
        st.stop()
        return
    if not initialize_portfolio():
        st.error("HoldingsIQ could not prepare your portfolio file. "
                 "Check the terminal log for details.")
        st.stop()
    if not initialize_theses():
        st.error("HoldingsIQ could not prepare your theses file. "
                 "Check the terminal log for details.")
        st.stop()
    alerts_already_ready = sidebar_alerts.ready()
    page, alerts_slot = render_sidebar(demo=demo)
    if demo:
        render_demo_banner()
        _inject_pwa_head_and_mobile_closer()
    st.title("HoldingsIQ")
    st.caption("Stay invested. Stay informed.")
    if demo:
        render_onboarding_card()
    PAGES[page]()
    if not alerts_already_ready:
        sidebar_alerts.render_sidebar_alerts(alerts_slot, page)
    if demo:
        render_demo_footer()


if __name__ == "__main__":
    main()
