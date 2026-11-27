"""Senate (government) trades from ConvexValue /fmp/stable/senate-trades.

openbb's GovernmentTradesData is generic across chambers; we fix chamber to
'senate' because CV/FMP exposes that endpoint reliably. House/senate-trades
RSS endpoints exist but were unstable during probe (502), so we restrict to
senate-trades.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.government_trades import (
    GovernmentTradesData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION


class FinanceGovernmentTradesQueryParams(QueryParams):
    """Senate trades query.

    The CV/FMP senate-trades endpoint supports page-based pagination.
    from/to/after are NOT supported server-side (verified during probe).
    """

    symbol: str | None = Field(default=None, description=QUERY_DESCRIPTIONS.get("symbol", ""))
    chamber: Literal["senate"] = Field(default="senate")
    page: int | None = Field(default=None, ge=0, description="0-indexed page number. Server-side pagination.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    sort_by: Literal["transaction_date", "disclosure_date", "symbol"] = Field(
        default="transaction_date", description=SORT_BY_DESCRIPTION
    )
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceGovernmentTradesData(GovernmentTradesData):
    """Senate trade row (16 FMP fields retained as extensions)."""

    # GovernmentTradesData.date is required and validated via a camelCase
    # alias_generator; the FMP senate endpoint exposes transactionDate only,
    # so we copy it in transform_data rather than rely on __alias_dict__
    # (which loses to the generator-derived alias).

    first_name: str | None = Field(default=None)
    office: str | None = Field(default=None)
    district: str | None = Field(default=None)
    owner: str | None = Field(default=None)
    asset_description: str | None = Field(default=None)
    asset_type: str | None = Field(default=None)
    transaction_type: str | None = Field(default=None)
    amount: str | None = Field(default=None, description="Disclosed amount range.")
    capital_gains_over_200_usd: bool | None = Field(default=None)
    disclosure_date: dateType | None = Field(default=None)
    link: str | None = Field(default=None, description="Source disclosure URL.")
    senate_id: str | None = Field(default=None)
    comment: str | None = Field(default=None)


def _normalize_senate_rows(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map FMP senate keys to the names the standard model validates against."""
    rows: list[dict[str, Any]] = []
    for source_row in data:
        row = dict(source_row)
        if row.get("date") is None and row.get("transactionDate"):
            row["date"] = row["transactionDate"]
        if row.get("representative") is None:
            row["representative"] = row.get("lastName")
        # senate-trades uses the short key `type` for the action; the
        # standard GovernmentTradesData field is transaction_type, whose
        # auto camelCase alias (transactionType) does not match.
        if row.get("transaction_type") is None:
            row["transaction_type"] = row.get("type")
        # capitalGainsOver200USD has an acronym that the auto camelCase
        # alias generator would render as capitalGainsOver200Usd.
        if row.get("capital_gains_over_200_usd") is None:
            row["capital_gains_over_200_usd"] = row.get("capitalGainsOver200USD")
        rows.append(row)
    return rows


@command("government.trades", "参议院交易披露（ConvexValue/FMP），按 transaction_date 降序")
class FinanceGovernmentTradesFetcher(Fetcher[FinanceGovernmentTradesQueryParams, list[FinanceGovernmentTradesData]]):
    """Fetcher for ConvexValue/FMP senate trades."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceGovernmentTradesQueryParams:
        return FinanceGovernmentTradesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceGovernmentTradesQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        return await fetch_fmp_collected(
            "senate-trades",
            kwargs.get("collector"),
            symbol=query.symbol,
            page=query.page,
            limit=query.limit,
        )

    @staticmethod
    def transform_data(
        query: FinanceGovernmentTradesQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceGovernmentTradesData]]:
        del kwargs
        return finalize_list(
            _normalize_senate_rows(data),
            FinanceGovernmentTradesData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
