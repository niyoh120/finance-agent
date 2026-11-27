"""Index search with routed data sources."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.index_search import (
    IndexSearchData,
    IndexSearchQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import SINGLE, collector_from, first_source_with_data, resolve_registry


class FinanceIndexSearchData(IndexSearchData):
    """Finance index search data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("index.search", "指数搜索（单源：eastmoney）")
class FinanceIndexSearchFetcher(Fetcher[IndexSearchQueryParams, list[FinanceIndexSearchData]]):
    """Fetcher for index search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> IndexSearchQueryParams:
        return IndexSearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: IndexSearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        return await first_source_with_data(
            registry.ordered_by_names(["eastmoney"]),
            "fetch_index_search",
            query.query,
            is_symbol=query.is_symbol,
            collector=collector_from(kwargs),
            mode=SINGLE,
        )

    @staticmethod
    def transform_data(
        query: IndexSearchQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceIndexSearchData]:
        del query, kwargs
        return [FinanceIndexSearchData.model_validate(item) for item in data]
