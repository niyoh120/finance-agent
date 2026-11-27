"""Index snapshots with routed data sources."""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.index_snapshots import (
    IndexSnapshotsData,
    IndexSnapshotsQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import FALLBACK, collector_from, first_source_with_data, resolve_registry


class FinanceIndexSnapshotsData(IndexSnapshotsData):
    """Finance index snapshots data."""

    source: str | None = Field(default=None, description="Selected data source.")


class FinanceIndexSnapshotsQueryParams(IndexSnapshotsQueryParams):
    """Finance index snapshots query parameters."""

    region: Literal["cn", "us", "hk"] = Field(default="us", description="Market region: cn, us or hk.")
    symbol: list[str] | None = Field(
        default=None,
        description="List of index symbols to fetch. If None, returns default indices for the region.",
    )


@command("index.snapshots", "指数快照（多源回退：tickflow → eastmoney）；region 默认 us")
class FinanceIndexSnapshotsFetcher(Fetcher[FinanceIndexSnapshotsQueryParams, list[FinanceIndexSnapshotsData]]):
    """Fetcher for index snapshots data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIndexSnapshotsQueryParams:
        return FinanceIndexSnapshotsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceIndexSnapshotsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        # Multi-source fallback (plan §3): any source with data wins; when every
        # capable source fails the result is an empty success with source_errors.
        return await first_source_with_data(
            registry.ordered_by_names(["tickflow", "eastmoney"]),
            "fetch_index_snapshots",
            region=query.region,
            symbols=query.symbol,
            collector=collector_from(kwargs),
            mode=FALLBACK,
        )

    @staticmethod
    def transform_data(
        query: FinanceIndexSnapshotsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceIndexSnapshotsData]:
        del query, kwargs
        return [FinanceIndexSnapshotsData.model_validate(item) for item in data]
