"""Futures quotes via the tdx primary source.

openbb has no FuturesQuote standard model, so we define a custom QueryParams /
Data pair following the FinanceOptionsScreenerFetcher precedent.
"""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import SINGLE, collector_from, first_source_with_data, resolve_registry
from openbb_finance.sources.symbols import require_futures_exchange


class FinanceFuturesQuoteQueryParams(QueryParams):
    """Futures quote query."""

    symbol: str = Field(description="Futures symbol, e.g. rb.SHFE, GC.COMEX, AU.SGE. No expiration = main continuous.")
    expiration: str | None = Field(
        default=None,
        description="Contract expiration in YYYY-MM form; None for the main continuous contract.",
    )


class FinanceFuturesQuoteData(Data):
    """Futures quote data."""

    symbol: str | None = Field(default=None, description="Requested symbol.")
    name: str | None = Field(default=None, description="Product or contract name.")
    last_price: float | None = Field(default=None, description="Latest traded price.")
    open: float | None = Field(default=None)
    high: float | None = Field(default=None)
    low: float | None = Field(default=None)
    prev_close: float | None = Field(default=None)
    volume: float | None = Field(default=None)
    change: float | None = Field(default=None, description="Change vs previous close.")
    change_percent: float | None = Field(default=None, description="Change percent vs previous close.")
    source: str | None = Field(default=None, description="Selected data source.")


@command("futures.price.quote", "期货实时报价（单源：tdx）")
class FinanceFuturesQuoteFetcher(Fetcher[FinanceFuturesQuoteQueryParams, list[FinanceFuturesQuoteData]]):
    """Fetcher for futures quote data (tdx goods_quotes covers every ExMarket)."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceFuturesQuoteQueryParams:
        query = FinanceFuturesQuoteQueryParams(**params)
        require_futures_exchange(query.symbol)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceFuturesQuoteQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        return await first_source_with_data(
            [s for s in registry.ordered_by_names(["tdx"]) if hasattr(s, "fetch_quote")],
            "fetch_quote",
            query.symbol,
            query.expiration,
            collector=collector,
            mode=SINGLE,
            wrap=_as_list,
        )

    @staticmethod
    def transform_data(
        query: FinanceFuturesQuoteQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceFuturesQuoteData]:
        del query, kwargs
        return [FinanceFuturesQuoteData.model_validate(item) for item in data]


def _as_list(record: Any) -> list[Any]:
    return [record]
