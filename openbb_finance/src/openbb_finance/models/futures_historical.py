"""Futures historical prices with routed data sources."""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.futures_historical import (
    FuturesHistoricalData,
    FuturesHistoricalQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.intraday import with_partial_bar_metadata
from openbb_finance.models._routed import collector_from, first_source_with_data, resolve_registry
from openbb_finance.models._transforms import tail
from openbb_finance.router import route_futures_price_sources
from openbb_finance.sources.base import PriceQuery, infer_market
from openbb_finance.sources.symbols import require_futures_exchange


class FinanceFuturesHistoricalQueryParams(FuturesHistoricalQueryParams):
    """Finance futures historical price query.

    The standard model uppercases `symbol`, so user symbols are normalized
    (rb.SHFE -> RB.SHFE) before reaching the data sources.
    """

    interval: str = Field(default="1d", description="Price interval, e.g. 1d, 1w, 1M, 5m, 15m, 30m, 60m.")
    adjusted: bool = Field(default=False, description="Whether to request adjusted prices.")
    limit: int | None = Field(
        default=None, ge=1, description="Keep only the newest N bars (applied locally after the source returns)."
    )


class FinanceFuturesHistoricalData(FuturesHistoricalData):
    """Finance futures historical price data.

    Inherits FuturesHistoricalData (openbb-core >= 1.6.13 required: 1.4.0~1.6.9
    shipped a broken date validator bound to the symbol field).
    """

    symbol: str | None = Field(default=None, description="Requested symbol.")
    source: str | None = Field(default=None, description="Selected data source.")


@command("futures.price.historical", "期货历史 K 线（tdx → akshare 回退）；limit 取最新 N 根")
class FinanceFuturesHistoricalFetcher(Fetcher[FinanceFuturesHistoricalQueryParams, list[FinanceFuturesHistoricalData]]):
    """Fetcher for routed futures historical price data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceFuturesHistoricalQueryParams:
        query = FinanceFuturesHistoricalQueryParams(**params)
        require_futures_exchange(query.symbol)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceFuturesHistoricalQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        price_query = PriceQuery(
            symbol=query.symbol,
            market=infer_market(query.symbol),
            start_date=query.start_date,
            end_date=query.end_date,
            interval=query.interval,
            adjusted=query.adjusted,
            expiration=query.expiration,
        )
        return await first_source_with_data(
            registry.ordered_by_names(route_futures_price_sources(price_query)),
            "fetch_price",
            price_query,
            collector=collector_from(kwargs),
        )

    @staticmethod
    def transform_data(
        query: FinanceFuturesHistoricalQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceFuturesHistoricalData]]:
        del kwargs
        rows = tail(data, query.limit)
        meta: dict[str, Any] = {"returned": len(rows), "filtered": len(data)}
        if len(rows) < len(data):
            meta["truncated"] = True
        records = [
            FinanceFuturesHistoricalData(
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
