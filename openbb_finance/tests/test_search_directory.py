"""``equity.search`` / ``etf.search`` directory mode and CV fallback; ``index.available`` CV fallback (plan AC2/AC5)."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import FakeRegistry, FakeSource
from openbb_finance.sources import convexvalue as cv

from openbb_finance import ParameterValidationError, QueryError, api

pytestmark = pytest.mark.anyio


class CVSource:
    """ConvexValue registry source: scripted search / directory / index-list answers, call log."""

    name = "convexvalue"
    enabled = True

    def __init__(
        self,
        *,
        search: list[dict[str, Any]] | None = None,
        directory: list[dict[str, Any]] | None = None,
        indices: list[dict[str, Any]] | None = None,
    ) -> None:
        self.search = search or []
        self.directory = directory or []
        self.indices = indices or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def fetch_equity_search(self, query: str, is_symbol: bool | None = None) -> list[dict[str, Any]]:
        from openbb_finance.sources.convexvalue_source import ConvexValueSource

        self.calls.append(("search", {"query": query, "is_symbol": is_symbol}))
        # The real adapter: route through fetch_fmp (stubbed below) so the endpoint choice is exercised.
        source = ConvexValueSource.__new__(ConvexValueSource)
        return await ConvexValueSource.fetch_equity_search(source, query, is_symbol)

    async def fetch_directory(self, kind: str) -> list[dict[str, Any]]:
        self.calls.append(("directory", {"kind": kind}))
        return self.directory

    async def fetch_index_list(self) -> list[dict[str, Any]]:
        self.calls.append(("index-list", {}))
        return self.indices


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    import openbb_finance.models._routed as routed

    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


async def test_plain_search_uses_cv_as_last_fallback_by_is_symbol_and_skips_blank_keywords(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_fetch_fmp(endpoint: str, **params: Any) -> Any:
        seen.append((endpoint, params))
        return [{"symbol": "AAPL", "name": "Apple Inc."}]

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    empty = FakeSource("schwab", data=[])
    registry.sources["schwab"] = empty
    registry.sources["convexvalue"] = CVSource()
    result = api.fetch("equity.search", query="apple")
    assert seen == [("search-name", {"query": "apple", "limit": 500})]
    assert [(r.symbol, r.name, r.source) for r in result.records] == [("AAPL", "Apple Inc.", "convexvalue")]
    seen.clear()
    api.fetch("equity.search", query="AAPL", is_symbol=True)
    assert seen[0][0] == "search-symbol"
    seen.clear()
    registry.sources["convexvalue"] = CVSource()
    result = api.fetch("equity.search", query="   ")
    assert seen == []  # blank keyword: no CV request at all
    assert result.records == [] and "source_errors" not in result.metadata


async def test_plain_search_keeps_the_earlier_source_when_it_has_data(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    async def fail(*a, **k):
        raise AssertionError("CV must not be requested when an earlier source answered")

    monkeypatch.setattr(cv, "fetch_fmp", fail)
    registry.sources["tdx"] = FakeSource(
        "tdx", data=[{"symbol": "600519.XSHG", "name": "贵州茅台"}], methods=("fetch_equity_search",)
    )
    registry.sources["convexvalue"] = CVSource()
    result = api.fetch("equity.search", query="茅台")
    assert [r.symbol for r in result.records] == ["600519.XSHG"]


async def test_search_page_cap_marks_total_unknown(monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry) -> None:
    async def fake_fetch_fmp(endpoint: str, **params: Any) -> Any:
        return [{"symbol": f"S{i:04d}", "name": f"Co {i}"} for i in range(500)]

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    registry.sources["convexvalue"] = CVSource()
    # A full CV search page (500 upstream) has an unknown total: the caller slices it with offset/limit and
    # ``has_more`` only means more rows can be read from this snapshot (the plan's 500-cap rule).
    result = api.fetch("equity.search", query="co")
    assert len(result.records) == 500
    assert result.metadata["page"]["total"] is None and result.metadata["upstream_cap"] == 500
    tail = api.fetch("equity.search", query="co", offset=400, limit=200)
    assert len(tail.records) == 100 and tail.metadata["page"] == {
        "offset": 400,
        "limit": 200,
        "returned": 100,
        "total": None,
        "has_more": False,
    }
    past = api.fetch("equity.search", query="co", offset=500)
    assert past.records == [] and past.metadata["page"] == {
        "offset": 500,
        "limit": None,
        "returned": 0,
        "total": None,
        "has_more": False,
    }


def _directory(n: int) -> list[dict[str, Any]]:
    return [{"symbol": f"Z{i:05d}", "name": f"Company {i:05d}"} for i in range(n)]


async def test_directory_mode_pages_a_fixed_snapshot_past_row_2000_to_the_end(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    registry.sources["convexvalue"] = CVSource(directory=_directory(2500))
    first = api.fetch("equity.search", query="", mode="directory", limit=1000)
    assert [c for c in registry.sources["convexvalue"].calls] == [("directory", {"kind": "stock"})]
    assert len(first.records) == 1000 and first.metadata["page"] == {
        "offset": 0,
        "limit": 1000,
        "returned": 1000,
        "total": 2500,
        "has_more": True,
    }
    second = api.fetch("equity.search", query="", mode="directory", limit=1000, offset=1000)
    third = api.fetch("equity.search", query="", mode="directory", limit=1000, offset=2000)
    assert len(second.records) == 1000 and len(third.records) == 500 and third.metadata["page"]["has_more"] is False
    symbols = [r.symbol for r in [*first.records, *second.records, *third.records]]
    assert symbols == sorted(symbols) and len(set(symbols)) == 2500
    # The snapshot is fetched once per call (one request), never per page of the result.
    assert len(registry.sources["convexvalue"].calls) == 3
    everything = api.fetch("equity.search", query="", mode="directory")
    assert len(everything.records) == 2500 and everything.metadata["page"]["limit"] is None


async def test_directory_keyword_filters_on_symbol_or_name(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    registry.sources["convexvalue"] = CVSource(
        directory=[
            {"symbol": "AAPL", "name": "Apple Inc."},
            {"symbol": "APC.DE", "name": "Apple Inc."},
            {"symbol": "MSFT", "name": "Microsoft"},
            {"symbol": "AAPL.BA", "name": "Apple Something"},
        ]
    )
    result = api.fetch("equity.search", query="apple", mode="directory")
    assert [r.symbol for r in result.records] == ["AAPL", "AAPL.BA", "APC.DE"]  # symbol then name, stable
    result = api.fetch("equity.search", query="aapl", mode="directory", is_symbol=True)
    assert [r.symbol for r in result.records] == ["AAPL", "AAPL.BA"]


async def test_directory_mode_parameter_rules_and_missing_source(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    for bad in ({"query": "a", "limit": True}, {"query": "a", "offset": -1}):
        with pytest.raises(ParameterValidationError):
            api.fetch("equity.search", **bad)
    # Plain search applies limit/offset to the winning source's relevance order.
    registry.sources["tdx"] = FakeSource(
        "tdx", data=[{"symbol": f"S{i}", "name": f"N{i}"} for i in range(5)], methods=("fetch_equity_search",)
    )
    result = api.fetch("equity.search", query="n", limit=2, offset=1)
    assert [r.symbol for r in result.records] == ["S1", "S2"]
    with pytest.raises(QueryError, match="convexvalue"):
        api.fetch("equity.search", query="", mode="directory")


async def test_etf_search_directory_and_default_route(monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry) -> None:
    registry.sources["convexvalue"] = CVSource(
        directory=[{"symbol": "SPY", "name": "SPDR S&P 500"}, {"symbol": "VOO", "name": "Vanguard S&P 500"}]
    )
    registry.sources["eastmoney"] = FakeSource(
        "eastmoney", data=[{"symbol": "510300.XSHG", "name": "沪深300ETF"}], methods=("fetch_etf_search",)
    )
    result = api.fetch("etf.search", query="500")
    assert [r.symbol for r in result.records] == ["510300.XSHG"]  # default route unchanged: Eastmoney only
    assert registry.sources["convexvalue"].calls == []
    result = api.fetch("etf.search", query="s&p", mode="directory", limit=1)
    assert [r.symbol for r in result.records] == ["SPY"] and result.metadata["page"]["total"] == 2
    assert registry.sources["convexvalue"].calls == [("directory", {"kind": "etf"})]


async def test_index_available_falls_back_to_cv_then_static(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry
) -> None:
    registry.sources["tickflow"] = FakeSource(
        "tickflow", error=RuntimeError("down"), methods=("fetch_available_indices",)
    )
    registry.sources["convexvalue"] = CVSource(
        indices=[{"symbol": "^GSPC", "name": "S&P 500", "exchange": "INDEX", "currency": "USD"}]
    )
    result = api.fetch("index.available")
    symbols = [r.symbol for r in result.records]
    assert "^GSPC" in symbols and "NDX" in symbols  # CV rows merged with the static catalogue by symbol
    assert [e["source"] for e in result.metadata["source_errors"]] == ["tickflow"]
    registry.sources["convexvalue"] = CVSource(indices=[])
    result = api.fetch("index.available")
    assert "^GSPC" not in [r.symbol for r in result.records]  # empty CV answer: static catalogue only
