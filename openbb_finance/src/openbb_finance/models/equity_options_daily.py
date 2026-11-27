"""Single-day option contract OHLCV from ConvexValue /mas/open-close.

The underlying CV endpoint takes one trading day. ``date`` wins; otherwise
``start_date`` / ``end_date`` are used. At least one of the three must be set —
the requirement is enforced by the QueryParams validator, before any request.
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.equity_historical import (
    EquityHistoricalData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.sources import convexvalue as cv


class FinanceOptionDailyQueryParams(QueryParams):
    """Option contract single-day OHLCV query.

    symbol is the OCC-style option ticker. Provide ``date`` (preferred) or
    ``start_date``/``end_date``; one of the three is required.
    """

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    date: str | None = Field(
        default=None,
        description="Trading day YYYY-MM-DD. Defaults to start_date or end_date when omitted.",
    )
    start_date: str | None = Field(default=None, description="Alternative to date: read as the trading day.")
    end_date: str | None = Field(default=None, description="Alternative to date: read as the trading day.")

    @model_validator(mode="after")
    def _resolve_date(self) -> FinanceOptionDailyQueryParams:
        if not self.date:
            self.date = self.start_date or self.end_date
        if not self.date:
            raise ValueError("one of date, start_date, or end_date is required for option daily data")
        return self


class FinanceOptionDailyData(EquityHistoricalData):
    """Option contract single-day bar."""

    symbol: str | None = Field(default=None)
    pre_market: float | None = Field(default=None, description="Pre-market price.")
    after_hours: float | None = Field(default=None, description="After-hours price.")


@command(
    "derivatives.options.daily", "期权合约单日 OHLCV（ConvexValue /mas/open-close），date/start_date/end_date 至少一个"
)
class FinanceOptionDailyFetcher(Fetcher[FinanceOptionDailyQueryParams, list[FinanceOptionDailyData]]):
    """Fetcher for ConvexValue option single-day open/close."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceOptionDailyQueryParams:
        merged: dict[str, Any] = {}
        for key, value in dict(params).items():
            if value is None:
                continue
            if key in ("date", "start_date", "end_date"):
                merged[key] = _iso(value)
            else:
                merged[key] = value
        return FinanceOptionDailyQueryParams(**merged)

    @staticmethod
    async def aextract_data(
        query: FinanceOptionDailyQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        del credentials
        collector: SourceCollector | None = kwargs.get("collector")
        if not query.date:
            raise ValueError("date, start_date, or end_date is required for option daily data")
        try:
            data = await cv.fetch_option_open_close(query.symbol, query.date)
        except Exception as exc:
            if collector is not None:
                collector.record_error("convexvalue", exc)
            raise
        if collector is not None:
            (collector.record_empty if not data else collector.record_success)("convexvalue")
        return data

    @staticmethod
    def transform_data(
        query: FinanceOptionDailyQueryParams,
        data: dict[str, Any] | None,
        **kwargs: Any,
    ) -> list[FinanceOptionDailyData]:
        del query, kwargs
        if not data:
            return []
        return [
            FinanceOptionDailyData(
                symbol=data.get("symbol"),
                date=_parse_date(data.get("from") or data.get("date")),
                open=_num(data.get("open")),
                high=_num(data.get("high")),
                low=_num(data.get("low")),
                close=_num(data.get("close")),
                volume=_num(data.get("volume")),
                pre_market=_num(data.get("preMarket")),
                after_hours=_num(data.get("afterHours")),
            )
        ]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return getattr(value, "isoformat", lambda: str(value))()


def _num(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_date(value: Any) -> dateType | datetime | None:
    if value is None:
        return None
    text = str(value)
    try:
        return dateType.fromisoformat(text[:10])
    except ValueError:
        return None
