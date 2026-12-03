"""ETF holdings from ConvexValue /fmp/stable/etf/holdings.

The server returns the full holding list and ignores ``limit`` upstream, so
this Fetcher never sends a limit. Locally:

- ``limit`` alone keeps the first N rows in upstream (FMP) order;
- ``sort_by`` (+ ``limit``) sorts the full list first, then truncates.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.etf_holdings import (
    EtfHoldingsData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import fetch_fmp_collected
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD, SORT_DIR_DESCRIPTION
from openbb_finance.models._transforms import head, sort_records, truncate_metadata


class FinanceEtfHoldingsQueryParams(QueryParams):
    """ETF holdings query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    limit: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Max holdings to return after sorting. None returns the full list. "
            "The limit is never sent upstream (the server ignores it)."
        ),
    )
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["weight_percentage", "market_value", "shares_number"] | None = Field(
        default=None,
        description=(
            "Field to sort by locally (applied to the full list before limit). "
            "None (default): limit keeps the first N rows in upstream order."
        ),
    )
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceEtfHoldingsData(EtfHoldingsData):
    """ETF holding row (9 FMP fields retained as extensions)."""

    isin: str | None = Field(default=None, description="International securities ID.")
    cusip: str | None = Field(default=None, description="CUSIP identifier.")
    shares_number: float | None = Field(default=None)
    market_value: float | None = Field(default=None)
    weight_percentage: float | None = Field(default=None, description="Weight as a percentage (e.g. 6.21 for 6.21%).")
    updated_at: datetime | None = Field(default=None)
    asset: str | None = Field(default=None, description="Underlying asset ticker.")

    __alias_dict__ = {
        "cusip": "securityCusip",
    }


@command("etf.holdings", "ETF 持仓明细（ConvexValue/FMP）；limit 本地截断，sort_by 先全量排序")
class FinanceEtfHoldingsFetcher(Fetcher[FinanceEtfHoldingsQueryParams, list[FinanceEtfHoldingsData]]):
    """Fetcher for ConvexValue/FMP ETF holdings."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfHoldingsQueryParams:
        return FinanceEtfHoldingsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfHoldingsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        # The server ignores limit; request everything and truncate locally.
        coverage = SourceCoverage("convexvalue")
        rows = await fetch_fmp_collected(
            "etf/holdings", kwargs.get("collector"), symbol=query.symbol, coverage=coverage
        )
        return extracted_page(
            rows, None, coverage, collector=kwargs.get("collector")
        )  # finalize_list slices and counts

    @staticmethod
    def transform_data(
        query: FinanceEtfHoldingsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceEtfHoldingsData]]:
        del kwargs
        # Validate first so field aliases (e.g. ``weightPercentage``) resolve before sorting.
        records = [FinanceEtfHoldingsData.model_validate(row) for row in data]
        ordered = sort_records(records, sort_by=query.sort_by, sort_dir=query.sort_dir)
        limited = head(ordered, query.limit)
        meta = truncate_metadata(ordered, limited)
        if query.sort_by:
            meta["sort_by"] = query.sort_by
            meta["sort_dir"] = query.sort_dir
        extraction_metadata(data, into=meta)
        return AnnotatedResult(result=limited, metadata=meta)
