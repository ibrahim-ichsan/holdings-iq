"""Moving between pages (CONTRACT section 13, navigation).

The page names, the session state keys that open a stock or a new thesis, and the button
callbacks that use them, in one place so the pages do not import each other for this.

Also tracks mobile sidebar auto-close requests so tapping any navigation link or alert
action (such as Review RIVN) from the mobile sidebar overlay closes the drawer cleanly
without affecting desktop sidebar behavior.
"""
import streamlit as st

PAGE_KEY = "page"                       # active page key
PENDING_PAGE_KEY = "pending_page"       # page to open on the next run (see request_page)
MOBILE_CLOSE_KEY = "_mobile_sidebar_close_seq"
PORTFOLIO_PAGE, STOCK_PAGE, THESIS_PAGE = "Portfolio", "Stock", "Thesis"

SELECTED_TICKER_KEY = "selected_ticker"  # the stock shown on the Stock page
STOCK_TAB_KEY = "stock_tab"              # the open tab on the Stock page
STOCK_TABS = ["Overview", "Thesis", "Rule check", "Events and filings", "News",
              "Thesis history"]
OVERVIEW_TAB, THESIS_TAB, RULE_TAB, EVENTS_TAB = STOCK_TABS[:4]

PREFILL_KEY = "thesis_prefill_ticker"    # ticker to fill in on the New thesis form


def request_mobile_sidebar_close():
    """Increment sequence counter so mobile viewports (<768px) close the sidebar overlay."""
    st.session_state[MOBILE_CLOSE_KEY] = int(st.session_state.get(MOBILE_CLOSE_KEY, 0)) + 1


def navigate_to(page):
    """Button callback for sidebar page navigation."""
    st.session_state[PAGE_KEY] = page
    request_mobile_sidebar_close()


def open_stock(ticker, tab=OVERVIEW_TAB):
    """Button callback: the Stock page with this ticker, on this tab."""
    st.session_state[PAGE_KEY] = STOCK_PAGE
    st.session_state[SELECTED_TICKER_KEY] = ticker
    st.session_state[STOCK_TAB_KEY] = tab
    request_mobile_sidebar_close()


def write_thesis(ticker):
    """Button callback: the Thesis page with this ticker filled in on New thesis."""
    st.session_state[PAGE_KEY] = THESIS_PAGE
    st.session_state[PREFILL_KEY] = ticker
    request_mobile_sidebar_close()


def request_page(page, ticker=None, tab=None):
    """Open a page on the next run, from code that runs after navigation is drawn."""
    st.session_state[PENDING_PAGE_KEY] = (page, ticker, tab)


def apply_requested_page():
    """Called by app.py before navigation is drawn."""
    request = st.session_state.pop(PENDING_PAGE_KEY, None)
    if request is None:
        return
    page, ticker, tab = request
    st.session_state[PAGE_KEY] = page
    if ticker is not None:
        st.session_state[SELECTED_TICKER_KEY] = ticker
    if tab is not None:
        st.session_state[STOCK_TAB_KEY] = tab
    request_mobile_sidebar_close()
