"""Economic calendar aggregated from multiple sources."""

from __future__ import annotations

from datetime import date as dateType
from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.economic_calendar import (
    EconomicCalendarData,
    EconomicCalendarQueryParams,
)

from openbb_finance.aggregator import aggregate_records
from openbb_finance.commands import command
from openbb_finance.models._routed import collector_from, resolve_registry


@command("economy.calendar", "经济日历事件（多源聚合）")
class FinanceEconomicCalendarFetcher(Fetcher[EconomicCalendarQueryParams, list[EconomicCalendarData]]):
    """Fetcher for multi-source merged economic calendar data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> EconomicCalendarQueryParams:
        return EconomicCalendarQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: EconomicCalendarQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        sources = [
            s
            for s in registry.ordered_by_names(["futunn", "akshare", "openbb"])
            if hasattr(s, "fetch_economic_calendar")
        ]
        start_date = query.start_date or dateType.today()
        end_date = query.end_date or start_date

        async def fetch(source: Any) -> list[dict[str, Any]]:
            records = await source.fetch_economic_calendar(start_date, end_date)
            if collector is not None:
                (collector.record_empty if not records else collector.record_success)(source.name)
            return records

        return await aggregate_records(sources, fetch, key_fields=("date", "country", "event"), collector=collector)

    @staticmethod
    def transform_data(
        query: EconomicCalendarQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[EconomicCalendarData]:
        del query, kwargs
        return [
            EconomicCalendarData(
                date=_to_date(row["date"]),
                country=row.get("country", ""),
                category=row.get("category"),
                event=row.get("event", ""),
                importance=row.get("importance"),
                source=row.get("source"),
                actual=row.get("actual"),
                consensus=row.get("consensus"),
                previous=row.get("previous"),
            )
            for row in data
        ]


def _to_date(value: Any) -> dateType:
    if isinstance(value, dateType):
        return value
    return dateType.fromisoformat(str(value)[:10])
