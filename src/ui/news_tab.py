"""News tab of the Stock page (Preetham Fernandes; CONTRACT section 13).

Company news (Finnhub) and industry news (Marketaux) for one holding, each article with its
source, date, clickable publisher link, and ProsusAI/finbert sentiment label & signed score,
plus an aggregate sentiment summary per scope.

In public_demo mode (Phase 2B):
- Restores the original Finnhub + Marketaux + CPU FinBERT pipeline without substituting
  fictional headlines or mock sentiment.
- Uses the shared read-only global market_cache (company news 1h, industry news 6h,
  FinBERT headline sentiment 24h keyed by normalized headline & pinned model revision) so
  concurrent sessions share public news without leaking private theses or touching disk.
- Respects independent feature flags (Finnhub, Marketaux, FinBERT) and offline market-data
  mode, displaying honest partial-service states with zero developer env-var copy.
- Operates independently of Gemini AI consent; never sends private user data externally.
"""
import re
from datetime import datetime, timezone

import streamlit as st

from config.demo_mode import is_finbert_enabled, is_public_demo
from config.news import (
    FINBERT_LICENSE, FINBERT_MODEL, FINBERT_REVISION, MAX_INDUSTRY_ARTICLES,
    MIN_SENTIMENT_ARTICLES, NEWS_LOOKBACK_DAYS)
from src.data_sources import market_cache
from src.data_sources.news import (
    ERR_QUOTA, ERR_TIMEOUT, finnhub_key_present, get_company_news, get_industry_news,
    last_news_error, marketaux_key_present)
from src.data_sources.sentiment import add_sentiment, is_model_loaded, sentiment_summary
from src.ui import live_cache
from src.ui.stock_chart import sector_for

COMPANY_SECONDS = 3600
INDUSTRY_SECONDS = 6 * 3600
BADGE_COLOURS = {"positive": "green", "negative": "red", "neutral": "gray"}
MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-!|$~<>:])")


@st.cache_data(ttl=COMPANY_SECONDS, show_spinner="Loading company news...")
def _cached_company(ticker):
    return live_cache.require_live(get_company_news(ticker))


@st.cache_data(ttl=INDUSTRY_SECONDS, show_spinner="Loading industry news...")
def _cached_industry(sector):
    return live_cache.require_live(get_industry_news(sector))


@st.cache_data(ttl=INDUSTRY_SECONDS, show_spinner="Reading the headlines with FinBERT "
               "(the first time this downloads the model)...")
def _cached_scores(articles):
    scored = add_sentiment(articles)
    if any(article["sentiment"] is None for article in scored):
        raise live_cache.NotLive(scored)   # not kept: scored again after 5 minutes
    return scored


def refresh():
    """Forget cached company news and failed fetches (Refresh now). Industry news is kept."""
    if not is_public_demo():
        _cached_company.clear()
    live_cache.forget()


def _literal(text):
    """Text from a news source, shown as written ($ would start a formula in Streamlit)."""
    return MARKDOWN_SPECIAL.sub(r"\\\1", str(text))


def _link(url):
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _when(iso_time):
    moment = datetime.fromisoformat(iso_time).astimezone(timezone.utc)
    return f"{moment.day} {moment:%b} {moment.year}, {moment:%H:%M} UTC"


def sentiment_badge(sentiment):
    """Badge text for one article: the label and the score with 2 decimals."""
    if not sentiment:
        return ":gray-badge[Not scored]"
    colour = BADGE_COLOURS.get(sentiment["label"], "gray")
    return f":{colour}-badge[{sentiment['label'].capitalize()} {sentiment['score']:+.2f}]"


def summary_text(summary):
    """The Sentiment summary of one scope in words."""
    if summary["score"] is None:
        return (f"Sentiment average: not enough scored headlines ({summary['count']}; "
                f"at least {MIN_SENTIMENT_ARTICLES} needed).")
    return (f"Sentiment average: **{summary['score']:+.2f}** from {summary['count']} "
            "headlines (-1 is negative, +1 is positive).")


def _scored(scope, news):
    articles = news["articles"]
    if not articles:
        return []
    if is_public_demo():
        return add_sentiment(articles)
    marker = f"score:{scope}:{news['key']}:{news['as_of']}"
    return live_cache.live_or_kept(marker, _cached_scores, articles) or articles


def _company_news(ticker):
    """Company News result (articles without scores) from the cache or a fetch, or None."""
    if is_public_demo():
        if not finnhub_key_present():
            return None
        return market_cache.get_or_fetch(
            "company_news", f"live:{ticker}", lambda _k, sym=ticker: get_company_news(sym)
        )
    return live_cache.live_or_kept(f"company:{ticker}", _cached_company, ticker)


def _industry_news(sector):
    """Industry News result (articles without scores) from the cache or a fetch, or None."""
    if is_public_demo():
        if not marketaux_key_present():
            return None
        return market_cache.get_or_fetch(
            "industry_news", f"live:{sector}", lambda _k, sec=sector: get_industry_news(sec)
        )
    return live_cache.live_or_kept(f"industry:{sector}", _cached_industry, sector)


def _with_scores(scope, news):
    return None if news is None else {**news, "articles": _scored(scope, news)}


def company_news_for(ticker):
    """Company News result with sentiment, from the same caches as the News tab, or None
    (no key, disabled, offline, failed fetch). Used by Explain with AI."""
    if not finnhub_key_present():
        return None
    return _with_scores("company", _company_news(ticker))


def industry_news_for(ticker):
    """Industry News result with sentiment for the sector of this ticker, from the same
    caches as the News tab, or None (no key, disabled, offline, no sector, failed fetch)."""
    sector = sector_for(ticker) if marketaux_key_present() else None
    return _with_scores("industry", _industry_news(sector["sector"])) if sector else None


def _render_articles(scope, news, empty_text):
    if news["data_mode"] == "fallback":
        st.warning("Live news could not be loaded, so these are the saved articles "
                   f"(newest from {_when(news['as_of'])}).")
    if not news["articles"]:
        st.caption(empty_text)
        return
    if is_public_demo() and is_finbert_enabled():
        spinner_text = (
            "Analyzing headline sentiment..."
            if is_model_loaded() else
            "Loading sentiment analysis model and scoring headlines (first load takes ~20–30s)..."
        )
        with st.spinner(spinner_text):
            articles = _scored(scope, news)
    else:
        articles = _scored(scope, news)
    st.markdown(summary_text(sentiment_summary(articles)))
    if is_public_demo() and any(a.get("sentiment") is None for a in articles):
        if is_finbert_enabled():
            st.caption("Headline sentiment analysis is currently unavailable; showing unscored "
                       "headlines.")
        else:
            st.caption("Headline sentiment analysis is not enabled on this deployment; showing "
                       "unscored headlines.")
    for article in articles:
        st.markdown(f"**[{_literal(article['title'])}]({_link(article['url'])})**  \n"
                    f":gray[{_literal(article['source'])} · {_when(article['published'])}] "
                    f"{sentiment_badge(article['sentiment'])}")


def _demo_provider_unavailable_note(provider_label, scope, enabled_flag):
    from src.demo.consent import DATA_SYNTHETIC, selected_data_source
    if selected_data_source() == DATA_SYNTHETIC:
        st.info(f"{provider_label} is unavailable while offline market-data mode is active.")
        return
    if not enabled_flag:
        st.info(f"{provider_label} is not enabled on this deployment.")
        return
    st.info(f"{provider_label} is not configured on this server right now.")


def _render_company(ticker):
    st.markdown(f"#### Company news · {ticker}")
    if is_public_demo():
        from config.demo_mode import is_finnhub_enabled
        if not finnhub_key_present():
            _demo_provider_unavailable_note("Company news (Finnhub)", "company",
                                            is_finnhub_enabled())
            return
        news = _company_news(ticker)
        if news is None:
            reason = last_news_error("company")
            if reason == ERR_QUOTA:
                st.warning("Company news reached its shared daily request limit. "
                           "Try again later.")
            elif reason == ERR_TIMEOUT:
                st.warning(f"Company news for {ticker} timed out. Use 'Refresh data' below "
                           "to try again.")
            else:
                st.warning(f"Could not load company news for {ticker} right now. "
                           "Use 'Refresh data' below to try again.")
            return
        _render_articles("company", news,
                         f"No relevant news about {ticker} in the last {NEWS_LOOKBACK_DAYS} days.")
        return

    if not finnhub_key_present():
        st.info("Company news needs a Finnhub API key. Add FINNHUB_API_KEY to the .env file.")
        return
    news = live_cache.live_or_kept(f"company:{ticker}", _cached_company, ticker)
    if news is None:
        st.warning(f"Could not load company news for {ticker} right now. "
                   "Try 'Refresh now' in a few minutes.")
        return
    _render_articles("company", news,
                     f"No relevant news about {ticker} in the last {NEWS_LOOKBACK_DAYS} days.")


def _render_industry(ticker):
    sector = sector_for(ticker)
    name = sector["sector"] if sector else None
    st.markdown(f"#### Industry news · {name}" if name else "#### Industry news")
    if is_public_demo():
        from config.demo_mode import is_marketaux_enabled
        if not marketaux_key_present():
            _demo_provider_unavailable_note("Industry news (Marketaux)", "industry",
                                            is_marketaux_enabled())
            return
        if name is None:
            st.caption(f"Industry news needs the sector of {ticker}, which could not be loaded.")
            return
        news = _industry_news(name)
        if news is None:
            reason = last_news_error("industry")
            if reason == ERR_QUOTA:
                st.warning("Industry news reached its shared daily request limit. "
                           "Try again later.")
            elif reason == ERR_TIMEOUT:
                st.warning(f"Industry news for {name} timed out. Try again in a few minutes.")
            else:
                st.warning(f"Could not load industry news for {name} right now. "
                           "Try again in a few minutes.")
            return
        _render_articles("industry", news, f"No {name} news was returned.")
        return

    if not marketaux_key_present():
        st.info("Industry news needs a Marketaux API key. Add MARKETAUX_API_KEY to the "
                ".env file.")
        return
    if name is None:
        st.caption(f"Industry news needs the sector of {ticker}, which could not be loaded.")
        return
    news = live_cache.live_or_kept(f"industry:{name}", _cached_industry, name)
    if news is None:
        st.warning(f"Could not load industry news for {name} right now. "
                   "Try again in a few minutes.")
        return
    _render_articles("industry", news, f"No {name} news was returned.")


def render_news_tab(ticker):
    """News tab for one holding. Nothing raises; every gap is a clear honest message."""
    _render_company(ticker)
    st.divider()
    _render_industry(ticker)
    if is_public_demo():
        st.caption(
            "Headlines from Finnhub & Marketaux · Automated sentiment by **Preetham Fernandes** "
            "(scores reflect the headline alone and do not create alerts)."
        )
        with st.expander("About news & sentiment methodology"):
            st.caption(
                f"News & FinBERT sentiment pipeline by **Preetham Fernandes**. "
                f"Company news from Finnhub (North American coverage); industry news from Marketaux "
                f"(up to {MAX_INDUSTRY_ARTICLES} articles per sector). "
                f"Headline sentiment uses `{FINBERT_MODEL}` (revision `{FINBERT_REVISION[:8]}`, "
                f"{FINBERT_LICENSE}) running locally for public headlines only — independent of "
                "Gemini AI consent and never sending private thesis data externally. Each score "
                "(-1 to +1) is a reading of the headline alone, not a fact about the company."
            )
        return
    st.caption(
        "Company news is from Finnhub, whose free plan covers North American companies. "
        f"Industry news is from Marketaux (at most {MAX_INDUSTRY_ARTICLES} articles on the free "
        f"plan) and is matched by sector only, so some articles may be loosely related to "
        f"{ticker}. Each score is FinBERT's reading of the headline alone, from -1 to +1: a "
        "reading of the headline, not a fact about the company. News does not create alerts.")
