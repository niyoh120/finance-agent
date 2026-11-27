"""Index historical prices with routed data sources."""

from __future__ import annotations

import logging
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.index_historical import (
    IndexHistoricalData,
    IndexHistoricalQueryParams,
)
from pydantic import Field, field_validator

from openbb_finance.commands import command
from openbb_finance.intraday import with_partial_bar_metadata
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import tail
from openbb_finance.router import route_index_price_sources
from openbb_finance.sources.base import PriceQuery, infer_market
from openbb_finance.sources.symbols import normalize_index_symbol

from ._historical_query import is_minute_interval, normalize_query_interval, validate_intraday_rows

logger = logging.getLogger(__name__)


class FinanceIndexHistoricalQueryParams(IndexHistoricalQueryParams):
    """Finance index historical price query.

    Symbols are canonicalized with index asset context (``000300.sh`` ->
    ``000300.XSHG``; bare CN codes and unknown identifiers fail validation);
    ``interval`` defaults to the historical daily behaviour and unlocks the
    routed minute chain (``1m``..``60m``, plus US-only ``10m``).
    """

    interval: str = Field(default="1d", description="Price interval, e.g. 1d, 1w, 1M, 1m, 5m, 15m, 30m, 60m.")
    limit: int | None = Field(
        default=None, ge=1, description="Keep only the newest N bars (applied locally after the source returns)."
    )

    @field_validator("symbol", mode="before", check_fields=False)
    @classmethod
    def _normalize_symbol(cls, v: str) -> str:
        return normalize_index_symbol(v)

    @field_validator("interval", mode="before", check_fields=False)
    @classmethod
    def _normalize_interval(cls, v: str, info: Any) -> str:
        symbol = str((info.data or {}).get("symbol") or "")
        return normalize_query_interval(v, market=infer_market(symbol))


@command("index.price.historical", "指数历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根")
class FinanceIndexHistoricalFetcher(Fetcher[FinanceIndexHistoricalQueryParams, list[IndexHistoricalData]]):
    """Fetcher for routed index historical price data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIndexHistoricalQueryParams:
        return FinanceIndexHistoricalQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceIndexHistoricalQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        market = infer_market(query.symbol)
        price_query = PriceQuery(
            symbol=query.symbol,
            market=market,
            start_date=query.start_date,
            end_date=query.end_date,
            interval=query.interval,
            asset="index",
        )
        minute = is_minute_interval(query.interval)
        for source in registry.ordered_by_names(route_index_price_sources(price_query)):
            if not hasattr(source, "fetch_price"):
                continue
            try:
                data = await source.fetch_price(price_query)
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error(source.name, exc)
                continue
            if not data:
                if collector is not None:
                    collector.record_empty(source.name)
                continue
            if minute:
                try:
                    validate_intraday_rows(data, symbol=query.symbol, interval=query.interval)
                except ValueError as exc:
                    logger.warning("Skipping %s minute result category=%s", source.name, type(exc).__name__)
                    continue
            if collector is not None:
                collector.record_success(source.name)
            return data
        return []

    @staticmethod
    def transform_data(
        query: FinanceIndexHistoricalQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[IndexHistoricalData]]:
        del kwargs
        rows = tail(data, query.limit)
        meta: dict[str, Any] = {"returned": len(rows), "filtered": len(data)}
        if len(rows) < len(data):
            meta["truncated"] = True
        # Raw date passthrough: the standard model validator keeps datetimes
        # (minute bars, with their source-side time-of-day) and dates (daily).
        records = [
            IndexHistoricalData(
                symbol=row.get("symbol"),
                date=row["date"],
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=row.get("volume"),
            )
            for row in rows
        ]
        with_partial_bar_metadata(meta, query.symbol, records)
        return AnnotatedResult(result=records, metadata=meta)
