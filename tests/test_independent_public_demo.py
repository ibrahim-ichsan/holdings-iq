"""Independent audit regression suite (originally audited against 66ecabe, updated for Phase 1E
where owner-approved Yahoo Finance live market data is restored alongside SEC EDGAR and offline
mode remains explicitly selectable via HOLDINGSIQ_ENABLE_LIVE_DATA=0). All inputs are controlled
test fixtures with zero external API calls.
"""
from copy import deepcopy
import os
import pytest
from streamlit.testing.v1 import AppTest
from src.data_sources import edgar_public as edgar, market_cache
from src.data_sources.events import get_corporate_actions
from src.demo.session_state import clear_fallback_state
from src.ui import events_panel

APP = """
from src.ui.thesis_overview import render_overview
record = dict(ticker='AAPL', status='purchased', version=1, text='Sample', rules=[], created='2026-12-01T00:00:00+00:00')
render_overview({'AAPL': record}, {'AAPL'})
"""
FILING = {'ticker':'AAPL','filings':[{'date':'2026-12-27','form':'8-K','items':['2.03'],'labels':['New debt'], 'url':'https://www.sec.gov/'}], 'buyback':None}
ACTIONS = {'ticker':'AAPL','earnings':{'upcoming':{'date':'2027-01-03','confirmed':True}, 'history':[]},'dividend':None,'split':None}


@pytest.fixture(scope="module", autouse=True)
def _cleanup_after_module():
    yield
    os.environ.pop("HOLDINGSIQ_MODE", None)
    os.environ.pop("HOLDINGSIQ_PUBLIC_DEMO", None)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar.clear_edgar_public_cache()


@pytest.fixture
def public_demo(monkeypatch):
    monkeypatch.setenv('HOLDINGSIQ_MODE','public_demo')
    monkeypatch.delenv('HOLDINGSIQ_PUBLIC_DEMO', raising=False)
    monkeypatch.setenv('HOLDINGSIQ_ENABLE_LIVE_DATA', '0')
    monkeypatch.delenv('HOLDINGSIQ_ENABLE_EDGAR', raising=False)
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar.clear_edgar_public_cache()
    yield
    clear_fallback_state()
    market_cache.clear_market_cache()
    edgar.clear_edgar_public_cache()


@pytest.mark.parametrize('action_result', [None, ACTIONS], ids=['disabled-provider', 'working-provider'])
def test_all_theses_renders_returned_data(monkeypatch, public_demo, action_result):
    monkeypatch.setattr(events_panel, 'get_corporate_actions', lambda t: deepcopy(action_result))
    monkeypatch.setattr(events_panel, 'get_company_filings', lambda t: deepcopy(FILING))
    at = AppTest.from_string(APP).run()
    assert not at.exception
    row = at.dataframe[-1].value.iloc[0]
    expected = events_panel.next_event_text(action_result)
    assert row['Next event'] == expected
    assert row['Alerts'] and 'New debt' in row['Alerts']


def test_ipo_annual_facts_supported():
    # Representative SEC GAAP annual facts carried in an IPO filing. Values are synthetic.
    def items(form):
        return [{'start':'2024-01-01','end':'2024-12-31','val':100,'form':form,'filed':'2026-11-10'},
                {'start':'2025-01-01','end':'2025-12-31','val':200,'form':form,'filed':'2026-11-10'}]
    def facts(form):
        return {'facts':{'us-gaap':{'RevenueFromContractWithCustomerExcludingAssessedTax':{'units':{'USD':items(form)}}}}}
    assert edgar.fundamentals_from_companyfacts('ANT', facts('10-K'))['metrics']['revenue_growth'] == 1.0
    s1 = edgar.fundamentals_from_companyfacts('ANT', facts('S-1/A'))
    assert s1 is not None
    assert s1['metrics']['revenue_growth'] == 1.0
    assert 'S-1/A' in s1['source']


def test_missing_annual_facts_negative_cached(monkeypatch, public_demo):
    monkeypatch.setenv('HOLDINGSIQ_ENABLE_EDGAR','1')
    monkeypatch.setenv('EDGAR_IDENTITY','Test test@example.com')
    monkeypatch.setattr(edgar,'_fetch_sec_tickers_json',lambda _: {})
    calls = []
    def fetch(*args):
        calls.append(args)
        return {'facts':{'us-gaap':{}}}
    monkeypatch.setattr(edgar,'_fetch_companyfacts_json',fetch)
    assert edgar.get_edgar_public_fundamentals('AAPL') is None
    assert edgar.get_edgar_public_fundamentals('AAPL') is None
    assert len(calls) == 1


def test_yahoo_actions_disabled_in_offline_mode(public_demo):
    assert get_corporate_actions('AAPL') is None
