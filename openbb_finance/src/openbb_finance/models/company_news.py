"""Company news: Finnhub + FMP (US, tagged) and Futu keyword search (HK/CN), or the market feed.

Route by the listing market of ``symbol``:

- **US** — Finnhub ``company-news`` and FMP ``news/stock?symbols=``; both tag
  the article with the security (``match=symbol``).
- **HK / CN** — Futu keyword search on the plain digits (``00700.HK`` ->
  ``00700``, ``000001.XSHE`` -> ``000001``). ``symbols`` holds only the tags
  the provider attached to the article (never the query code); the row is
  flagged ``_meta.match=keyword`` because a search hit is not a provider tag.
- **no symbol** — FMP ``news/stock-latest``: the whole market's stock news
  (``match=market_feed``).

Rows are a whole-row union: the same UTC publication day **and** the same
full title is one article (a URL is deliberately not an identity here: one
link can carry different articles, so two different headlines under one URL
both stay) and the first source's row (finnhub, convexvalue, futunn) survives
with every field. ``limit`` applies afterwards. ``publisher`` is the outlet;
``source`` is the data vendor.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.company_news import CompanyNewsData, CompanyNewsQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extraction_metadata
from openbb_finance.models._news import (
    NEWS_PRECEDENCE,
    coverage_metadata,
    fetch_finnhub,
    fetch_fmp_news,
    fetch_futu_news,
    union_news,
)
from openbb_finance.models._paging import ACTIVE_BUDGET, ACTIVE_STOPPED, NewsBudget, StoppedFlag
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import (
    page_metadata,
    page_window,
    record_fields,
    require_bounded_limit,
    require_non_negative_int,
)
from openbb_finance.models._windows import (
    DEFAULT_NEWS_LIMIT,
    DEFAULT_NEWS_WINDOW_DAYS,
    MAX_NEWS_LIMIT,
    resolve_news_window,
)
from openbb_finance.sources.base import infer_market


class FinanceCompanyNewsQueryParams(CompanyNewsQueryParams):
    """Company news query.

    Date defaults are resolved by the library on UTC calendar days, so Python,
    the CLI and ``batch`` send identical upstream boundaries: a missing
    ``start_date`` means the week ending on ``end_date`` (or UTC today).
    """

    symbol: str | None = Field(
        default=None,
        description="Symbol to read news for. US tickers query Finnhub and FMP; HK/CN codes (00700.HK, "
        "000001.XSHE) are searched by their plain digits on Futu. Omit for the whole-market stock news feed.",
    )
    kind: Literal["news", "press-releases"] = Field(
        default="news",
        description="news (default: the Finnhub + FMP union / Futu keyword search) or press-releases "
        "(FMP news/press-releases[-latest] through ConvexValue only).",
    )
    start_date: dateType | None = Field(
        default=None,
        description="Start date (inclusive, UTC publication day). With a symbol: defaults to the 7-day window "
        "ending on end_date (D-6..D, or the last 7 UTC days). Without a symbol (market feed): no date at all "
        "returns the provider's latest page; a lone end_date D asks for D only.",
    )
    end_date: dateType | None = Field(
        default=None,
        description="End date (inclusive, UTC publication day). Default: UTC today.",
    )
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=f"Max records returned (after merging and de-duplicating every source); default "
        f"{DEFAULT_NEWS_LIMIT}, at most {MAX_NEWS_LIMIT}. Page through with offset.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=MAX_NEWS_LIMIT,
        description="Rows to skip after merging and de-duplicating (page through with limit).",
    )


class FinanceCompanyNewsData(CompanyNewsData):
    """One article from a single source (whole row), with the library's routing metadata."""

    date: Any = Field(description="Publication instant, UTC.")
    source: str = Field(description="Data source of this whole row: finnhub / convexvalue / futunn.")
    publisher: str | None = Field(
        default=None,
        description="Publishing outlet as the source reports it (distinct from `source`, the data vendor).",
    )
    symbols: str | None = Field(
        default=None,
        description="Comma-separated security codes the provider attached to the article (never the query "
        "keyword). Why the row matched is `_meta.match`.",
    )


def route_company_news(registry: Any, symbol: str | None, kind: str = "news") -> list[Any]:
    """Enabled, capable sources for the listing market of *symbol* (or the market feed).

    ``kind=press-releases`` is a ConvexValue-only feed: the other sources have no such capability.
    """
    if kind == "press-releases":
        names = ("convexvalue",)
    elif symbol:
        names = ("finnhub", "convexvalue") if infer_market(symbol) == "us" else ("futunn",)
    else:
        names = ("convexvalue",)
    ordered = registry.ordered_by_names(list(names))
    return [s for s in ordered if hasattr(s, "fetch_news_page") or hasattr(s, "fetch_news")]


@command(
    "news.company",
    "公司新闻（美股 Finnhub + FMP 并集，中港富途关键词搜索，省略 symbol 取全市场；kind=press-releases 公告）",
)
class FinanceCompanyNewsFetcher(Fetcher[FinanceCompanyNewsQueryParams, list[FinanceCompanyNewsData]]):
    """Fetcher for multi-source merged company news."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceCompanyNewsQueryParams:
        # An omitted / None start_date stays None on the model (the CLI/batch defaults stay identical);
        # resolve_news_window only rejects a reversed window here, before any request.
        # Check the raw value: pydantic would coerce True -> 1 before the model sees it.
        params = dict(params)
        params["limit"] = require_bounded_limit(params.get("limit"), default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        query = FinanceCompanyNewsQueryParams(**params)
        resolve_news_window(query.start_date, query.end_date)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceCompanyNewsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        # The market feed is a current snapshot upstream: a lone end_date asks for that day.
        start, end = resolve_news_window(
            query.start_date, query.end_date, days=DEFAULT_NEWS_WINDOW_DAYS if query.symbol else 1
        )
        # The market feed without any date is the provider's latest page, kept whole (no "today only" filter).
        snapshot = query.symbol is None and query.start_date is None and query.end_date is None
        sources = route_company_news(registry, query.symbol, query.kind)
        # Only the new press-releases feed carries the single-source rule; the default union keeps its
        # original semantics (no enabled source = the empty union, a failed source = the others' rows).
        cv_only = query.kind == "press-releases"
        if not sources and cv_only:
            raise QueryError.from_exception(
                RuntimeError(
                    f"the {query.kind!r} feed is served by ConvexValue only and that source is not "
                    "available (no CV_API_KEY, or the source is disabled)"
                ),
                source="convexvalue",
            )
        coverages: dict[str, SourceCoverage] = {}
        # A row cap is only safe with one source: a union re-sorts on the winning source's instant
        # (a duplicate collapses onto the higher-priority row), so "the newest k of this source" is
        # not "the rows it contributes to the merged page". One source has no such re-ordering.
        max_rows = query.offset + query.limit if len(sources) == 1 else None

        async def fetch(source: Any) -> list[dict[str, Any]]:
            if hasattr(source, "fetch_news_page"):
                coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
                return await fetch_fmp_news(
                    source,
                    symbol=query.symbol,
                    start=start,
                    end=end,
                    world=False,
                    coverage=coverage,
                    snapshot=snapshot,
                    max_rows=max_rows,
                    feed="press-releases" if query.kind == "press-releases" else "stock",
                )
            if source.name == "finnhub":
                return await fetch_finnhub(source, symbol=query.symbol, start=start, end=end, world=False)
            coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
            return await fetch_futu_news(
                source,
                symbol=query.symbol,
                start=start,
                end=end,
                world=False,
                coverage=coverage,
            )

        news_budget = NewsBudget()  # one budget for the whole command: requests, retries included
        token = ACTIVE_BUDGET.set(news_budget)
        stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
        try:
            rows = await union_news(sources, fetch, collector=collector, coverage=coverages, budget=news_budget)
        finally:
            ACTIVE_STOPPED.reset(stopped_token)
            ACTIVE_BUDGET.reset(token)
        if news_budget.interrupted:
            # A read was actually cut short (a refused request, a cap, an uncovered window). A budget
            # that merely reached zero on the last successful request is a complete read.
            for coverage in coverages.values():
                coverage.truncated = True
        if query.kind == "press-releases":
            # ConvexValue-only feed: every main request failing is a redacted QueryError, never an empty success.
            paging.require_complete_or_raise(
                coverages.get("convexvalue") or SourceCoverage("convexvalue"), source="convexvalue"
            )
        start_i, end_i = page_window(len(rows), offset=query.offset, limit=query.limit)
        meta = coverage_metadata(coverages)
        meta["page"] = page_metadata(
            len(rows),
            start_i,
            end_i,
            offset=query.offset,
            limit=query.limit,
            max_offset=MAX_NEWS_LIMIT,
            truncated=any(c.truncated for c in coverages.values()),
        )
        return ExtractedRows(rows[start_i:end_i], meta)

    @staticmethod
    def transform_data(
        query: FinanceCompanyNewsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceCompanyNewsData]:
        del kwargs
        records = [_to_record(row) for row in data]  # the window was cut at extraction
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


def _to_record(row: dict[str, Any]) -> FinanceCompanyNewsData:
    # ``_meta.duplicates`` names the sources collapsed into this row.
    return FinanceCompanyNewsData(**record_fields(FinanceCompanyNewsData, row))


__all__ = ["NEWS_PRECEDENCE", "FinanceCompanyNewsFetcher", "FinanceCompanyNewsQueryParams", "FinanceCompanyNewsData"]
