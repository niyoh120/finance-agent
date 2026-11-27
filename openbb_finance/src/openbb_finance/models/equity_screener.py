"""Equity screener using TradingView data via tvscreener.

Two modes: simple filter parameters (price/volume/market_cap/rsi/sector) or an
advanced ``filters`` JSON string for arbitrary StockField conditions. At
least one real predicate is required — ``market``/``limit``/``fields`` only
scope or shape the output — and the requirement is enforced by the
QueryParams validator before any request, with a hint pointing at
``equity.screener.fields`` for field discovery.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_screener import (
    EquityScreenerData,
    EquityScreenerQueryParams,
)
from pydantic import Field, PrivateAttr, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command

ScreenerMarket = Literal["america", "hongkong", "china", "global"]

#: Parameters that count as real screening predicates.
PREDICATE_PARAMS: tuple[str, ...] = (
    "price_min",
    "price_max",
    "change_percent_min",
    "change_percent_max",
    "volume_min",
    "volume_max",
    "market_cap_min",
    "market_cap_max",
    "rsi_min",
    "rsi_max",
    "sector",
    "filters",
)

FIELDS_HINT = (
    "No filtering condition was provided: market/limit/fields only scope or shape the output. "
    "Pass at least one of price/volume/market_cap/rsi/sector/filters; "
    "discover field names with equity.screener.fields --search <keyword>."
)


#: Condition keys the TradingView adapter turns into ``where()`` clauses.
_FILTER_CONDITION_KEYS = ("min", "max", "in")


def _effective_filter_count(filters: dict[str, Any] | None) -> int:
    """Number of advanced-filter conditions the adapter would actually apply.

    ``{"PRICE": {}}`` and ``{}`` parse fine but add no predicate; they must not
    count as a filter, otherwise the screener would hit TradingView unfiltered.
    """
    if not filters:
        return 0
    count = 0
    for field_name, conditions in filters.items():
        if not isinstance(conditions, dict):
            raise ValueError(f"Invalid filters JSON: conditions for {field_name!r} must be an object with min/max/in")
        for key in _FILTER_CONDITION_KEYS:
            value = conditions.get(key)
            if value is None or value == "" or value == []:
                continue
            count += 1
    return count


def _has_predicate(values: dict[str, Any], parsed_filters: dict[str, Any] | None = None) -> bool:
    # Validate the advanced-filter structure unconditionally (a simple predicate must not let a
    # malformed ``filters`` payload through to the adapter), then look for any effective condition.
    effective_filters = _effective_filter_count(parsed_filters)
    for name in PREDICATE_PARAMS:
        value = values.get(name)
        if name == "filters":
            if effective_filters > 0:
                return True
            continue
        if value is None:
            continue
        if isinstance(value, str):
            if not value.strip():
                continue
        elif isinstance(value, list):
            if not value or all(not str(item).strip() for item in value):
                continue
        return True
    return False


class FinanceEquityScreenerQueryParams(EquityScreenerQueryParams):
    """Finance equity screener query parameters.

    Example filters JSON string:
        '{"PRICE": {"min": 50, "max": 200}, "VOLUME": {"min": 1000000}, "SECTOR": {"in": ["Technology"]}}'

    Example fields JSON string:
        '["NAME", "SYMBOL", "PRICE", "MACD_LEVEL_12_26"]'
    """

    market: ScreenerMarket | None = Field(default=None, description="TradingView market to screen.")
    limit: int = Field(default=150, ge=1, description="TradingView range size / max rows returned.")

    # Simple filters (common use cases)
    price_min: float | None = Field(default=None, description="Min price (inclusive).")
    price_max: float | None = Field(default=None, description="Max price (inclusive).")
    change_percent_min: float | None = Field(default=None, description="Min change percent.")
    change_percent_max: float | None = Field(default=None, description="Max change percent.")
    volume_min: int | None = Field(default=None, description="Min volume.")
    volume_max: int | None = Field(default=None, description="Max volume.")
    market_cap_min: float | None = Field(default=None, description="Min market capitalization.")
    market_cap_max: float | None = Field(default=None, description="Max market capitalization.")
    rsi_min: float | None = Field(default=None, description="Min RSI(14), 0-100.")
    rsi_max: float | None = Field(default=None, description="Max RSI(14), 0-100.")
    sector: list[str] | str | None = Field(default=None, description="Sector name(s) to include.")

    # Advanced filters: JSON string with arbitrary field conditions
    # Format: '{"FIELD_NAME": {"min": x, "max": y, "in": [...]}, ...}'
    filters: str | None = Field(
        default=None,
        description="Advanced filters as JSON string. Keys are StockField names, values are condition dicts.",
    )

    # Fields to return: JSON string
    # Format: '["FIELD1", "FIELD2", ...]'
    fields: str | None = Field(
        default=None,
        description="List of StockField names to return as JSON string.",
    )

    #: Parsed by the validator; private to the model (not a parameter).
    _parsed_filters: dict[str, Any] | None = PrivateAttr(default=None)
    _parsed_fields: list[Any] | None = PrivateAttr(default=None)

    @property
    def parsed_filters(self) -> dict[str, Any] | None:
        return self._parsed_filters

    @property
    def parsed_fields(self) -> list[Any] | None:
        return self._parsed_fields

    @model_validator(mode="before")
    @classmethod
    def _coerce_fields(cls, values: Any) -> Any:
        if isinstance(values, dict) and isinstance(values.get("fields"), list):
            values = {**values, "fields": json.dumps(values["fields"])}
        return values

    @model_validator(mode="after")
    def _validate_filters_and_predicate(self) -> FinanceEquityScreenerQueryParams:
        # Invalid JSON is rejected here, before any upstream request.
        self._parsed_filters = parse_json_object(self.filters, "filters")
        self._parsed_fields = parse_json_array(self.fields, "fields")
        if not _has_predicate(self.model_dump(), self._parsed_filters):
            raise ValueError(FIELDS_HINT)
        return self


class FinanceEquityScreenerData(EquityScreenerData):
    """Finance equity screener data (dynamic fields based on the query)."""

    model_config = {"extra": "allow"}

    name: str | None = Field(default=None)
    price: float | None = Field(default=None)
    change_percent: float | None = Field(default=None)
    volume: int | None = Field(default=None)
    market_cap: float | None = Field(default=None)
    sector: str | None = Field(default=None)
    rsi: float | None = Field(default=None)


@command(
    "equity.screener",
    "股票筛选（TradingView）；需至少一个真实过滤条件，字段名用 equity.screener.fields 发现",
    dynamic_schema=True,
)
class FinanceEquityScreenerFetcher(Fetcher[FinanceEquityScreenerQueryParams, list[FinanceEquityScreenerData]]):
    """Fetcher for equity screener data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEquityScreenerQueryParams:
        return FinanceEquityScreenerQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEquityScreenerQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        from openbb_finance.sources.tradingview import fetch_equity_screener

        collector: SourceCollector | None = kwargs.get("collector")
        sector = query.sector.split(",") if isinstance(query.sector, str) else query.sector

        filters_dict = query.parsed_filters
        fields_list = query.parsed_fields

        try:
            rows = await fetch_equity_screener(
                market=query.market,
                limit=query.limit,
                price_min=query.price_min,
                price_max=query.price_max,
                change_percent_min=query.change_percent_min,
                change_percent_max=query.change_percent_max,
                volume_min=query.volume_min,
                volume_max=query.volume_max,
                market_cap_min=query.market_cap_min,
                market_cap_max=query.market_cap_max,
                rsi_min=query.rsi_min,
                rsi_max=query.rsi_max,
                sector=sector,
                filters=filters_dict,
                fields=fields_list,
            )
        except Exception as exc:
            if collector is not None:
                collector.record_error("tradingview", exc)
            raise
        if collector is not None:
            (collector.record_empty if not rows else collector.record_success)("tradingview")
        return rows

    @staticmethod
    def transform_data(
        query: FinanceEquityScreenerQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEquityScreenerData]:
        del query, kwargs
        return [FinanceEquityScreenerData.model_validate(item) for item in data]


def parse_json_object(raw: str | None, name: str) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid {name} JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Invalid {name} JSON: expected an object")
    return value


def parse_json_array(raw: str | None, name: str) -> list[Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid {name} JSON: {exc.msg}") from exc
    if not isinstance(value, list):
        raise ValueError(f"Invalid {name} JSON: expected an array")
    return value
