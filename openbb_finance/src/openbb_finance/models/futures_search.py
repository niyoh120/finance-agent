"""Futures search with routed data sources (tdx goods_list primary, akshare fallback)."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.futures_instruments import (
    FuturesInstrumentsData,
    FuturesInstrumentsQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, first_source_with_data, resolve_registry


class FinanceFuturesSearchQueryParams(FuturesInstrumentsQueryParams):
    """Finance futures search query."""

    query: str = Field(
        description=("Search query: variety code (si), user symbol (si.GFEX), or Chinese product name (工业硅).")
    )
    is_symbol: bool = Field(
        default=False,
        description="Treat the query as a symbol fragment instead of a Chinese product name.",
    )


class FinanceFuturesSearchData(FuturesInstrumentsData):
    """Finance futures search result."""

    symbol: str | None = Field(
        default=None,
        description="User-facing futures symbol, e.g. SI.GFEX. Use with --expiration for month contracts.",
    )
    expiration: str | None = Field(
        default=None, description="Contract expiration in YYYY-MM form; None for the main continuous contract."
    )
    code: str | None = Field(default=None, description="Source-native contract code.")
    name: str | None = Field(default=None, description="Product or contract name.")
    exchange: str | None = Field(
        default=None, description="Exchange short code, e.g. SHFE, DCE, CZCE, CFFEX, GFEX, COMEX, NYMEX, CBOT, SGE."
    )
    source: str | None = Field(default=None, description="Selected data source.")


@command("futures.search", "期货合约搜索（tdx → akshare 回退）：品种码 / 用户 symbol / 中文名")
class FinanceFuturesSearchFetcher(Fetcher[FinanceFuturesSearchQueryParams, list[FinanceFuturesSearchData]]):
    """Fetcher for futures search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceFuturesSearchQueryParams:
        return FinanceFuturesSearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceFuturesSearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        return await first_source_with_data(
            registry.ordered_by_names(["tdx", "akshare"]),
            "fetch_futures_search",
            query.query,
            is_symbol=query.is_symbol,
            collector=collector_from(kwargs),
        )

    @staticmethod
    def transform_data(
        query: FinanceFuturesSearchQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceFuturesSearchData]:
        del query, kwargs
        return [FinanceFuturesSearchData.model_validate(item) for item in data]
