"""Company news aggregated from multiple sources."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.company_news import CompanyNewsData, CompanyNewsQueryParams

from openbb_finance.aggregator import aggregate_records
from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import head
from openbb_finance.sources.base import infer_market


@command("news.company", "公司新闻（多源聚合）")
class FinanceCompanyNewsFetcher(Fetcher[CompanyNewsQueryParams, list[CompanyNewsData]]):
    """Fetcher for multi-source merged company news."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> CompanyNewsQueryParams:
        return CompanyNewsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: CompanyNewsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        market = infer_market(query.symbol) if query.symbol else "global"
        if market == "us":
            names = ["finnhub", "futunn", "openbb"]
        elif market == "hk":
            names = ["futunn", "openbb"]
        else:
            names = ["futunn", "akshare", "openbb"]
        # Sources without the capability are skipped before any request (not recorded).
        sources = [source for source in registry.ordered_by_names(names) if hasattr(source, "fetch_news")]

        # ``limit`` is a total across the merged result, applied in transform_data;
        # each source is asked for its maximum page so aggregation sees everything.
        async def fetch(source: Any) -> list[dict[str, Any]]:
            records = await source.fetch_news(query.symbol, None)
            if collector is not None:
                (collector.record_empty if not records else collector.record_success)(source.name)
            return records

        return await aggregate_records(sources, fetch, key_fields=("date", "title"), collector=collector)

    @staticmethod
    def transform_data(
        query: CompanyNewsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[CompanyNewsData]:
        del kwargs
        data = head(data, query.limit)
        return [
            CompanyNewsData(
                date=row["date"],
                title=row.get("title", ""),
                author=row.get("author"),
                excerpt=row.get("excerpt"),
                body=row.get("body"),
                url=row.get("url"),
                symbols=row.get("symbols"),
            )
            for row in data
        ]
