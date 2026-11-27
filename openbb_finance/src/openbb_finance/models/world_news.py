"""World news aggregated from multiple sources."""

from __future__ import annotations

from datetime import date as dateType
from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.world_news import WorldNewsData, WorldNewsQueryParams

from openbb_finance.aggregator import aggregate_records
from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import head


@command("news.world", "全球新闻（多源聚合）")
class FinanceWorldNewsFetcher(Fetcher[WorldNewsQueryParams, list[WorldNewsData]]):
    """Fetcher for multi-source merged world news."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> WorldNewsQueryParams:
        return WorldNewsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: WorldNewsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        sources = [
            s for s in registry.ordered_by_names(["finnhub", "futunn", "openbb"]) if hasattr(s, "fetch_world_news")
        ]
        start_date = query.start_date
        end_date = query.end_date or dateType.today()

        # ``limit`` is a total across the merged result, applied in transform_data;
        # each source is asked for its maximum page so aggregation sees everything.
        async def fetch(source: Any) -> list[dict[str, Any]]:
            records = await source.fetch_world_news(None, start_date, end_date)
            if collector is not None:
                (collector.record_empty if not records else collector.record_success)(source.name)
            return records

        return await aggregate_records(sources, fetch, key_fields=("date", "title"), collector=collector)

    @staticmethod
    def transform_data(
        query: WorldNewsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[WorldNewsData]:
        del kwargs
        data = head(data, query.limit)
        return [
            WorldNewsData(
                date=row["date"],
                title=row.get("title", ""),
                author=row.get("author"),
                excerpt=row.get("excerpt"),
                body=row.get("body"),
                images=row.get("images"),
                url=row.get("url"),
            )
            for row in data
        ]
