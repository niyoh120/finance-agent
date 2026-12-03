"""New commands (group C): ownership x4, etf x4, index.constituents, treasury-rates, yield-curve, risk-premium."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from openbb_finance.models import equity_ownership as ownership
from openbb_finance.sources import convexvalue as cv

from openbb_finance import ParameterValidationError, api

pytestmark = pytest.mark.anyio


class CV:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        self.calls.append((endpoint, params))
        value = self.answers.get(endpoint)
        if value is None:
            raise RuntimeError(f"no answer for {endpoint}")
        return value(params) if callable(value) else value


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> CV:
    s = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", s)
    return s


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ownership, "latest_ended_quarter", lambda now=None: (2026, 3))


async def test_institutional_summary_resolves_period_and_normalizes_percent(stub: CV) -> None:
    stub.answers["institutional-ownership/symbol-positions-summary"] = [
        {
            "cik": "0000320193",
            "date": "2026-09-30",
            "investorsHolding": 6497,
            "ownershipPercent": 66.4934,
            "lastOwnershipPercent": 66.5,
            "changeInOwnershipPercentage": -0.01,
            "putCallRatio": 0.8388,
            "totalInvested": 2826077412896.0,
        }
    ]
    r = api.fetch("equity.ownership.institutional", symbol="AAPL")
    assert stub.calls[-1] == (
        "institutional-ownership/symbol-positions-summary",
        {"symbol": "AAPL", "year": 2026, "quarter": 3},
    )
    rec = r.records[0]
    assert rec.period_ending == date(2026, 9, 30) and rec.investors_holding == 6497
    assert rec.ownership_percent == pytest.approx(0.664934) and rec.ownership_percent_change == pytest.approx(-0.0001)
    assert rec.put_call_ratio == 0.8388 and rec.cik == "0000320193"
    r = api.fetch("equity.ownership.institutional", symbol="AAPL", year=2025, quarter=4)
    assert stub.calls[-1][1] == {"symbol": "AAPL", "year": 2025, "quarter": 4}
    for bad in (
        {"symbol": "AAPL", "year": 2025},
        {"symbol": "AAPL", "quarter": 2},
        {"symbol": "AAPL", "year": 2025, "quarter": 5},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.ownership.institutional", **bad)


async def test_holders_pages_and_keeps_zero_ownership(stub: CV) -> None:
    page0 = [
        {
            "cik": f"{i:010d}",
            "date": "2026-09-30",
            "filingDate": "2026-11-13",
            "symbol": "AAPL",
            "sharesNumber": 1000 - i,
            "marketValue": 2e8 - i,
            "weightPercentage": 11.12,
            "ownership": 0.0,
        }
        for i in range(100)
    ]
    page1 = [
        {
            "cik": "999",
            "date": "2026-09-30",
            "filingDate": "2026-11-14",
            "symbol": "AAPL",
            "sharesNumber": 1,
            "marketValue": 1,
            "weightPercentage": 0.0,
        }
    ]
    stub.answers["institutional-ownership/extract-analytics/holder"] = lambda p: (
        page0 if p["page"] == 0 else (page1 if p["page"] == 1 else [])
    )
    r = api.fetch("equity.ownership.holders", symbol="AAPL", limit=50)
    assert [c[1]["page"] for c in stub.calls] == [0, 1, 2] and all(c[1]["limit"] == 100 for c in stub.calls)
    assert len(r.records) == 50 and r.metadata["page"]["total"] == 101 and r.metadata["page"]["has_more"] is True
    assert r.records[0].filing_date == date(2026, 11, 14)  # sort filing_date desc: the later page's row comes first
    assert r.records[0].weight == 0.0 and r.records[0].shares_number == 1  # a real zero is kept
    r = api.fetch("equity.ownership.holders", symbol="AAPL", limit=1000, offset=100)
    assert len(r.records) == 1 and r.records[0].filing_date == date(2026, 11, 13)
    assert r.records[0].ownership == 0.0


async def test_form_13f_adapts_extract_rows(stub: CV) -> None:
    stub.answers["institutional-ownership/extract"] = lambda p: (
        [
            {
                "acceptedDate": "2026-11-16",
                "cik": "0001067983",
                "date": "2026-09-30",
                "filingDate": "2026-11-16",
                "finalLink": "https://sec/60471.xml",
                "link": "https://sec/index.htm",
                "nameOfIssuer": "NVR INC",
                "putCallShare": "",
                "securityCusip": "62944T105",
                "shares": 11112,
                "sharesType": "SH",
                "symbol": "NVR",
                "titleOfClass": "COM",
                "value": 68387582,
            },
            {
                "acceptedDate": "2026-11-16",
                "cik": "0001067983",
                "date": "2026-09-30",
                "filingDate": "2026-11-16",
                "nameOfIssuer": "X INC",
                "putCallShare": "Call",
                "securityCusip": "9",
                "shares": 10,
                "sharesType": "SH",
                "symbol": "X",
                "value": 0,
            },
        ]
        if p["page"] == 0
        else []
    )
    stub.answers["institutional-ownership/dates"] = [
        {"year": 2026, "quarter": 3, "date": "2026-09-30"},
        {"year": 2026, "quarter": 2, "date": "2026-06-30"},
    ]
    r = api.fetch("equity.ownership.form-13f", cik="1067983", sort_by="symbol")
    # No period given: the dates directory picks the institution's latest filing period.
    assert stub.calls[0][0] == "institutional-ownership/dates"
    assert stub.calls[1][0] == "institutional-ownership/extract" and stub.calls[1][1] == {
        "cik": "1067983",
        "year": 2026,
        "quarter": 3,
        "page": 0,
        "limit": 30,
    }
    rec = r.records[0]
    assert (
        rec.issuer == "NVR INC" and rec.cusip == "62944T105" and rec.principal_amount == 11112 and rec.value == 68387582
    )
    assert rec.security_type == "SH" and rec.option_type is None and rec.title_of_class == "COM"
    assert (
        rec.filing_url == "https://sec/index.htm"
        and rec.document_url == "https://sec/60471.xml"
        and rec.institution_cik == "0001067983"
    )
    assert r.records[1].option_type == "call" and r.records[1].value == 0


async def test_filings_latest_without_ticker_and_dates_directory(stub: CV) -> None:
    stub.answers["institutional-ownership/latest"] = lambda p: (
        [
            {
                "acceptedDate": "2026-11-27 14:32:31",
                "cik": "0001717977",
                "date": "2026-09-30",
                "filingDate": "2026-11-27 00:00:00",
                "finalLink": "https://sec/x.xml",
                "formType": "13F-HR",
                "link": "https://sec/i.htm",
                "name": "AMS CAPITAL LTDA",
            },
        ]
        if p["page"] == 0
        else []
    )
    stub.answers["institutional-ownership/dates"] = [
        {"date": "2026-09-30", "quarter": 3, "year": 2026},
        {"date": "2026-06-30", "quarter": 2, "year": 2026},
    ]
    r = api.fetch("equity.ownership.filings")
    assert (
        stub.calls[0][0] == "institutional-ownership/latest"
        and "symbol" not in stub.calls[0][1]
        and stub.calls[0][1]["limit"] == 100
    )
    rec = r.records[0]
    assert (
        rec.symbol is None and rec.name == "AMS CAPITAL LTDA" and rec.cik == "0001717977"
    )  # an institution without a ticker
    assert (
        rec.report_type == "13F-HR" and rec.filing_date == date(2026, 11, 27) and rec.period_ending == date(2026, 9, 30)
    )
    assert rec.accepted_date == datetime(2026, 11, 27, 14, 32, 31, tzinfo=timezone.utc)
    stub.calls.clear()
    r = api.fetch("equity.ownership.filings", cik="1067983", dates=True, year=2026)
    assert stub.calls == [("institutional-ownership/dates", {"cik": "1067983"})]
    assert [(x.year, x.quarter) for x in r.records] == [(2026, 3), (2026, 2)]
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.ownership.filings", dates=True)
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.ownership.filings", symbol="A", cik="1")
    stub.calls.clear()
    r = api.fetch("equity.ownership.filings", cik="1067983", dates=True, quarter=2)  # a lone dimension is allowed
    assert [(x.year, x.quarter) for x in r.records] == [(2026, 2)]


async def test_etf_info_countries_exposure_and_nport(stub: CV) -> None:
    stub.answers["etf/info"] = [
        {
            "symbol": "SPY",
            "name": "SPDR S&P 500 ETF Trust",
            "etfCompany": "State Street",
            "securityCusip": "78462F103",
            "assetsUnderManagement": 762991360000,
            "avgVolume": 47406462,
            "expenseRatio": 0.0945,
            "netAssetValue": 683.0,
            "navCurrency": "USD",
            "inceptionDate": "1993-01-22",
            "holdings": 503,
            "assetClass": "Equity",
            "updatedAt": "2026-11-29 00:00:00",
            "website": "https://www.ssga.com",
            "description": "SPY is...",
        }
    ]
    stub.answers["etf/country-weightings"] = [
        {"country": "United States", "weightPercentage": "99.5%"},
        {"country": "Japan", "weightPercentage": "0.3%"},
    ]
    stub.answers["etf/asset-exposure"] = [
        {
            "asset": "AAPL",
            "marketValue": 22389398.05,
            "sharesNumber": 43831,
            "symbol": "ZWT-T.TO",
            "weightPercentage": 0.0,
        },
        {"asset": "AAPL", "marketValue": 9e10, "sharesNumber": 4e8, "symbol": "SPY", "weightPercentage": 6.5},
    ]
    stub.answers["funds/disclosure-dates"] = [{"date": "2026-09-30", "quarter": 3, "year": 2026}]
    stub.answers["funds/disclosure"] = [
        {
            "acceptedDate": "2026-11-25 12:49:45",
            "assetCat": "EC",
            "balance": 2341296,
            "cik": "0000884394",
            "cur_cd": "USD",
            "cusip": "03073E105",
            "date": "2026-09-30",
            "invCountry": "US",
            "isin": "US03073E1055",
            "name": "Cencora Inc",
            "pctVal": 0.0869,
            "title": "Cencora Inc",
            "valUsd": 702974124,
            "symbol": "COR",
            "payoffProfile": "Long",
        }
    ]
    r = api.fetch("etf.info", symbol="SPY")
    rec = r.records[0]
    assert (
        rec.issuer == "State Street"
        and rec.aum == 762991360000
        and rec.expense_ratio == 0.0945
        and rec.cusip == "78462F103"
    )
    assert rec.inception_date == date(1993, 1, 22) and rec.updated.year == 2026
    r = api.fetch("etf.countries", symbol="SPY")
    assert [(x.country, x.weight) for x in r.records] == [("United States", 0.995), ("Japan", 0.003)] and r.records[
        0
    ].symbol == "SPY"
    r = api.fetch("etf.equity-exposure", symbol="AAPL")
    assert stub.calls[-1] == ("etf/asset-exposure", {"symbol": "AAPL"})
    # input = the stock, output = the ETFs holding it (the reverse of etf.holdings)
    assert [(x.etf_symbol, x.weight) for x in r.records] == [("SPY", 0.065), ("ZWT-T.TO", 0.0)] and all(
        x.equity_symbol == "AAPL" for x in r.records
    )
    r = api.fetch("etf.nport-disclosure", symbol="SPY")
    assert [c[0] for c in stub.calls[-2:]] == ["funds/disclosure-dates", "funds/disclosure"]
    assert stub.calls[-1][1] == {"symbol": "SPY", "year": 2026, "quarter": 3}
    rec = r.records[0]
    assert (
        rec.weight == pytest.approx(0.000869)  # pctVal is a percentage: / 100 (review F12)
        and rec.value
        == 702974124  # pctVal is a percentage: / 100 and rec.fund_cik == "0000884394" and rec.isin == "US03073E1055"
    )
    assert rec.as_of == date(2026, 9, 30) and rec.payoff_profile == "Long"
    stub.calls.clear()
    api.fetch("etf.nport-disclosure", symbol="884394", year=2026, quarter=3)
    assert stub.calls == [
        ("funds/disclosure", {"cik": "884394", "year": 2026, "quarter": 3})
    ]  # numeric CIK, direct read
    stub.answers["funds/disclosure-dates"] = []
    r = api.fetch("etf.nport-disclosure", symbol="SPY")
    assert r.records == [] and "source_errors" not in r.metadata


async def test_index_constituents_current_and_historical(stub: CV) -> None:
    stub.answers["sp500-constituent"] = [
        {
            "symbol": "OKTA",
            "name": "Okta, Inc.",
            "sector": "Technology",
            "subSector": "Software",
            "headQuarter": "SF",
            "dateFirstAdded": "2026-11-04",
            "cik": "1660134",
            "founded": "2009-01-01",
        },
        {
            "symbol": "AAPL",
            "name": "Apple Inc.",
            "sector": "Technology",
            "subSector": "Consumer Electronics",
            "cik": "320193",
        },
    ]
    stub.answers["historical-sp500-constituent"] = [
        {
            "addedSecurity": "Okta, Inc.",
            "addedTicker": "OKTA",
            "changeType": "replacement",
            "date": "2026-11-05",
            "reason": "Kenvue is being acquired by Kimberly-Clark (KMB).",
            "removedSecurity": "Kenvue",
            "removedTicker": "KVUE",
            "symbol": "OKTA",
        },
        {
            "addedSecurity": "",
            "addedTicker": "",
            "changeType": "removal",
            "date": "2026-11-06",
            "reason": "Acquired",
            "removedSecurity": "Foo",
            "removedTicker": "FOO",
            "symbol": "",
        },
    ]
    r = api.fetch("index.constituents")
    assert stub.calls[-1][0] == "sp500-constituent"
    assert [x.symbol for x in r.records] == ["AAPL", "OKTA"] and r.records[1].date_added == date(2026, 11, 4)
    assert r.records[0].index == "sp500" and r.records[1].industry == "Software"
    r = api.fetch("index.constituents", historical=True, sort_by="date", sort_dir="desc")
    assert stub.calls[-1][0] == "historical-sp500-constituent"
    assert [(x.symbol, x.removed_symbol, x.change_type) for x in r.records] == [
        ("FOO", "FOO", "removal"),
        ("OKTA", "KVUE", "replacement"),
    ]
    assert (
        r.records[0].date == date(2026, 11, 6) and r.records[0].reason == "Acquired"
    )  # a pure removal has a symbol too
    assert r.records[1].date == date(2026, 11, 5) and "Kenvue" in r.records[1].reason
    stub.answers["nasdaq-constituent"] = []
    api.fetch("index.constituents", symbol="nasdaq")
    assert stub.calls[-1][0] == "nasdaq-constituent"
    r = api.fetch("index.constituents", limit=1, offset=1)
    assert [x.symbol for x in r.records] == ["OKTA"] and r.metadata["page"]["total"] == 2


async def test_treasury_rates_segments_units_and_curve(stub: CV) -> None:
    stub.answers["treasury-rates"] = lambda p: (
        [
            {
                "date": (date.fromisoformat(p["to"]) - timedelta(days=i)).isoformat(),
                "month1": 4.27,
                "year10": 4.94,
                "year30": 5.33,
                "month3": 0,
            }
            for i in range((date.fromisoformat(p["to"]) - date.fromisoformat(p["from"])).days + 1)
        ]
        if "to" in p
        else [
            {
                "date": "2026-11-27",
                "month1": 4.27,
                "month3": 4.35,
                "month6": 4.46,
                "year1": 4.61,
                "year2": 4.69,
                "year3": 4.72,
                "year5": 4.74,
                "year7": 4.82,
                "year10": 4.94,
                "year20": 5.36,
                "year30": 5.33,
            }
        ]
    )
    r = api.fetch("economy.treasury-rates", start_date="2026-01-01", end_date="2026-06-30")
    segs = [(c[1]["from"], c[1]["to"]) for c in stub.calls]
    assert segs == [
        ("2026-01-01", "2026-01-30"),
        ("2026-01-31", "2026-03-01"),
        ("2026-03-02", "2026-03-31"),
        ("2026-04-01", "2026-04-30"),
        ("2026-05-01", "2026-05-30"),
        ("2026-05-31", "2026-06-29"),
        ("2026-06-30", "2026-06-30"),
    ]  # <=30 days each (the endpoint clips a longer window, live 2026-11-30), closed, last partial
    assert r.records[0].month_1 == pytest.approx(0.0427) and r.records[0].year_10 == pytest.approx(0.0494)
    assert r.records[0].month_3 == 0.0  # a real zero stays 0
    stub.calls.clear()
    api.fetch("economy.treasury-rates", end_date="2026-11-27")
    # end only: a 90-day look-back read as <=30-day closed segments (the last ends on the end date)
    assert stub.calls[0][1] == {"from": "2026-08-30", "to": "2026-09-28"} and stub.calls[-1][1]["to"] == "2026-11-27"
    assert (date(2026, 11, 27) - date(2026, 8, 30)).days + 1 == 90 and len(stub.calls) == 3
    stub.calls.clear()
    r = api.fetch("economy.treasury-rates")
    assert stub.calls == [("treasury-rates", {})]  # no dates: the latest stretch in one request
    r = api.fetch("economy.yield-curve", date="2026-11-27")
    assert [x.maturity for x in r.records][:3] == ["month_1", "month_2", "month_3"] and len(r.records) == 12
    assert (
        r.records[0].rate == pytest.approx(0.0427) and r.records[2].rate == 0.0 and r.records[1].rate is None
    )  # missing tenor -> null
    assert r.metadata["date"] == "2026-11-27" and r.records[0].date == date(2026, 11, 27)
    r = api.fetch("economy.yield-curve")
    assert r.metadata["date"] == "2026-11-27"
    with pytest.raises(ParameterValidationError):
        api.fetch("economy.treasury-rates", start_date="2026-02-01", end_date="2026-01-01")


async def test_risk_premium_snapshot_filter_and_paging(stub: CV) -> None:
    stub.answers["market-risk-premium"] = [
        {"continent": "Africa", "country": "Zimbabwe", "countryRiskPremium": 11.66, "totalEquityRiskPremium": 15.89},
        {
            "continent": "North America",
            "country": "United States",
            "countryRiskPremium": 0.0,
            "totalEquityRiskPremium": 4.6,
        },
    ]
    r = api.fetch("economy.risk-premium", country="united states")
    assert [x.country for x in r.records] == ["United States"] and r.records[0].country_risk_premium == 0.0
    r = api.fetch("economy.risk-premium", sort_by="country_risk_premium", sort_dir="desc", limit=1)
    assert [x.country for x in r.records] == ["Zimbabwe"] and r.metadata["page"] == {
        "offset": 0,
        "limit": 1,
        "returned": 1,
        "total": 2,
        "has_more": True,
    }
    assert len([c for c in stub.calls]) == 2  # one snapshot per call


async def test_etf_countries_sort_keeps_a_real_zero_next_to_non_zero_weights(stub: CV) -> None:
    """A 0% weight sorts numerically among the others (no str/float comparison), and None sorts last (review F12)."""
    stub.answers["etf/country-weightings"] = [
        {"country": "United States", "weightPercentage": 99.5},
        {"country": "Japan", "weightPercentage": 0.0},
        {"country": "Germany", "weightPercentage": 0.3},
        {"country": "Nowhere", "weightPercentage": ""},
    ]
    r = api.fetch("etf.countries", symbol="SPY", sort_by="weight", sort_dir="desc")
    assert [(x.country, x.weight) for x in r.records] == [
        ("United States", 0.995),
        ("Germany", 0.003),
        ("Japan", 0.0),
        ("Nowhere", None),
    ]


async def test_form13f_keeps_common_stock_and_the_call_option_of_the_same_ticker_apart(stub: CV) -> None:
    """The identity is institution x issuer x CUSIP x security/option type x period: the same ticker held as
    stock and as a call is two lines; ``sort_by=value`` sorts on the 13F position's own value (review F10)."""
    stub.answers["institutional-ownership/extract"] = lambda p: (
        [
            {
                "cik": "1067983",
                "name": "Berkshire",
                "nameOfIssuer": "AAPL",
                "securityCusip": "037833100",
                "titleOfClass": "COM",
                "sharesType": "SH",
                "shares": 100,
                "value": 200,
                "date": "2026-09-30",
                "link": "l1",
            },
            {
                "cik": "1067983",
                "name": "Berkshire",
                "nameOfIssuer": "AAPL",
                "securityCusip": "037833100",
                "titleOfClass": "CALL",
                "putCallShare": "Call",
                "shares": 300,
                "value": 50,
                "date": "2026-09-30",
                "link": "l2",
            },
        ]
        if p["page"] == 0
        else []
    )
    r = api.fetch("equity.ownership.form-13f", cik="1067983", year=2026, quarter=3, sort_by="value", sort_dir="desc")
    assert [(x.security_type, x.option_type, x.value) for x in r.records] == [("SH", None, 200), (None, "call", 50)]
    assert r.metadata["page"]["total"] == 2


async def test_form13f_resolves_a_lone_year_through_the_dates_directory(stub: CV) -> None:
    """A lone year reads ``institutional-ownership/dates`` once and takes that year's latest quarter; no
    match is an empty success (review F10)."""
    stub.answers["institutional-ownership/dates"] = [
        {"year": 2026, "quarter": 2},
        {"year": 2025, "quarter": 4},
    ]
    stub.answers["institutional-ownership/extract"] = lambda p: (
        [{"cik": "1", "nameOfIssuer": "X", "shares": 1, "value": 1, "date": f"{p['year']}-{p['quarter'] * 3:02d}-28"}]
        if p["page"] == 0
        else []
    )
    r = api.fetch("equity.ownership.form-13f", cik="1067983", year=2025, limit=5)
    assert [c[0] for c in stub.calls][:2] == [
        "institutional-ownership/dates",
        "institutional-ownership/extract",
    ]  # then the empty page 1
    assert stub.calls[1][1]["year"] == 2025 and stub.calls[1][1]["quarter"] == 4
    assert r.records[0].period_ending.isoformat() == "2025-12-28"
    stub.calls.clear()
    empty = api.fetch("equity.ownership.form-13f", cik="1067983", year=2031, limit=5)
    assert empty.records == [] and empty.metadata["page"]["total"] == 0 and "no 13F period" in empty.metadata["note"]
    assert [c[0] for c in stub.calls] == ["institutional-ownership/dates"]


async def test_filings_dates_directory_pages_with_offset(stub: CV) -> None:
    stub.answers["institutional-ownership/dates"] = [
        {"year": 2026, "quarter": q, "date": f"2026-{q * 3:02d}-30"} for q in (1, 2, 3)
    ]
    page = api.fetch("equity.ownership.filings", cik="1067983", dates=True, limit=2, offset=1)
    assert [x.quarter for x in page.records] == [2, 1]  # newest first, one skipped
    assert page.metadata["page"] == {"offset": 1, "limit": 2, "returned": 2, "total": 3, "has_more": False}
