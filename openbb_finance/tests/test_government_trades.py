"""``government.trades``: chambers, merged global paging, explicit pages (plan AC3)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from conftest import FakeRegistry
from openbb_finance.sources import convexvalue as cv
from openbb_finance.sources.base import SourceHttpError

from openbb_finance import ParameterValidationError, api

pytestmark = pytest.mark.anyio


class CV:
    def __init__(self, pages: dict[tuple[str, int], list[dict[str, Any]]]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        self.calls.append((endpoint, params))
        answer = self.pages.get((endpoint, int(params.get("page") or 0)), [])
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def no_registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    import openbb_finance.models._routed as routed

    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


def _row(chamber: str, symbol: str, tx: str, disc: str, i: int = 0, gains: str = "False") -> dict[str, Any]:
    return {
        "symbol": symbol,
        "transactionDate": tx,
        "disclosureDate": disc,
        "type": "Purchase",
        "amount": "$1,001 - $15,000",
        "assetDescription": f"{symbol} - Common Stock",
        "assetType": "Stock",
        "capitalGainsOver200USD": gains,
        "owner": "Self",
        "office": f"Senator {i}",
        "lastName": f"Senator {i}",
        "firstName": "A",
        "district": "",
        "link": f"https://{chamber}/{i}",
        "senateID": f"S{i}",
        "comment": "",
    }


async def test_default_is_senate_latest_and_keeps_original_fields(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    row = _row("senate", "AAPL", "2026-10-21", "2026-11-04", gains="True")
    stub = CV({("senate-latest", 0): [row], ("senate-latest", 1): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("government.trades")
    (endpoint, params), (endpoint2, _) = stub.calls
    assert endpoint == "senate-latest" and params["limit"] == 250 and "symbol" not in params
    assert endpoint2 == "senate-latest"
    rec = result.records[0]
    assert rec.date == date(2026, 10, 21) and rec.disclosure_date == date(2026, 11, 4)
    assert rec.link == "https://senate/0" and rec.capital_gains_over_200_usd is True
    assert rec.chamber == "senate" and rec.representative == "Senator 0"
    assert result.metadata["page"]["total"] == 1


async def test_symbol_routes_to_each_chamber_trades(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    api.fetch("government.trades", symbol="AAPL", chamber="house")
    api.fetch("government.trades", symbol="AAPL", chamber="all")
    assert [c[0] for c in stub.calls] == ["house-trades", "senate-trades", "house-trades"]
    assert all(c[1]["limit"] == 100 and c[1]["symbol"] == "AAPL" for c in stub.calls)


async def test_two_chambers_same_day_across_pages_equals_full_merge_then_slice(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """Non-monotonic transaction dates and same-day rows split across chambers/pages: the result equals the
    complete merged order sliced at the global offset."""
    senate_p0 = [_row("senate", f"S{i}", "2026-11-0" + str(1 + i % 5), "2026-11-2" + str(i % 9), i) for i in range(100)]
    senate_p1 = [_row("senate", "S-LATE", "2026-10-01", "2026-11-01", 99)]  # older disclosure on a later page
    house_p0 = [_row("house", f"H{i}", "2026-11-0" + str(5 - i % 5), "2026-11-1" + str(i % 9), i) for i in range(50)]
    stub = CV({("senate-trades", 0): senate_p0, ("senate-trades", 1): senate_p1, ("house-trades", 0): house_p0})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    full = api.fetch(
        "government.trades", symbol="X", chamber="all", sort_by="transaction_date", sort_dir="desc", limit=1000
    )
    expected = [(r.chamber, r.symbol, r.date) for r in full.records]
    assert len(expected) == 151
    stub.calls.clear()
    sliced = api.fetch(
        "government.trades", symbol="X", chamber="all", sort_by="transaction_date", sort_dir="desc", limit=40, offset=20
    )
    assert [(r.chamber, r.symbol, r.date) for r in sliced.records] == expected[20:60]
    assert sliced.metadata["page"]["total"] == 151 and sliced.metadata["page"]["has_more"] is True


async def test_explicit_page_merges_both_chambers_and_reports_omitted(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """page=0, limit=1 with one row per chamber -> one row, omitted_on_page=1; page=1 reads each next page."""
    stub = CV(
        {
            ("senate-trades", 0): [_row("senate", "A", "2026-11-01", "2026-11-05", 0)],
            ("house-trades", 0): [_row("house", "B", "2026-11-02", "2026-11-03", 1)],
            ("senate-trades", 1): [_row("senate", "C", "2026-10-01", "2026-11-06", 2)],
            ("house-trades", 1): [_row("house", "D", "2026-10-05", "2026-11-07", 3)],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("government.trades", symbol="X", chamber="all", page=0, limit=1, sort_by="transaction_date")
    assert [(r.chamber, r.symbol) for r in result.records] == [("house", "B")]
    assert result.metadata["omitted_on_page"] == 1
    assert result.metadata["chamber_page_size"] == {"senate": 1, "house": 1}  # the caller's size passes through
    assert result.metadata["upstream_page"] == 0
    result = api.fetch("government.trades", symbol="X", chamber="all", page=1, limit=1, sort_by="transaction_date")
    assert [(r.chamber, r.symbol) for r in result.records] == [("house", "D")]
    assert [c[0] for c in stub.calls[-2:]] == ["senate-trades", "house-trades"] and all(
        c[1]["page"] == 1 for c in stub.calls[-2:]
    )


async def test_global_offset_continues_the_merged_order_with_and_without_symbol(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    pages = {
        ("senate-trades", 0): [_row("senate", "A", "2026-11-03", "2026-11-05", 0)],
        ("house-trades", 0): [_row("house", "B", "2026-11-02", "2026-11-03", 1)],
        ("senate-latest", 0): [_row("senate", "A", "2026-11-03", "2026-11-05", 0)],
        ("house-latest", 0): [_row("house", "B", "2026-11-02", "2026-11-03", 1)],
    }
    stub = CV(pages)
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    for kwargs in ({"symbol": "X"}, {}):
        first = api.fetch("government.trades", chamber="all", limit=1, offset=0, sort_by="transaction_date", **kwargs)
        second = api.fetch("government.trades", chamber="all", limit=1, offset=1, sort_by="transaction_date", **kwargs)
        assert [r.symbol for r in first.records] == ["A"] and [r.symbol for r in second.records] == ["B"]
        assert first.metadata["page"]["has_more"] is True and second.metadata["page"]["has_more"] is False


async def test_parameter_rules(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    for bad in (
        {"chamber": "president"},
        {"page": 1, "offset": 3},
        {"limit": True},
        {"limit": 1001},
        {"offset": -1},
        {"symbol": "X", "page": True},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("government.trades", **bad)
    assert stub.calls == []
    # symbol + single chamber keeps limit=None (read everything); the cross-market feeds force paging.
    result = api.fetch("government.trades", symbol="X", chamber="senate", limit=None)
    assert result.metadata["page"]["limit"] is None
    result = api.fetch("government.trades", chamber="all", limit=None)
    assert result.metadata["page"]["limit"] == 200


async def test_early_stop_reads_the_whole_disclosure_day_across_pages(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """Disclosure desc stops once the disclosure day of the last needed row is read whole: a page that only
    shares the boundary day is followed by the next page (review F6)."""
    page0 = [_row("senate", "A", "2026-01-10", "2026-01-20", i=i) for i in range(100)]
    page1 = [_row("senate", "B", "2026-01-11", "2026-01-20", i=i) for i in range(10)]
    page1 += [_row("senate", "C", "2026-01-01", "2026-01-19", i=i) for i in range(3)]
    stub = CV(
        {
            ("senate-trades", 0): page0,
            ("senate-trades", 1): page1,
            ("senate-trades", 2): [],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "government.trades", chamber="senate", symbol="A,B,C", sort_by="disclosure_date", sort_dir="desc", limit=5
    )
    assert len(stub.calls) == 2  # page 0 shares only the boundary day: page 1 is needed
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True


async def test_all_chambers_with_a_symbol_and_limit_none_reads_the_merged_list(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """chamber=all + symbol + limit=None (default): both chambers' trades are paged within the budget and
    merged (offset must be 0); a given limit turns on the forced global paging (review F7)."""
    stub = CV(
        {
            ("senate-trades", 0): [_row("senate", "AAPL", "2026-01-10", "2026-01-20")],
            ("senate-trades", 1): [],
            ("house-trades", 0): [_row("house", "AAPL", "2026-01-11", "2026-01-21")],
            ("house-trades", 1): [],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("government.trades", chamber="all", symbol="AAPL")
    assert [r.chamber for r in result.records] == ["house", "senate"]  # transaction date desc
    assert result.metadata["page"] == {"offset": 0, "limit": None, "returned": 2, "total": 2, "has_more": False}
    with pytest.raises(ParameterValidationError):
        api.fetch("government.trades", chamber="all", symbol="AAPL", offset=1)
    with pytest.raises(ParameterValidationError):
        api.fetch("government.trades", chamber="all", symbol="AAPL", limit=0)


async def test_explicit_page_keeps_the_answering_chamber_when_the_other_fails(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """An explicit two-chamber page: one chamber's 502 leaves the sibling's page in the result with a gap;
    the total is 0 only when every raw first page is legitimately empty (review F7)."""
    stub = CV(
        {
            ("senate-latest", 0): [_row("senate", "A", "2026-01-10", "2026-01-20")],
            ("house-latest", 0): SourceHttpError("ConvexValue house-latest returned HTTP 502", status_code=502),
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("government.trades", chamber="all", page=0, limit=5)
    assert [r.symbol for r in result.records] == ["A"]
    assert result.metadata["page"]["total"] is None and result.metadata["coverage"][0]["status"] == "partial"
    empty = CV({("senate-latest", 0): [], ("house-latest", 0): []})
    monkeypatch.setattr(cv, "fetch_fmp", empty)
    result = api.fetch("government.trades", chamber="all", page=0, limit=5)
    assert result.records == [] and result.metadata["page"]["total"] == 0
