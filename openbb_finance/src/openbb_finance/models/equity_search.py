"""Equity search: routed sources (schwab → tdx → tickflow → eastmoney → akshare) with ConvexValue as the
last fallback, or the explicit ``mode=directory`` over the CV ``stock-list`` snapshot.

- ``mode=search`` (default): the existing precedence order, then ConvexValue ``search-symbol`` /
  ``search-name`` as the **last** fallback (``is_symbol`` selects the path). A blank keyword skips CV
  without a request (the search endpoints answer the whole directory for it). The first source with
  results wins and its relevance order is kept.
- ``mode=directory``: ConvexValue ``stock-list`` fetched once, filtered locally on the keyword
  (``is_symbol``: symbol prefix / exact; otherwise substring on symbol or name), sorted by symbol then
  name and paged with ``offset``/``limit`` (``limit=None`` = to the end). An empty keyword is the whole
  directory.
"""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_search import EquitySearchData, EquitySearchQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models import _directory
from openbb_finance.models._coverage import ExtractedRows
from openbb_finance.models._routed import collector_from, first_source_with_data, resolve_registry
from openbb_finance.models._transforms import require_non_negative_int, require_positive_int_or_none

#: schwab first unconditionally: non-ASCII queries short-circuit inside
#: SchwabSource (returns [] without a request), so CJK search cost is zero.
EQUITY_SEARCH_SOURCES: tuple[str, ...] = ("schwab", "tdx", "tickflow", "eastmoney", "akshare", "convexvalue")


class FinanceEquitySearchQueryParams(EquitySearchQueryParams):
    """Equity search query."""

    mode: Literal["search", "directory"] = Field(
        default="search",
        description="search (default: routed sources with ConvexValue as the last fallback, relevance order) or "
        "directory (the whole ConvexValue stock-list snapshot filtered locally, sorted by symbol then name).",
    )
    limit: int | None = Field(
        default=None,
        description="Max records. directory: after the symbol/name sort (None = to the end); search: applied to the "
        "winning source's relevance order.",
    )
    offset: int = Field(
        default=0, ge=0, description="Rows to skip (directory: after sorting; search: within the source's order)."
    )


class FinanceEquitySearchData(EquitySearchData):
    """Finance equity search data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("equity.search", "股票搜索（多源回退路由，ConvexValue 末位回退；mode=directory 读取 CV 股票目录）")
class FinanceEquitySearchFetcher(Fetcher[FinanceEquitySearchQueryParams, list[FinanceEquitySearchData]]):
    """Fetcher for equity search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEquitySearchQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceEquitySearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEquitySearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> Any:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        if query.mode == "directory":
            return await _read_directory(registry, query, collector)
        winner: list[str] = []
        rows = list(
            await first_source_with_data(
                registry.ordered_by_names(list(EQUITY_SEARCH_SOURCES)),
                "fetch_equity_search",
                query.query,
                is_symbol=query.is_symbol,
                collector=collector,
                winner=winner,
            )
        )
        if winner and winner[0] == "convexvalue":
            # The CV search page caps at SEARCH_PAGE_SIZE upstream: a full page has an unknown total and
            # ``has_more`` only means "more rows can be read from this snapshot" (the plan's search rule).
            from openbb_finance.models._directory import search_page_metadata
            from openbb_finance.models._fmp_paging import SEARCH_PAGE_SIZE

            meta = search_page_metadata(rows, offset=query.offset, limit=query.limit, upstream_cap=SEARCH_PAGE_SIZE)
            return ExtractedRows(rows[query.offset : None if query.limit is None else query.offset + query.limit], meta)
        return rows[query.offset : None if query.limit is None else query.offset + query.limit]

    @staticmethod
    def transform_data(
        query: FinanceEquitySearchQueryParams,
        data: Any,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        if isinstance(data, dict):  # directory snapshot slice
            rows = data["rows"]
            records = [FinanceEquitySearchData.model_validate(item) for item in rows]
            return AnnotatedResult(result=records, metadata=dict(data["meta"]))
        meta = dict(getattr(data, "metadata", {}) or {})
        records = [FinanceEquitySearchData.model_validate(item) for item in data]
        if meta:  # a CV search page: its completeness metadata survives the slice
            return AnnotatedResult(result=records, metadata=meta)
        return records


async def _read_directory(registry: Any, query: FinanceEquitySearchQueryParams, collector: Any) -> dict[str, Any]:
    from openbb_finance.errors import QueryError

    source = next((s for s in registry.ordered_by_names(["convexvalue"]) if hasattr(s, "fetch_directory")), None)
    if source is None:
        raise QueryError.from_source(
            "convexvalue", "convexvalue is not enabled; mode=directory needs it (configure the API key)"
        )
    try:
        snapshot, coverage_meta = await _directory.read_directory_snapshot(source, "stock", collector=collector)
    except Exception as exc:  # noqa: BLE001
        raise QueryError.from_exception(exc, source="convexvalue") from exc
    rows = _directory.filter_directory(snapshot, query.query, is_symbol=query.is_symbol)
    page_rows, meta = _directory.slice_directory(
        rows, offset=query.offset, limit=query.limit, complete=not coverage_meta.get("truncated")
    )
    meta.update(coverage_meta)  # a snapshot with malformed rows says so (coverage + truncated + total unknown)
    return {"rows": page_rows, "meta": meta}


__all__ = ["FinanceEquitySearchData", "FinanceEquitySearchFetcher", "FinanceEquitySearchQueryParams"]
