"""``equity.insider-trading``: selectors, name multi-match, later-page hits, local ``after`` (plan AC3)."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import FakeRegistry
from openbb_finance.sources import convexvalue as cv
from openbb_finance.sources.base import SourceHttpError

from openbb_finance import ParameterValidationError, QueryError, api

pytestmark = pytest.mark.anyio


class CV:
    def __init__(self, pages: dict[tuple[str, int], Any], names: list[dict[str, Any]] | None = None) -> None:
        self.pages = pages
        self.names = names or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        self.calls.append((endpoint, params))
        if endpoint == "insider-trading/reporting-name":
            return self.names
        if endpoint == "insider-trading/statistics":
            return self.pages.get((endpoint, 0), [])
        return self.pages.get((endpoint, int(params.get("page") or 0)), [])


@pytest.fixture
def no_registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    import openbb_finance.models._routed as routed

    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


def _row(
    symbol: str, cik: str, name: str, filing: str, tx: str, ttype: str = "S-Sale", url: str | None = None
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "companyCik": "0000320193",
        "reportingCik": cik,
        "reportingName": name,
        "filingDate": filing,
        "transactionDate": tx,
        "transactionType": ttype,
        "securitiesTransacted": 100,
        "securitiesOwned": 1000,
        "price": 10.0,
        "securityName": "Common Stock",
        "directOrIndirect": "D",
        "typeOfOwner": "officer",
        "acquisitionOrDisposition": "D",
        "formType": "4",
        "url": url or f"https://sec/{filing}/{cik}",
    }


async def test_symbol_search_pages_and_local_after_filter(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    page0 = [_row("AAPL", "1", "A", f"2026-11-{d:02d}", f"2026-11-{d:02d}") for d in range(1, 21)]
    page1 = [
        _row("AAPL", "2", "B", "2026-10-05", "2026-10-01"),
        _row("AAPL", "3", "C", "2026-11-30", "2026-11-20", ttype="P-Purchase"),
    ]
    stub = CV({("insider-trading/search", 0): page0, ("insider-trading/search", 1): page1})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", symbol="AAPL", after="2026-11-01", limit=None)
    assert len(result.records) == 21  # page 1's October trade is dropped by the local inclusive `after`
    assert result.records[0].filing_date.isoformat() == "2026-11-30"
    assert result.records[0].filing_url == "https://sec/2026-11-30/3" and result.records[0].company_cik == "0000320193"
    assert result.metadata["page"]["limit"] is None and result.metadata["page"]["total"] == 21
    assert all(c[1]["limit"] == 100 for c in stub.calls)
    stub.calls.clear()
    result = api.fetch("equity.insider-trading", symbol="AAPL", transaction_type="P-Purchase")
    assert [r.reporting_cik if hasattr(r, "reporting_cik") else r.owner_cik for r in result.records] == ["3"]


async def test_name_lookup_exact_first_caps_at_ten_and_reports_gap(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    names = [{"reportingCik": f"{i:010d}", "reportingName": f"Musk Person {i}"} for i in range(12)]
    names.insert(5, {"reportingCik": "0001494730", "reportingName": "Musk Elon"})
    stub = CV(
        {
            ("insider-trading/search", 0): [
                _row("TSLA", c["reportingCik"], c["reportingName"], "2026-11-01", "2026-10-30") for c in names
            ],
            ("insider-trading/search", 1): [],
        },
        names=names,
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", reporting_name="musk elon", limit=None)
    assert result.metadata["reporting_ciks"][0] == "0001494730"  # exact match first
    assert len(result.metadata["reporting_ciks"]) == 10
    assert any("cap 10" in g["message"] for g in result.metadata["coverage"][0]["gaps"])
    search_calls = [c for c in stub.calls if c[0] == "insider-trading/search"]
    assert len({c[1]["cik"] for c in search_calls}) == 10 and all(c[1]["limit"] == 100 for c in search_calls)
    # The directory is read once (the endpoint ignores page).
    assert len([c for c in stub.calls if c[0] == "insider-trading/reporting-name"]) == 1
    # symbol narrows the trades of each CIK
    stub.calls.clear()
    api.fetch("equity.insider-trading", reporting_name="Musk", symbol="TSLA", limit=10)
    assert all(c[1].get("symbol") == "TSLA" for c in stub.calls if c[0] == "insider-trading/search")


async def test_reporting_cik_and_latest_routes(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    stub = CV(
        {
            ("insider-trading/search", 0): [_row("X", "7", "N", "2026-11-01", "2026-11-01")],
            ("insider-trading/latest", 0): [_row("Y", "8", "M", "2026-11-02", "2026-11-02")],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", reporting_cik="0001494730")
    assert stub.calls[0][0] == "insider-trading/search" and stub.calls[0][1]["cik"] == "0001494730"
    assert "symbol" not in stub.calls[0][1]
    stub.calls.clear()
    result = api.fetch("equity.insider-trading")
    assert stub.calls[0][0] == "insider-trading/latest" and result.metadata["page"]["limit"] == 200
    assert len(result.records) == 1


async def test_statistics_requires_symbol_and_sorts_by_year_quarter(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    stats = [
        {"symbol": "AAPL", "cik": "320193", "year": 2025, "quarter": 4, "acquiredTransactions": 1},
        {"symbol": "AAPL", "cik": "320193", "year": 2026, "quarter": 3, "acquiredTransactions": 2},
    ]
    stub = CV({("insider-trading/statistics", 0): stats})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    for bad in (
        {"statistics": True},
        {"statistics": True, "symbol": "AAPL", "after": "2026-01-01"},
        {"statistics": True, "symbol": "AAPL", "transaction_type": "S-Sale"},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.insider-trading", **bad)
    result = api.fetch("equity.insider-trading", symbol="AAPL", statistics=True)
    assert [(r.year, r.quarter) for r in result.records] == [(2026, 3), (2025, 4)]
    assert stub.calls[0][0] == "insider-trading/statistics" and stub.calls[0][1] == {"symbol": "AAPL"}


async def test_mutually_exclusive_selectors_fail_before_any_request(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    with pytest.raises(ParameterValidationError, match="mutually exclusive"):
        api.fetch("equity.insider-trading", reporting_name="A", reporting_cik="1")
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.insider-trading", reporting_name="A", page=0)
    assert stub.calls == []


async def test_latest_feed_filters_before_the_early_stop_count(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    """A purchase on page 1 is found when page 0 holds only sales and the caller asks for purchases with
    limit=1: the local filter runs before the early-stop count, and the match's filing day is read
    whole — page 1's last raw row still sits on that day, so page 2 is read to prove it (review F8,
    the same filing-day prefix rule as the search feed)."""
    stub = CV(
        {
            ("insider-trading/latest", 0): [_row("A", "1", "X", "2026-01-10", "2026-01-08") for _ in range(100)],
            ("insider-trading/latest", 1): [_row("B", "2", "Y", "2026-01-09", "2026-01-07", ttype="P-Purchase")],
            ("insider-trading/latest", 2): [],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", transaction_type="P-Purchase", limit=1)
    assert [r.symbol for r in result.records] == ["B"]
    assert len(stub.calls) == 3  # page 0 (no match), page 1 (the match), page 2 (the boundary day proved)


async def test_explicit_latest_page_is_the_upstream_page(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    """An explicit page without a selector reads that raw page of the latest feed (review F8)."""
    stub = CV({("insider-trading/latest", 5): [_row("A", "1", "X", "2026-01-10", "2026-01-08")]})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", page=5, limit=10)
    assert stub.calls[0][1]["page"] == 5 and [r.symbol for r in result.records] == ["A"]
    assert result.metadata["upstream_page"] == 5


async def test_reporting_name_directory_success_does_not_mask_a_failed_main_query(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """The reporting-name directory answers, every search request fails: the command is a redacted QueryError
    (zero main answers), never an empty success (review F8)."""
    stub = CV(
        {("insider-trading/search", 0): SourceHttpError("search failed", status_code=503)},
        names=[{"reportingCik": "1", "reportingName": "Musk Elon"}],
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    with pytest.raises(QueryError):
        api.fetch("equity.insider-trading", reporting_name="Musk Elon")


async def test_search_rows_map_the_link_and_cik_alternates(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    """``link`` -> filing_url and ``cik`` -> company_cik when the upstream prints the alternates (review F8)."""
    row = _row("A", "1", "X", "2026-01-10", "2026-01-08")
    row.pop("url")
    row.pop("companyCik")
    row["link"] = "https://sec/alt"
    row["cik"] = 320193
    stub = CV({("insider-trading/search", 0): [row], ("insider-trading/search", 1): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.insider-trading", symbol="A")
    assert result.records[0].filing_url == "https://sec/alt" and result.records[0].company_cik == "0000320193"
