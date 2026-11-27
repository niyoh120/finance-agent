"""ETF search with routed data sources."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.etf_search import EtfSearchData, EtfSearchQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import SINGLE, collector_from, first_source_with_data, resolve_registry


class FinanceEtfSearchData(EtfSearchData):
    """Finance ETF search data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("etf.search", "ETF 搜索（单源：eastmoney）")
class FinanceEtfSearchFetcher(Fetcher[EtfSearchQueryParams, list[FinanceEtfSearchData]]):
    """Fetcher for ETF search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> EtfSearchQueryParams:
        return EtfSearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: EtfSearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        return await first_source_with_data(
            registry.ordered_by_names(["eastmoney"]),
            "fetch_etf_search",
            query.query or "",
            collector=collector_from(kwargs),
            mode=SINGLE,
        )

    @staticmethod
    def transform_data(
        query: EtfSearchQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEtfSearchData]:
        del query, kwargs
        return [FinanceEtfSearchData.model_validate(item) for item in data]
