"""New reference commands (group B): profile (fmp/cik/sec), peers, executives, compensation, employees,
market-cap, share-statistics, lookup."""

from __future__ import annotations

from typing import Any

import pytest
from openbb_finance.sources import convexvalue as cv

from openbb_finance import ParameterValidationError, QueryError, api

pytestmark = pytest.mark.anyio


class CV:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        self.calls.append((endpoint, params))
        value = self.answers.get(endpoint)
        if value is None:
            raise RuntimeError("no answer scripted")
        return value(params) if callable(value) else value


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> CV:
    s = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", s)
    return s


async def test_profile_routes_symbol_cik_and_sec_view_with_aliases(stub: CV) -> None:
    stub.answers["profile"] = [
        {
            "symbol": "AAPL",
            "companyName": "Apple Inc.",
            "exchange": "NASDAQ",
            "exchangeFullName": "NASDAQ Global Select",
            "currency": "USD",
            "marketCap": 5000746170450,
            "price": 228.68,
            "range": "169.21-234.82",
            "averageVolume": 50_000_000,
            "beta": 1.24,
            "isEtf": False,
            "isActivelyTrading": True,
            "isAdr": False,
            "isFund": False,
            "fullTimeEmployees": 167000,
            "industry": "Consumer Electronics",
            "sector": "Technology",
            "website": "https://www.apple.com",
            "ipoDate": "1980-12-12",
            "lastDividend": 1.04,
            "cik": "0000320193",
            "cusip": "037833100",
            "isin": "US0378331005",
            "description": "Apple Inc. designs...",
            "ceo": "John Ternus",
            "city": "Cupertino",
            "state": "CA",
            "country": "US",
            "phone": "(408) 996-1010",
            "address": "One Apple Park Way",
            "zip": "95014",
            "defaultImage": False,
            "image": "",
            "change": 1.2,
            "changePercentage": 0.5,
            "volume": 1,
        }
    ]
    stub.answers["profile-cik"] = [dict(stub.answers["profile"][0])]
    stub.answers["sec-profile"] = [
        {
            "cik": "0000320193",
            "registrantName": "APPLE INC.",
            "isActive": True,
            "fiscalYearEnd": "0927",
            "sic": "3571",
            "sicDescription": "ELECTRONIC COMPUTERS",
            "stateOfIncorporation": "CA",
            "businessAddress": "ONE APPLE PARK WAY,CUPERTINO CA 95014,(408) 996-1010",
            "latestFilingDate": "2026-11-03",
            "irsNo": "942404110",
            "formerNames": [
                {"name": "APPLE COMPUTER INC", "from": "1977-01-04T00:00:00.000Z", "to": "2007-01-09T00:00:00.000Z"}
            ],
        }
    ]
    r = api.fetch("equity.profile", symbol="AAPL")
    assert stub.calls[-1][0] == "profile" and stub.calls[-1][1] == {"symbol": "AAPL"}
    rec = r.records[0]
    assert rec.name == "Apple Inc." and rec.year_low == 169.21 and rec.year_high == 234.82
    assert rec.stock_exchange == "NASDAQ" and rec.employees == 167000 and rec.cik == "0000320193"
    assert rec.annualized_dividend_amount == 1.04 and rec.image is None  # "" -> null
    assert rec.view == "fmp" and rec.is_actively_trading is True
    r = api.fetch("equity.profile", cik="0000320193")
    assert stub.calls[-1][0] == "profile-cik" and stub.calls[-1][1] == {"cik": "0000320193"}
    r = api.fetch("equity.profile", symbol="AAPL", view="sec")
    assert stub.calls[-1][0] == "sec-profile"
    rec = r.records[0]
    assert rec.legal_name == "APPLE INC." and rec.entity_status == "active"
    assert rec.sic == "3571" and rec.sic_description == "ELECTRONIC COMPUTERS"
    assert rec.state_of_incorporation == "CA" and rec.fiscal_year_end == "0927"
    assert rec.former_names[0]["name"] == "APPLE COMPUTER INC" and rec.irs_number == "942404110"
    assert rec.view == "sec"
    for bad in ({"symbol": "AAPL", "cik": "1"}, {}, {"symbol": "AAPL", "view": "edgar"}):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.profile", **bad)


async def test_peers_executives_compensation(stub: CV) -> None:
    stub.answers["stock-peers"] = [
        {"symbol": "MSFT", "companyName": "Microsoft", "mktCap": 3_000_000_000_000, "price": 400},
        {"symbol": "GOOGL", "companyName": "Alphabet", "mktCap": 2_000_000_000_000},
    ]
    stub.answers["key-executives"] = [
        {
            "title": "CEO",
            "name": "Tim Cook",
            "pay": 3_000_000,
            "currencyPay": "USD",
            "gender": "M",
            "yearBorn": 1960,
            "symbol": "AAPL",
        }
    ]
    stub.answers["governance-executive-compensation"] = [
        {
            "symbol": "AAPL",
            "cik": "320193",
            "companyName": "Apple Inc.",
            "industryTitle": "Electronic Computers",
            "nameAndPosition": "Tim Cook - CEO",
            "year": 2025,
            "salary": 3_000_000,
            "bonus": 0,
            "total": 74_000_000,
            "filingDate": "2025-11-01",
            "acceptedDate": "2025-11-03 08:05:15",
            "link": "https://sec/x",
        },
        {
            "symbol": "AAPL",
            "cik": "320193",
            "companyName": "Apple Inc.",
            "nameAndPosition": "Tim Cook - CEO",
            "year": 2024,
            "salary": 3_000_000,
            "bonus": 0,
            "total": 63_000_000,
            "filingDate": "2024-11-01",
        },
        {
            "symbol": "AAPL",
            "cik": "320193",
            "companyName": "Apple Inc.",
            "nameAndPosition": "Luca Maestri - CFO",
            "year": 2025,
            "salary": 2_500_000,
            "bonus": 0,
            "total": 27_000_000,
            "filingDate": "2025-11-01",
        },
    ]
    r = api.fetch("equity.peers", symbol="AAPL")
    assert [(x.symbol, x.market_cap) for x in r.records] == [("MSFT", 3e12), ("GOOGL", 2e12)] and r.records[
        0
    ].name == "Microsoft"
    r = api.fetch("equity.executives", symbol="AAPL")
    assert r.records[0].name == "Tim Cook" and r.records[0].title == "CEO" and r.records[0].pay == 3_000_000
    r = api.fetch("equity.compensation", symbol="AAPL")  # default: most recent year
    assert [x.executive for x in r.records] == ["Tim Cook - CEO", "Luca Maestri - CFO"] and r.records[0].year == 2025
    assert r.records[0].bonus == 0 and r.records[0].report_date.isoformat() == "2025-11-01"
    assert r.records[0].accepted_date.isoformat() == "2025-11-03T08:05:15+00:00" and r.records[0].url == "https://sec/x"
    r = api.fetch("equity.compensation", symbol="AAPL", year=2024)
    assert [x.year for x in r.records] == [2024]
    r = api.fetch("equity.compensation", symbol="AAPL", year=0)
    assert len(r.records) == 3 and r.metadata["returned"] == 3


async def test_employees_history_and_latest(stub: CV) -> None:
    rows = [
        {
            "acceptanceTime": "2026-11-03 08:05:15",
            "cik": "0000320193",
            "companyName": "Apple Inc.",
            "employeeCount": 167000,
            "filingDate": "2026-11-03",
            "formType": "10-K",
            "periodOfReport": "2026-09-26",
            "source": "https://sec/a",
        },
        {
            "acceptanceTime": "2025-11-01 08:00:00",
            "cik": "0000320193",
            "companyName": "Apple Inc.",
            "employeeCount": 164000,
            "filingDate": "2025-11-01",
            "formType": "10-K",
            "periodOfReport": "2025-09-27",
            "source": "https://sec/b",
        },
        {
            "acceptanceTime": "2026-11-03 08:05:15",
            "cik": "0000320193",
            "companyName": "Apple Inc.",
            "employeeCount": 167000,
            "filingDate": "2026-11-03",
            "formType": "10-K/A",
            "periodOfReport": "2026-09-26",
            "source": "https://sec/a2",
        },
    ]
    stub.answers["historical-employee-count"] = rows
    stub.answers["employee-count"] = rows
    r = api.fetch("equity.employees", symbol="AAPL")
    assert stub.calls[-1][0] == "historical-employee-count" and len(r.records) == 3
    assert r.records[0].date.isoformat() == "2026-09-26" and r.records[0].employees == 167000
    assert r.records[0].source == "10-K" and r.records[0].url == "https://sec/a" and r.records[0].cik == "0000320193"
    r = api.fetch("equity.employees", symbol="AAPL", start_date="2026-01-01", end_date="2026-12-31")
    assert {x.source for x in r.records} == {"10-K", "10-K/A"}
    r = api.fetch("equity.employees", symbol="AAPL", latest=True)
    assert stub.calls[-1][0] == "employee-count" and len(r.records) == 1  # one snapshot: the newest period
    assert r.records[0].date.isoformat() == "2026-09-26" and r.records[0].employees == 167000
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.employees", symbol="AAPL", latest=True, start_date="2026-01-01")


async def test_market_cap_historical_flag_reads_the_default_window_and_sorts_before_truncating(stub: CV) -> None:
    """``historical=True`` without dates reads the 1,825 days ending today; ``limit`` truncates after the sort
    so ``asc, limit=1`` returns the earliest date (review F13)."""
    stub.answers["historical-market-capitalization"] = lambda p: [
        {"date": "2026-01-05", "symbol": "AAPL", "marketCap": 3},
        {"date": "2026-01-02", "symbol": "AAPL", "marketCap": 1},
        {"date": "2026-01-09", "symbol": "AAPL", "marketCap": 2},
    ]
    stub.answers["market-capitalization"] = [{"date": "2026-11-27", "symbol": "AAPL", "marketCap": 9}]
    r = api.fetch("equity.market-cap", symbol="AAPL", historical=True, sort_dir="asc", limit=1)
    assert stub.calls[-1][0] == "historical-market-capitalization"
    assert [x.date.isoformat() for x in r.records] == ["2026-01-02"] and r.records[0].market_cap == 1
    r = api.fetch("equity.market-cap", symbol="AAPL", historical=True, sort_dir="desc", limit=2)
    assert [x.market_cap for x in r.records] == [2, 3]  # default window, newest two after the sort
    api.fetch("equity.market-cap", symbol="AAPL")
    assert stub.calls[-1][0] == "market-capitalization"  # the default remains the snapshot
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.market-cap", symbols=["AAPL"], historical=True)


async def test_market_cap_history_default_window_snapshots_and_batch(stub: CV) -> None:
    stub.answers["historical-market-capitalization"] = lambda p: [
        {"date": p["to"], "symbol": p["symbol"], "marketCap": 1}
    ]
    stub.answers["market-capitalization"] = [{"date": "2026-11-27", "symbol": "AAPL", "marketCap": 5210374988000}]
    stub.answers["market-capitalization-batch"] = [
        {"date": "2026-11-27", "symbol": "AAPL", "marketCap": 5210374988000},
        {"date": "2026-11-27", "symbol": "MSFT", "marketCap": 3e12},
    ]
    from datetime import date

    from openbb_finance.models import equity_reference as mod

    today = date(2026, 11, 30)
    real = mod.utc_today
    mod.utc_today = lambda: today
    try:
        api.fetch("equity.market-cap", symbol="AAPL", start_date="2020-01-01")  # -> to today: 2535 days -> 2 segments
        segs = [(c[1]["from"], c[1]["to"]) for c in stub.calls]
        assert segs[0] == ("2020-01-01", "2024-12-29") and segs[1] == ("2024-12-30", "2026-11-30")  # 1825 + 706 days
        assert (date(2024, 12, 29) - date(2020, 1, 1)).days + 1 == 1825
        stub.calls.clear()
        api.fetch("equity.market-cap", symbol="AAPL")  # no dates -> snapshot endpoint
        assert [c[0] for c in stub.calls] == ["market-capitalization"]
        stub.calls.clear()
        api.fetch("equity.market-cap", symbol="AAPL", end_date="2026-11-30")  # lone end -> 1825 days back
        assert stub.calls[0][1] == {"symbol": "AAPL", "from": "2021-12-02", "to": "2026-11-30"}
        assert (date(2026, 11, 30) - date(2021, 12, 2)).days + 1 == 1825
        r = api.fetch("equity.market-cap", symbols=["AAPL", "MSFT"])
        assert stub.calls[-1] == ("market-capitalization-batch", {"symbols": "AAPL,MSFT"}) and len(r.records) == 2
    finally:
        mod.utc_today = real
    for bad in (
        {"symbol": "AAPL", "symbols": ["MSFT"]},
        {},
        {"symbols": ["A"], "start_date": "2026-01-01"},
        {"symbol": "A", "start_date": "2026-02-01", "end_date": "2026-01-01"},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.market-cap", **bad)


async def test_share_statistics_single_and_whole_market_paging(stub: CV) -> None:
    stub.answers["shares-float"] = [
        {
            "date": "2026-11-30 01:26:30",
            "floatShares": 14514819489,
            "freeFloat": 99.8804,
            "outstandingShares": 14532200000,
            "source": "https://sec/a",
            "symbol": "AAPL",
        }
    ]
    stub.answers["shares-float-all"] = lambda p: (
        [
            {"symbol": f"S{p['page'] * 1000 + i:04d}", "freeFloat": 0.0, "floatShares": i, "outstandingShares": i}
            for i in range(1000)
        ]
        if p["page"] < 3
        else []
    )
    r = api.fetch("equity.share-statistics", symbol="AAPL")
    assert (
        stub.calls[-1][0] == "shares-float"
        and r.records[0].free_float == 99.8804
        and r.records[0].url == "https://sec/a"
    )
    stub.calls.clear()
    # The server-paginated feed's offset bound (1000) applies to the caller's offset (review F25): the
    # snapshot is read whole (three 1000-row pages, then the empty page) and sliced at offset 1000.
    r = api.fetch("equity.share-statistics", limit=1000, offset=1000)
    assert [c[1]["page"] for c in stub.calls] == [0, 1, 2, 3]
    assert len(r.records) == 1000 and r.metadata["page"] == {
        "offset": 1000,
        "limit": 1000,
        "returned": 1000,
        "total": 3000,
        "has_more": False,  # rows 2000..2999 sit past every reachable offset: reported as no-more
    }
    assert r.records[0].symbol == "S1000" and r.records[0].free_float == 0.0  # zero is data
    stub.calls.clear()
    # Beyond the server bound is a parameter error before any request.
    with pytest.raises(ParameterValidationError, match="offset must be <= 1000"):
        api.fetch("equity.share-statistics", limit=1000, offset=1001)
    assert stub.calls == []
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.share-statistics", limit=1001)


async def test_lookup_by_every_identifier_keeps_leading_zeros(stub: CV) -> None:
    stub.answers["search-cik"] = [
        {
            "cik": "0000320193",
            "companyName": "Apple Inc.",
            "currency": "USD",
            "exchange": "NASDAQ",
            "exchangeFullName": "NASDAQ Global Select",
            "symbol": "AAPL",
        }
    ]
    stub.answers["search-cusip"] = [
        {"companyName": "Apple Inc.", "cusip": "037833100", "marketCap": 1, "symbol": "AAPL.MX"}
    ]
    stub.answers["search-isin"] = [{"isin": "US0378331005", "marketCap": 1, "name": "Apple Inc.", "symbol": "AAPL"}]
    stub.answers["search-exchange-variants"] = [
        {
            "symbol": "AAPL",
            "companyName": "Apple Inc.",
            "exchange": "NASDAQ",
            "currency": "USD",
            "cik": "0000320193",
            "cusip": "037833100",
            "price": 1,
            "beta": 1.1,
        },
        {"symbol": "AAPL.MX", "companyName": "Apple Inc.", "exchange": "MEX", "currency": "MXN"},
    ]
    r = api.fetch("equity.lookup", cik="0000320193")
    assert (
        stub.calls[-1] == ("search-cik", {"cik": "0000320193"})
        and r.records[0].cik == "0000320193"
        and r.records[0].stock_exchange == "NASDAQ"
    )
    r = api.fetch("equity.lookup", cusip="037833100")
    assert (
        stub.calls[-1][0] == "search-cusip" and r.records[0].cusip == "037833100" and r.records[0].name == "Apple Inc."
    )
    r = api.fetch("equity.lookup", isin="US0378331005")
    assert stub.calls[-1][0] == "search-isin" and r.records[0].isin == "US0378331005"
    r = api.fetch("equity.lookup", symbol="AAPL")
    assert stub.calls[-1][0] == "search-exchange-variants" and [x.symbol for x in r.records] == ["AAPL", "AAPL.MX"]
    assert r.records[0].stock_exchange == "NASDAQ" and r.records[1].currency == "MXN"
    for bad in ({"cik": "1", "symbol": "A"}, {}, {"cik": "0000320193", "cusip": "1"}):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.lookup", **bad)


async def test_all_requests_failing_is_a_query_error(stub: CV) -> None:
    with pytest.raises(QueryError):
        api.fetch("equity.peers", symbol="AAPL")
    stub.answers["stock-peers"] = []
    r = api.fetch("equity.peers", symbol="AAPL")
    assert r.records == [] and "source_errors" not in r.metadata  # an empty answer is an empty success
