"""``equity.screener.fields``: TradingView StockField discovery.

Three mutually exclusive modes:

- ``search``: fuzzy match on StockField name and label;
- ``all``: every field (the only exhaustive entry point);
- neither: nothing is requested and the result is empty — the reference
  catalogue (with search hints) is served through ``api.describe`` instead,
  so this command stays a pure data command.
"""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field, model_validator

from openbb_finance.commands import command


class FinanceEquityScreenerFieldsQueryParams(QueryParams):
    """StockField discovery query."""

    search: str | None = Field(
        default=None,
        description="Keyword matched (substring) against StockField name and label. Mutually exclusive with all=True.",
    )
    all: bool = Field(default=False, description="Return every StockField (~3500). Mutually exclusive with search.")

    @model_validator(mode="after")
    def _exclusive(self) -> FinanceEquityScreenerFieldsQueryParams:
        if self.search is not None and self.all:
            raise ValueError("search and all are mutually exclusive")
        if self.search is not None and not self.search.strip():
            raise ValueError("search keyword must not be empty")
        return self


class FinanceEquityScreenerFieldsData(Data):
    """One TradingView StockField."""

    name: str = Field(description="StockField enum name, usable in equity.screener filters/fields.")
    label: str = Field(description="TradingView display label.")


@command(
    "equity.screener.fields", "发现 equity.screener 可用的 StockField 过滤字段名（--search 模糊匹配 / --all 全量）"
)
class FinanceEquityScreenerFieldsFetcher(
    Fetcher[FinanceEquityScreenerFieldsQueryParams, list[FinanceEquityScreenerFieldsData]]
):
    """Fetcher for TradingView StockField discovery."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEquityScreenerFieldsQueryParams:
        return FinanceEquityScreenerFieldsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEquityScreenerFieldsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials, kwargs
        from openbb_finance.sources.tradingview import stock_fields_catalog

        if query.search is not None:
            fields = stock_fields_catalog(query.search.strip())
        elif query.all:
            fields = stock_fields_catalog()
        else:
            return []
        return [{"name": name, "label": label} for name, label in fields]

    @staticmethod
    def transform_data(
        query: FinanceEquityScreenerFieldsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEquityScreenerFieldsData]:
        del query, kwargs
        return [FinanceEquityScreenerFieldsData.model_validate(row) for row in data]
