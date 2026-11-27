"""Equity search with routed data sources."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_search import EquitySearchData, EquitySearchQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, first_source_with_data, resolve_registry

#: schwab first unconditionally: non-ASCII queries short-circuit inside
#: SchwabSource (returns [] without a request), so CJK search cost is zero.
EQUITY_SEARCH_SOURCES: tuple[str, ...] = ("schwab", "tdx", "tickflow", "eastmoney", "akshare")


class FinanceEquitySearchData(EquitySearchData):
    """Finance equity search data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("equity.search", "股票搜索（多源回退路由）")
class FinanceEquitySearchFetcher(Fetcher[EquitySearchQueryParams, list[FinanceEquitySearchData]]):
    """Fetcher for equity search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> EquitySearchQueryParams:
        return EquitySearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: EquitySearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        return await first_source_with_data(
            registry.ordered_by_names(list(EQUITY_SEARCH_SOURCES)),
            "fetch_equity_search",
            query.query,
            is_symbol=query.is_symbol,
            collector=collector_from(kwargs),
        )

    @staticmethod
    def transform_data(
        query: EquitySearchQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEquitySearchData]:
        del query, kwargs
        return [FinanceEquitySearchData.model_validate(item) for item in data]
