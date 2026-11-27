"""Equity historical prices with routed data sources."""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_historical import (
    EquityHistoricalData,
    EquityHistoricalQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.intraday import with_partial_bar_metadata
from openbb_finance.models._routed import collector_from, first_source_with_data, resolve_registry
from openbb_finance.models._transforms import tail
from openbb_finance.router import route_price_sources
from openbb_finance.sources.base import PriceQuery, infer_market


class FinanceEquityHistoricalQueryParams(EquityHistoricalQueryParams):
    """Finance equity historical price query."""

    interval: str = Field(default="1d", description="Price interval, e.g. 1d, 1w, 1M, 5m, 15m, 30m, 60m.")
    adjusted: bool = Field(default=False, description="Whether to request adjusted prices.")
    extended: bool = Field(default=False, description="Include pre/post-market bars for intraday intervals.")
    limit: int | None = Field(
        default=None, ge=1, description="Keep only the newest N bars (applied locally after the source returns)."
    )


class FinanceEquityHistoricalData(EquityHistoricalData):
    """Finance historical price data."""

    symbol: str | None = Field(default=None, description="Requested symbol.")
    source: str | None = Field(default=None, description="Selected data source.")


@command("equity.price.historical", "股票历史 K 线（多源回退路由）；limit 取最新 N 根")
class FinanceEquityHistoricalFetcher(Fetcher[FinanceEquityHistoricalQueryParams, list[FinanceEquityHistoricalData]]):
    """Fetcher for routed historical price data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEquityHistoricalQueryParams:
        return FinanceEquityHistoricalQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEquityHistoricalQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        market = infer_market(query.symbol)
        price_query = PriceQuery(
            symbol=query.symbol,
            market=market,
            start_date=query.start_date,
            end_date=query.end_date,
            interval=query.interval,
            adjusted=query.adjusted,
            extended=query.extended,
        )
        return await first_source_with_data(
            registry.ordered_by_names(route_price_sources(price_query)),
            "fetch_price",
            price_query,
            collector=collector_from(kwargs),
        )

    @staticmethod
    def transform_data(
        query: FinanceEquityHistoricalQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceEquityHistoricalData]]:
        del kwargs
        rows = tail(data, query.limit)
        meta: dict[str, Any] = {"returned": len(rows), "filtered": len(data)}
        if len(rows) < len(data):
            meta["truncated"] = True
        records = [
            FinanceEquityHistoricalData(
                date=_to_date(row["date"]),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=row.get("volume"),
                symbol=row.get("symbol"),
                source=row.get("source"),
            )
            for row in rows
        ]
        with_partial_bar_metadata(meta, query.symbol, records)
        return AnnotatedResult(result=records, metadata=meta)


def _to_date(value: Any) -> dateType | datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, dateType):
        return value
    text = str(value)
    if "T" in text or " " in text:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dateType.fromisoformat(text[:10])
