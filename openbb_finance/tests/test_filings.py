"""``equity.filings``: routing, windows, acceptance instants, explicit pages (plan AC3)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from conftest import FakeRegistry
from openbb_finance.sources import convexvalue as cv

from openbb_finance import ParameterValidationError, api

pytestmark = pytest.mark.anyio


class CV:
    """Scripted ``cv.fetch_fmp``: records every call, answers per ``(endpoint, page)``."""

    def __init__(self, pages: dict[tuple[str, int], list[dict[str, Any]]]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, endpoint: str, **params: Any) -> Any:
        page = int(params.get("page") or 0)
        self.calls.append((endpoint, params))
        return self.pages.get((endpoint, page), [])


@pytest.fixture
def no_registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    import openbb_finance.models._routed as routed

    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


def _row(
    accepted: str, filed: str, form: str = "8-K", symbol: str = "AAPL", cik: str = "0000320193", link: str | None = None
) -> dict[str, Any]:
    return {
        "acceptedDate": accepted,
        "filingDate": filed,
        "formType": form,
        "symbol": symbol,
        "cik": cik,
        "link": link or f"https://sec/{accepted}/{form}",
        "finalLink": f"https://sec/{accepted}/{form}/doc.htm",
    }


async def test_lone_to_date_windows_are_365_and_90_closed_days(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    api.fetch("equity.filings", symbol="AAPL", to_date="2021-01-15")
    api.fetch("equity.filings", form_type="10-K", to_date="2021-01-15")
    (entity, p1), (form, p2) = stub.calls[0], stub.calls[-1]
    assert entity == "sec-filings-search/symbol" and p1["from"] == "2020-01-17" and p1["to"] == "2021-01-15"
    assert form == "sec-filings-search/form-type" and p2["from"] == "2020-10-18" and p2["to"] == "2021-01-15"
    assert (date(2021, 1, 15) - date(2020, 1, 17)).days + 1 == 365
    assert (date(2021, 1, 15) - date(2020, 10, 18)).days + 1 == 90
    assert p1["limit"] == 100 and p2["limit"] == 200 and p2["formType"] == "10-K"


async def test_routes_and_rejected_combinations(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    stub = CV({})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    api.fetch("equity.filings")
    api.fetch("equity.filings", cik="0000320193")
    api.fetch("equity.filings", has_financials=True)
    assert [c[0] for c in stub.calls] == [
        "sec-filings-8k",
        "sec-filings-search/cik",
        "sec-filings-financials",
    ]
    assert stub.calls[1][1]["cik"] == "0000320193"
    for bad in (
        {"symbol": "AAPL", "cik": "1"},
        {"symbol": "AAPL", "has_financials": True},
        {"has_financials": True, "form_type": "10-K"},
        {"page": 1, "offset": 5},
        {"from_date": "2026-02-01", "to_date": "2026-01-01"},
        {"page": True},
        {"limit": 0},
        {"offset": -1},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.filings", **bad)
    assert len(stub.calls) == 3  # nothing was dispatched for the rejected combinations


async def test_acceptance_day_filters_and_instant_keeps_time_across_pages(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """A filing accepted on D and filed on D+1 is found by to_date=D; two rows of the same accepted day keep
    their own ``accepted_at`` instants and compare on them in the tie."""
    rows = [
        _row("2026-01-15 09:30:00", "2026-01-16 00:00:00", form="8-K"),
        _row("2026-01-15 18:45:12", "2026-01-15 00:00:00", form="8-K", symbol="MSFT", cik="789019"),
        _row("2026-01-14 23:59:59", "2026-01-15 00:00:00", form="8-K", symbol="NVDA", cik="1045810"),
        _row("2026-01-16 00:00:01", "2026-01-16 00:00:00", form="8-K", symbol="TSLA", cik="1318605"),
    ]
    stub = CV({("sec-filings-search/form-type", 0): rows, ("sec-filings-search/form-type", 1): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "equity.filings", form_type="8-K", from_date="2026-01-15", to_date="2026-01-15", sort_by="accepted_date"
    )
    symbols = [r.symbol for r in result.records]
    assert symbols == ["MSFT", "AAPL"]  # tie on accepted_date resolved by the full instant, desc
    # The default sort is filing_date desc (unchanged from before the extension).
    default_sorted = api.fetch("equity.filings", form_type="8-K", from_date="2026-01-15", to_date="2026-01-15")
    assert [r.filing_date for r in default_sorted.records] == [date(2026, 1, 16), date(2026, 1, 15)]
    first = result.records[0]
    assert first.accepted_date == date(2026, 1, 15) and first.filing_date == date(2026, 1, 15)
    assert first.accepted_at.isoformat() == "2026-01-15T18:45:12+00:00"
    dumped = result.to_dicts()[1]
    assert dumped["accepted_at"] == "2026-01-15T09:30:00Z" and dumped["filing_date"] == "2026-01-16"
    # Both rows read to the chain's empty-page end: the exact total is proven.
    assert result.metadata["page"]["total"] == 2 and result.metadata["page"]["has_more"] is False


async def test_newer_filing_date_on_a_later_page_sorts_into_the_first_page(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    page0 = [_row(f"2026-01-{d:02d} 10:00:00", f"2026-01-{d:02d} 00:00:00", symbol="A", cik="1") for d in range(10, 15)]
    page1 = [
        _row("2026-01-09 10:00:00", "2026-03-01 00:00:00", symbol="LATE", cik="9")
    ]  # older acceptance, newer filing
    stub = CV({("sec-filings-search/symbol", 0): page0, ("sec-filings-search/symbol", 1): page1})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "equity.filings",
        symbol="A",
        sort_by="filing_date",
        sort_dir="desc",
        limit=3,
        from_date="2026-01-01",
        to_date="2026-01-31",
    )
    assert [r.symbol for r in result.records] == ["LATE", "A", "A"]
    assert result.records[0].filing_date == date(2026, 3, 1)
    assert len(stub.calls) == 3  # pages 0, 1, then the empty page 2


async def test_form_4_filter_finds_a_10k_on_a_later_page(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    page0 = [_row("2026-01-10 10:00:00", "2026-01-10 00:00:00", form="4", symbol="X", cik="1") for _ in range(100)]
    page1 = [_row("2026-01-09 10:00:00", "2026-01-09 00:00:00", form="10-K", symbol="X", cik="1")]
    stub = CV({("sec-filings-search/symbol", 0): page0, ("sec-filings-search/symbol", 1): page1})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.filings", symbol="X", form_type="10-K")
    assert [r.report_type for r in result.records] == ["10-K"]
    assert result.metadata["filtered"] == 1


async def test_early_stop_only_for_the_endpoints_own_order(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    """Acceptance desc stops once the UTC day of the last needed row is read whole; every other sort reads
    to the empty page. A page that only shares the boundary day proves nothing and the chain continues."""
    # Page 0: 100 rows all accepted on 2026-01-20 (the boundary day); page 1: the rest of that day
    # plus rows from 2026-01-19; pages 2.. : older days; page 5: empty.
    page0 = [
        _row(f"2026-01-20 {10 + i // 60:02d}:{i % 60:02d}:00", "2026-01-01 00:00:00", symbol=f"S{i}")
        for i in range(100)
    ]
    page1 = [_row(f"2026-01-20 09:{i:02d}:00", "2026-01-01 00:00:00", symbol=f"T{i}") for i in range(50)]
    page1 += [_row(f"2026-01-19 10:{i:02d}:00", "2026-01-01 00:00:00", symbol=f"U{i}") for i in range(50)]
    pages = {("sec-filings-search/symbol", 0): page0, ("sec-filings-search/symbol", 1): page1}
    for p in range(2, 5):
        pages[("sec-filings-search/symbol", p)] = [
            _row(f"2026-01-{18 - p:02d} 10:00:00", "2026-01-01 00:00:00", symbol=f"V{p}{i}") for i in range(100)
        ]
    stub = CV(pages)
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "equity.filings",
        symbol="AAPL",
        sort_by="accepted_date",
        sort_dir="desc",
        limit=50,
        from_date="2026-01-01",
        to_date="2026-01-31",
    )
    # Page 0 alone (all the boundary day) cannot prove the prefix: page 1 is read, which carries an
    # earlier day; the prefix stop fires there, so the rows behind it stay unread (total unknown).
    assert len(stub.calls) == 2 and result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"]
    assert all(r.accepted_date == date(2026, 1, 20) for r in result.records)
    assert [r.accepted_at for r in result.records] == sorted((r.accepted_at for r in result.records), reverse=True)
    stub.calls.clear()
    api.fetch(
        "equity.filings",
        symbol="AAPL",
        sort_by="symbol",
        sort_dir="asc",
        limit=50,
        offset=10,
        from_date="2026-01-01",
        to_date="2026-01-31",
    )
    assert len(stub.calls) == 6  # sorted: pages 0..4 then the empty page 5


async def test_same_day_rows_split_across_pages_are_both_returned(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    """Two rows accepted on the same UTC day at different instants, one per page: ``accepted_date`` ties,
    ``accepted_at`` keeps each instant, and the early stop reads page 1 before deciding (review F6)."""
    page0 = [_row("2026-01-15 09:00:00", "2026-01-15 00:00:00", symbol="EARLY")]
    page1 = [
        _row("2026-01-15 18:00:00", "2026-01-15 00:00:00", symbol="LATE"),
        _row("2026-01-14 10:00:00", "2026-01-14 00:00:00", symbol="OLD"),
    ]
    stub = CV(
        {
            ("sec-filings-search/symbol", 0): page0,
            ("sec-filings-search/symbol", 1): page1,
            ("sec-filings-search/symbol", 2): [],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "equity.filings", symbol="AAPL", sort_by="accepted_date", sort_dir="desc", limit=1, to_date="2026-01-15"
    )
    assert [r.symbol for r in result.records] == ["LATE"]  # the later instant of the same day wins
    assert result.records[0].accepted_date == date(2026, 1, 15)
    assert result.records[0].accepted_at.isoformat() == "2026-01-15T18:00:00+00:00"
    # The prefix stop fired on page 1: page 1 proved the prefix but left later pages unread.
    assert result.metadata["page"]["returned"] == 1 and result.metadata["page"]["total"] is None


async def test_explicit_page_is_one_raw_upstream_page(monkeypatch: pytest.MonkeyPatch, no_registry) -> None:
    page0 = [
        _row("2026-01-10 10:00:00", "2026-01-10 00:00:00", symbol="A"),
        _row("2026-01-09 10:00:00", "2026-01-09 00:00:00", symbol="B"),
    ]
    stub = CV({("sec-filings-search/form-type", 0): page0, ("sec-filings-search/form-type", 1): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.filings", form_type="8-K", page=0, limit=1, from_date="2026-01-01", to_date="2026-01-31")
    assert [r.symbol for r in result.records] == ["A"]
    assert result.metadata["upstream_page"] == 0 and result.metadata["omitted_on_page"] == 1
    assert result.metadata["page"] == {"offset": 0, "limit": 1, "returned": 1, "total": None, "has_more": False}
    assert stub.calls[0][1]["page"] == 0 and stub.calls[0][1]["limit"] == 1  # cross-market: the caller's size


async def test_explicit_entity_page_reads_the_raw_position_and_reports_unknown_total_after_a_local_filter(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """With a security the explicit page is read at its 100-row position whatever the caller's limit; a
    raw page that the local form filter empties has an unknown total, never 0 (review F7)."""
    page0 = [_row("2026-01-10 10:00:00", "2026-01-10 00:00:00", form="4", symbol="X", cik="1") for _ in range(3)]
    stub = CV({("sec-filings-search/symbol", 0): page0})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.filings", symbol="X", form_type="10-K", page=0, limit=1)
    assert result.records == [] and result.metadata["page"] == {
        "offset": 0,
        "limit": 1,
        "returned": 0,
        "total": None,
        "has_more": False,
    }
    assert stub.calls[0][1]["limit"] == 100 and stub.calls[0][1]["page"] == 0
    # A raw empty page 0 is the only case that proves a total of 0.
    stub2 = CV({("sec-filings-search/symbol", 0): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub2)
    empty = api.fetch("equity.filings", symbol="X", page=0)
    assert empty.records == [] and empty.metadata["page"]["total"] == 0


async def test_entity_mode_limit_none_reads_everything_and_offset_zero(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """With a security ``limit=None`` (the default) reads to the empty page within the budget (review F7)."""
    page0 = [
        _row(f"2026-01-10 {10 + i // 60:02d}:{i % 60:02d}:00", "2026-01-10 00:00:00", symbol="X", cik="1")
        for i in range(100)
    ]
    page1 = [_row(f"2026-01-09 10:{i:02d}:00", "2026-01-09 00:00:00", symbol="X", cik="1") for i in range(7)]
    stub = CV(
        {
            ("sec-filings-search/symbol", 0): page0,
            ("sec-filings-search/symbol", 1): page1,
            ("sec-filings-search/symbol", 2): [],
        }
    )
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch("equity.filings", symbol="X", from_date="2026-01-01", to_date="2026-01-31")
    assert len(result.records) == 107 and result.metadata["page"] == {
        "offset": 0,
        "limit": None,
        "returned": 107,
        "total": 107,
        "has_more": False,
    }
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.filings", symbol="X", limit=True)


async def test_accepted_date_is_the_utc_day_and_a_date_only_row_has_no_instant(
    monkeypatch: pytest.MonkeyPatch, no_registry
) -> None:
    """An explicit offset is honoured: the public ``accepted_date`` is the UTC day of the instant. A row the
    upstream prints as a date only keeps that date and has ``accepted_at=None`` (review F5)."""
    rows = [
        {
            "acceptedDate": "2026-01-15T23:30:00-05:00",
            "filingDate": "2026-01-16",
            "formType": "8-K",
            "symbol": "A",
            "cik": "1",
            "link": "l",
            "finalLink": "l/doc",
        },
        {
            "acceptedDate": "2026-01-14",
            "filingDate": "2026-01-15",
            "formType": "8-K",
            "symbol": "B",
            "cik": "2",
            "link": "m",
            "finalLink": "m/doc",
        },
    ]
    stub = CV({("sec-filings-search/form-type", 0): rows, ("sec-filings-search/form-type", 1): []})
    monkeypatch.setattr(cv, "fetch_fmp", stub)
    result = api.fetch(
        "equity.filings", form_type="8-K", from_date="2026-01-14", to_date="2026-01-16", sort_by="accepted_date"
    )
    first, second = result.records
    assert first.accepted_at.isoformat() == "2026-01-16T04:30:00+00:00" and first.accepted_date == date(2026, 1, 16)
    assert second.accepted_at is None and second.accepted_date == date(2026, 1, 14)
    # The window is applied on the UTC day: to_date=2026-01-15 finds the offset row (accepted 01-16 UTC? no: it is
    # excluded) — and to_date=2026-01-16 finds it.
    stub.calls.clear()
    r2 = api.fetch("equity.filings", form_type="8-K", to_date="2026-01-15", sort_by="accepted_date")
    assert [r.symbol for r in r2.records] == ["B"]
