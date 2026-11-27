"""Equity quotes with routed data sources."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_quote import EquityQuoteData, EquityQuoteQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._routed import _wants_collector, collector_from, resolve_registry
from openbb_finance.sources.base import EmptyResponseError, SourceSkippedError, infer_market

# Fields that identify a quote but carry no market data. A record holding only
# these is an empty upstream snapshot (observed on tdx: row exists, every price
# field null); after null-stripping it degrades to {"symbol", "source"} and
# reads as "no data", so the router treats it as a source failure and falls
# through to the next source.
_QUOTE_IDENTIFIER_FIELDS = frozenset({"symbol", "name", "source", "exchange", "type", "expiration", "currency"})


def quote_has_market_data(record: dict[str, Any]) -> bool:
    """True when the quote carries at least one non-identifier, non-null value."""
    return any(key not in _QUOTE_IDENTIFIER_FIELDS and value is not None for key, value in record.items())


def quote_source_names(symbol: str) -> list[str]:
    """Fallback order for an equity quote by market."""
    market = infer_market(symbol)
    if market == "cn":
        return ["tdx", "tickflow", "akshare"]
    if market == "us":
        return ["schwab", "tdx", "tickflow"]
    # hk/global/future: schwab only covers US symbols; skip a guaranteed-to-fail request.
    return ["tdx", "tickflow"]


class FinanceEquityQuoteData(EquityQuoteData):
    """Finance equity quote data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("equity.price.quote", "股票实时报价（多源回退路由）")
class FinanceEquityQuoteFetcher(Fetcher[EquityQuoteQueryParams, list[FinanceEquityQuoteData]]):
    """Fetcher for routed equity quote data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> EquityQuoteQueryParams:
        return EquityQuoteQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: EquityQuoteQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)

        # Identifier-only record (upstream empty snapshot) counts as a source
        # failure: keep falling through instead of short-circuiting the chain.
        for source in registry.ordered_by_names(quote_source_names(query.symbol)):
            if not hasattr(source, "fetch_quote"):
                continue
            fetch = source.fetch_quote
            call_kwargs = {"collector": collector} if collector is not None and _wants_collector(fetch) else {}
            try:
                records = [await fetch(query.symbol, **call_kwargs)]
            except SourceSkippedError:
                continue  # no request was made (e.g. missing API key): nothing to record
            except EmptyResponseError:
                if collector is not None:
                    collector.record_empty(source.name)
                continue
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error(source.name, exc)
                continue
            if quote_has_market_data(records[0]):
                if collector is not None:
                    collector.record_success(source.name)
                return records
            if collector is not None:
                collector.record_empty(source.name)
        return []

    @staticmethod
    def transform_data(
        query: EquityQuoteQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEquityQuoteData]:
        del query, kwargs
        return [FinanceEquityQuoteData.model_validate(item) for item in data]
