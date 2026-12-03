"""New fundamental commands (group A): metrics, growth, reported, revenue segments, historical EPS, transcript."""

from __future__ import annotations

from typing import Any

import pytest
from openbb_finance.sources import convexvalue as cv

from openbb_finance import ParameterValidationError, api

pytestmark = pytest.mark.anyio


class CV:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        self.calls.append((endpoint, params))
        value = self.answers.get(endpoint, [])
        return value(params) if callable(value) else value


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> CV:
    cv_stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", cv_stub)
    return cv_stub


async def test_metrics_annual_quarter_ttm_paths_and_ttm_spelling(stub: CV) -> None:
    stub.answers["key-metrics"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "period": "FY",
            "calendarYear": "2026",
            "reportedCurrency": "USD",
            "evToEBITDA": 29.2,
            "researchAndDevelopementToRevenue": 0.09,
            "marketCap": 5,
        },
        {
            "symbol": "AAPL",
            "date": "2025-09-27",
            "period": "FY",
            "calendarYear": "2025",
            "reportedCurrency": "USD",
            "evToEBITDA": 28.0,
            "researchAndDevelopementToRevenue": 0.08,
            "marketCap": 4,
        },
    ]
    stub.answers["key-metrics-ttm"] = [
        {
            "symbol": "AAPL",
            "evToEBITDATTM": 30.4,
            "researchAndDevelopementToRevenueTTM": 0.095,
            "netDebtToEBITDATTM": 0.25,
        }
    ]
    result = api.fetch("equity.fundamental.metrics", symbol="AAPL", period="annual", limit=1)
    # The caller's limit truncates locally (the endpoint is one page): it is never sent upstream.
    assert stub.calls[0][0] == "key-metrics" and stub.calls[0][1] == {"symbol": "AAPL", "period": "annual"}
    assert result.metadata["filtered"] == 2 and len(result.records) == 1
    assert result.records[0].ev_to_ebitda == 29.2 and result.records[0].research_and_development_to_revenue == 0.09
    assert result.records[0].period_ending.isoformat() == "2026-09-26" and result.metadata["filtered"] == 2
    api.fetch("equity.fundamental.metrics", symbol="AAPL", period="quarter")
    assert stub.calls[-1][1]["period"] == "quarter"
    result = api.fetch("equity.fundamental.metrics", symbol="AAPL", period="ttm")
    assert stub.calls[-1][0] == "key-metrics-ttm" and "period" not in stub.calls[-1][1]
    row = result.records[0]
    assert (
        row.ev_to_ebitda == 30.4 and row.net_debt_to_ebitda == 0.25 and row.research_and_development_to_revenue == 0.095
    )
    assert row.fiscal_period == "TTM" and row.period_ending is None and row.fiscal_year is None
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.fundamental.metrics", symbol="AAPL", period="ttm", limit=True)


async def test_growth_commands_map_the_upstream_spellings(stub: CV) -> None:
    stub.answers["cash-flow-statement-growth"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "period": "FY",
            "calendarYear": "2026",
            "reportedCurrency": "USD",
            "growthNetCashProvidedByOperatingActivites": 0.12,
            "growthOtherFinancingActivites": -0.5,
        }
    ]
    stub.answers["balance-sheet-statement-growth"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "period": "FY",
            "calendarYear": "2026",
            "reportedCurrency": "EUR",
            "growthTotalAssets": 0.07,
        }
    ]
    stub.answers["income-statement-growth"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "period": "FY",
            "calendarYear": "2026",
            "growthEPS": 0.2,
            "growthEBIT": 0.19,
        }
    ]
    r = api.fetch("equity.fundamental.cash-growth", symbol="AAPL")
    assert (
        r.records[0].growth_net_cash_from_operating_activities == 0.12
        and r.records[0].growth_other_financing_activities == -0.5
    )
    assert stub.calls[-1][0] == "cash-flow-statement-growth" and stub.calls[-1][1]["period"] == "annual"
    r = api.fetch("equity.fundamental.balance-growth", symbol="AAPL", period="quarter")
    assert (
        r.records[0].growth_total_assets == 0.07 and r.records[0].currency == "EUR"
    )  # upstream reportedCurrency -> standard currency
    r = api.fetch("equity.fundamental.income-growth", symbol="AAPL")
    assert r.records[0].growth_basic_earings_per_share == 0.2 and r.records[0].growth_ebit == 0.19
    assert r.records[0].fiscal_year == 2026 and r.metadata["sort_by"] == "period_ending"


async def test_reported_keeps_zero_false_and_null_with_types_per_statement(stub: CV) -> None:
    data = {"revenues": 0, "eps": 0.0, "isDeferred": False, "nothing": None, "costofgoodsandservicessold": 245232000000}
    for statement, endpoint in (
        ("income", "income-statement-as-reported"),
        ("balance", "balance-sheet-statement-as-reported"),
        ("cash", "cash-flow-statement-as-reported"),
        ("full", "financial-statement-full-as-reported"),
    ):
        stub.answers[endpoint] = [
            {
                "symbol": "AAPL",
                "date": "2026-09-26",
                "fiscalYear": 2026,
                "period": "FY",
                "reportedCurrency": "USD",
                "data": data,
            },
            {
                "symbol": "AAPL",
                "date": "2025-09-27",
                "fiscalYear": 2025,
                "period": "FY",
                "data": {},
            },  # an empty payload is a valid row
            {"symbol": "BAD", "data": {"x": 1}},  # no header -> dropped, reported
        ]
        result = api.fetch("equity.fundamental.reported", symbol="AAPL", statement_type=statement)
        assert stub.calls[-1][0] == endpoint
        assert len(result.records) == 2
        dumped = result.to_dicts()[0]
        assert (
            dumped["revenues"] == 0
            and dumped["eps"] == 0.0
            and dumped["isDeferred"] is False
            and dumped["nothing"] is None
        )
        assert result.records[0].model_dump()["revenues"] == 0 and isinstance(
            result.records[0].model_dump()["eps"], float
        )
        assert isinstance(result.records[0].model_dump()["isDeferred"], bool)
        assert (
            dumped["period_ending"] == "2026-09-26"
            and dumped["fiscal_year"] == 2026
            and dumped["fiscal_period"] == "FY"
        )
        # The headerless row is caught by the shape check (an as-reported row needs date/period/
        # fiscalYear/data): it is reported as a malformed row and the valid statements are kept.
        assert any(
            "malformed row" in e["message"] or "unidentified" in e["message"] for e in result.metadata["source_errors"]
        )
    assert api.describe("equity.fundamental.reported")["dynamic_schema"] is True


async def test_revenue_segments_flatten_per_period(stub: CV) -> None:
    stub.answers["revenue-geographic-segmentation"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "fiscalYear": 2026,
            "period": "FY",
            "data": {"UnitedStatesSegment": 100, "EuropeSegment": 0, "nullSeg": None},
        },
    ]
    stub.answers["revenue-product-segmentation"] = [
        {
            "symbol": "AAPL",
            "date": "2026-09-26",
            "fiscalYear": 2026,
            "period": "FY",
            "data": {"iPhone": 50, "Services": 25},
        },
    ]
    r = api.fetch("equity.fundamental.revenue-geographic", symbol="AAPL")
    assert stub.calls[-1][0] == "revenue-geographic-segmentation" and stub.calls[-1][1]["structure"] == "flat"
    assert sorted((x.region, x.revenue) for x in r.records) == [("Europe", 0), ("UnitedStates", 100)]
    assert r.records[0].period_ending.isoformat() == "2026-09-26"
    r = api.fetch("equity.fundamental.revenue-segment", symbol="AAPL", sort_by="revenue", sort_dir="desc")
    assert [(x.business_line, x.revenue) for x in r.records] == [("iPhone", 50), ("Services", 25)]


async def test_historical_eps_keeps_zero_eps_and_null_revenue_drops_estimates_only_and_future(stub: CV) -> None:
    stub.answers["earnings"] = [
        {
            "symbol": "AAPL",
            "date": "2099-01-01",
            "epsActual": 5.0,
            "revenueActual": 1,
            "epsEstimated": 2.9,
        },  # future even with actuals
        {
            "symbol": "AAPL",
            "date": "2026-10-30",
            "epsActual": None,
            "revenueActual": None,
            "epsEstimated": 2.9,
        },  # estimates only
        {
            "symbol": "AAPL",
            "date": "2026-07-31",
            "epsActual": 0,
            "revenueActual": None,
            "epsEstimated": 1.5,
        },  # EPS 0 is disclosed
        {"symbol": "AAPL", "date": "2026-05-01", "epsActual": 1.65, "revenueActual": 95400000000, "epsEstimated": 1.6},
        {"symbol": "AAPL", "date": "bad", "epsActual": 1.0},
    ]
    r = api.fetch("equity.fundamental.historical-eps", symbol="AAPL")
    assert [x.date.isoformat() for x in r.records] == ["2026-07-31", "2026-05-01"]
    assert r.records[0].eps_actual == 0 and r.records[0].revenue_actual is None and r.records[0].eps_estimated == 1.5
    assert r.metadata["filtered"] == 2
    r = api.fetch("equity.fundamental.historical-eps", symbol="AAPL", limit=1)
    assert [x.date.isoformat() for x in r.records] == ["2026-07-31"] and r.metadata["truncated"] is True
    assert stub.calls[-1][1]["limit"] == 100 and stub.calls[-1][1]["page"] == 0  # fixed page size, no upstream pre-cut


async def test_historical_eps_asc_limit_one_returns_the_oldest_disclosed_record(stub: CV) -> None:
    """The history is read whole before the sort: ``asc, limit=1`` is the earliest disclosed record, never the
    row that happened to sit at position ``limit`` of an upstream pre-cut (review F14)."""
    stub.answers["earnings"] = lambda p: (
        [
            {"date": f"20{20 + i // 4}-{(i % 4) * 3 + 1:02d}-01", "epsActual": float(i), "revenueActual": 1}
            for i in range(100)
        ]
        if p.get("page", 0) == 0
        else []
    )
    r = api.fetch("equity.fundamental.historical-eps", symbol="AAPL", sort_dir="asc", limit=1)
    assert r.records[0].date.isoformat() == "2020-01-01"
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.fundamental.ratios", symbol="AAPL", period="ttm", limit=True)


async def test_transcript_direct_vs_directory_resolution(stub: CV) -> None:
    stub.answers["earning-call-transcript"] = [
        {"symbol": "AAPL", "year": 2026, "period": "Q3", "date": "2026-07-30", "content": "Operator: Good afternoon."}
    ]
    stub.answers["earning-call-transcript-dates"] = [
        {"date": "2026-11-02", "fiscalYear": 2026, "quarter": 4},
        {"date": "2026-07-30", "fiscalYear": 2026, "quarter": 3},
        {"date": "2025-10-30", "fiscalYear": 2025, "quarter": 4},
    ]
    r = api.fetch("equity.fundamental.transcript", symbol="AAPL", year=2026, quarter=3)
    assert [c[0] for c in stub.calls] == ["earning-call-transcript"]  # fully specified: read directly
    assert r.records[0].quarter == "Q3" and r.records[0].content.startswith("Operator") and r.records[0].year == 2026
    stub.calls.clear()
    r = api.fetch("equity.fundamental.transcript", symbol="AAPL")
    assert [c[0] for c in stub.calls] == ["earning-call-transcript-dates", "earning-call-transcript"]
    assert stub.calls[-1][1] == {"symbol": "AAPL", "year": 2026, "quarter": 4}  # latest in the directory
    stub.calls.clear()
    r = api.fetch("equity.fundamental.transcript", symbol="AAPL", year=2025)
    assert stub.calls[-1][1]["quarter"] == 4 and stub.calls[-1][1]["year"] == 2025
    stub.calls.clear()
    r = api.fetch("equity.fundamental.transcript", symbol="AAPL", year=2031)
    assert r.records == [] and [c[0] for c in stub.calls] == [
        "earning-call-transcript-dates"
    ]  # no match: empty success
    stub.answers["earning-call-transcript-dates"] = []
    r = api.fetch("equity.fundamental.transcript", symbol="AAPL")
    assert r.records == [] and "source_errors" not in r.metadata
