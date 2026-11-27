"""Index available with routed data sources (tickflow universe + static fallback)."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.available_indices import (
    AvailableIndicesData,
    AvailableIndicesQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.sources.tickflow import static_available_indices


class FinanceAvailableIndicesData(AvailableIndicesData):
    """Finance available indices data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("index.available", "可用指数列表（tickflow 宇宙 + 静态目录兜底）")
class FinanceAvailableIndicesFetcher(Fetcher[AvailableIndicesQueryParams, list[FinanceAvailableIndicesData]]):
    """Fetcher for available indices data.

    A failed tickflow request is a fallback route: the static catalogue is
    returned and the failure lands in ``metadata.source_errors``.
    """

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> AvailableIndicesQueryParams:
        return AvailableIndicesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: AvailableIndicesQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials, query
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        fallback = static_available_indices()
        for source in registry.ordered_by_names(["tickflow"]):
            if not hasattr(source, "fetch_available_indices"):
                continue
            try:
                results = await source.fetch_available_indices()
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error(source.name, exc)
                return fallback
            if collector is not None:
                (collector.record_empty if not results else collector.record_success)(source.name)
            if results:
                return _merge_available_indices(results, fallback)
        return fallback

    @staticmethod
    def transform_data(
        query: AvailableIndicesQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceAvailableIndicesData]]:
        del query, kwargs
        records = [FinanceAvailableIndicesData.model_validate(item) for item in data]
        return AnnotatedResult(result=records, metadata={"returned": len(records), "filtered": len(records)})


def _merge_available_indices(
    primary: list[dict[str, Any]],
    fallback: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = list(primary)
    seen = {str(item.get("symbol", "")).upper() for item in primary}
    for item in fallback:
        symbol = str(item.get("symbol", "")).upper()
        if symbol and symbol not in seen:
            merged.append(item)
            seen.add(symbol)
    return merged
