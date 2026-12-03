"""World news: Finnhub general headlines + FMP general news + Futu Chinese flash news.

Three sources contribute whole rows; the same effective article URL is one
article and the first source's row survives (finnhub -> convexvalue -> futunn).
Rows without a URL are all kept. Finnhub's ``/news?category=general`` and
Futu's flash list are current snapshots filtered on the UTC day; FMP
``news/general-latest`` is paged with window narrowing for history.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.world_news import WorldNewsData
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extraction_metadata
from openbb_finance.models._news import (
    NEWS_PRECEDENCE,
    coverage_metadata,
    dedupe_by_url,
    fetch_finnhub,
    fetch_fmp_articles,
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
    MAX_NEWS_LIMIT,
    resolve_news_window,
    validate_window,
)


class FinanceWorldNewsQueryParams(QueryParams):
    """World news query.

    Deliberately not ``WorldNewsQueryParams``: that standard model's validator
    turns an empty ``start_date`` into "host today minus two weeks", while this
    library resolves the default on UTC days (a missing start = the day of
    ``end_date`` / UTC today) so every entry point sends the same boundaries.
    """

    category: Literal["general", "forex", "crypto", "articles"] = Field(
        default="general",
        description="general (default: the Finnhub + FMP + Futu union); forex / crypto (FMP news/<category> with "
        "symbol = the pair such as EURUSD / BTCUSD over the date window, or news/<category>-latest without "
        "symbol / dates; ConvexValue only); articles (FMP's own editorial articles, fmp-articles, ConvexValue only).",
    )
    symbol: str | None = Field(
        default=None,
        description="Currency pair or crypto pair for category=forex / crypto (e.g. EURUSD, BTCUSD).",
    )
    start_date: dateType | None = Field(
        default=None,
        description="Start date (inclusive, UTC publication day). Default: the same day as end_date (one day).",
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


class FinanceWorldNewsData(WorldNewsData):
    """One article from a single source (whole row)."""

    date: Any = Field(description="Publication instant, UTC.")
    url: str = Field(description="Article URL (empty when the source gives none).")
    source: str = Field(description="Data source of this whole row: finnhub / convexvalue / futunn.")
    publisher: str | None = Field(
        default=None,
        description="Publishing outlet as the source reports it (distinct from `source`, the data vendor).",
    )
    symbols: str | None = Field(
        default=None,
        description="Security / pair tags the provider attached (forex/crypto pair, article tickers); null otherwise.",
    )
    body: str | None = Field(default=None, description="Article body (category=articles only; HTML as published).")


#: ``category`` values served by ConvexValue alone (the other sources have no such feed).
CV_ONLY_CATEGORIES = frozenset({"forex", "crypto", "articles"})


def route_world_news(registry: Any, category: str = "general") -> list[Any]:
    names = ("convexvalue",) if category in CV_ONLY_CATEGORIES else list(NEWS_PRECEDENCE)
    ordered = registry.ordered_by_names(names)
    if names == ("convexvalue",):
        # The articles feed uses its own adapter method (fetch_fmp_articles_page); the generic world
        # feed methods do not exist for it on the source.
        return [s for s in ordered if hasattr(s, "fetch_world_news_page") or hasattr(s, "fetch_fmp_articles_page")]
    return [s for s in ordered if hasattr(s, "fetch_world_news_page") or hasattr(s, "fetch_world_news")]


@command("news.world", "全球新闻（Finnhub + FMP + 富途快讯按有效 URL 并集；category=forex/crypto/articles 单走 FMP）")
class FinanceWorldNewsFetcher(Fetcher[FinanceWorldNewsQueryParams, list[FinanceWorldNewsData]]):
    """Fetcher for multi-source merged world news."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceWorldNewsQueryParams:
        # Check the raw value: pydantic would coerce True -> 1 before the model sees it.
        params = dict(params)
        params["limit"] = require_bounded_limit(params.get("limit"), default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        query = FinanceWorldNewsQueryParams(**params)
        # Only the ordering is a parameter error: computing a look-back here would need a default
        # window this command does not use (and date.min minus six days underflows).
        validate_window(query.start_date, query.end_date)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceWorldNewsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        # Every world feed is a current snapshot: a lone end_date asks for that day; no date at all is the
        # provider's latest page, kept whole (the plan: "the provider's available latest page"). A paired
        # forex/crypto call without dates still reads the dated symbol feed: it defaults to the current
        # UTC day (the endpoint needs both from and to).
        start, end = resolve_news_window(query.start_date, query.end_date, days=1)
        if query.category in ("forex", "crypto") and query.symbol:
            snapshot = False
        else:
            snapshot = query.start_date is None and query.end_date is None
        sources = route_world_news(registry, query.category)
        # Only the new ConvexValue-only categories (forex / crypto / articles) carry the single-source
        # rule; the default general feed keeps its original union semantics (no enabled source = the
        # empty union, a failed source = the others' rows), as the plan requires for existing commands.
        cv_only = query.category in CV_ONLY_CATEGORIES
        if not sources and cv_only:
            raise QueryError.from_exception(
                RuntimeError(
                    f"the {query.category!r} feed is served by ConvexValue only and that source is not "
                    "available (no CV_API_KEY, or the source is disabled)"
                ),
                source="convexvalue",
            )
        coverages: dict[str, SourceCoverage] = {}
        # See company news: a row cap is only safe with one source (a union re-sorts a collapsed
        # duplicate onto the higher-priority row's instant).
        max_rows = query.offset + query.limit if len(sources) == 1 else None

        async def fetch(source: Any) -> list[dict[str, Any]]:
            if hasattr(source, "fetch_world_news_page"):
                coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
                if query.category == "articles":
                    return await fetch_fmp_articles(
                        source, start=start, end=end, coverage=coverage, max_rows=max_rows, snapshot=snapshot
                    )
                return await fetch_fmp_news(
                    source,
                    symbol=query.symbol,
                    start=start,
                    end=end,
                    world=True,
                    coverage=coverage,
                    snapshot=snapshot,
                    max_rows=max_rows,
                    feed=query.category,
                )
            if source.name == "finnhub":
                return await fetch_finnhub(
                    source, symbol=None, start=None if snapshot else start, end=None if snapshot else end, world=True
                )
            coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
            return await fetch_futu_news(
                source,
                symbol=None,
                start=None if snapshot else start,
                end=None if snapshot else end,
                world=True,
                coverage=coverage,
            )

        news_budget = NewsBudget()  # one budget for the whole command: requests, retries included
        token = ACTIVE_BUDGET.set(news_budget)
        stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
        try:
            rows = await union_news(
                sources, fetch, collector=collector, coverage=coverages, dedupe=dedupe_by_url, budget=news_budget
            )
        finally:
            ACTIVE_STOPPED.reset(stopped_token)
            ACTIVE_BUDGET.reset(token)
        if news_budget.interrupted:
            # A read was actually cut short (a refused request, a cap, an uncovered window). A budget
            # that merely reached zero on the last successful request is a complete read.
            for coverage in coverages.values():
                coverage.truncated = True
        if cv_only:
            # A ConvexValue-only category (forex / crypto / articles) is single-source: every main
            # request failing is a redacted QueryError, never an empty success (the plan's CV rule).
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
        query: FinanceWorldNewsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceWorldNewsData]:
        del kwargs
        records = [
            FinanceWorldNewsData(**record_fields(FinanceWorldNewsData, row)) for row in data
        ]  # windowed at extraction
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


__all__ = ["FinanceWorldNewsFetcher", "FinanceWorldNewsQueryParams", "FinanceWorldNewsData"]
