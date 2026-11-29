"""Insider trading from ConvexValue /fmp/stable/insider-trading/search."""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.insider_trading import (
    InsiderTradingData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION


class FinanceInsiderTradingQueryParams(QueryParams):
    """Insider trading query.

    transaction_type and after are server-side filters (FMP supports them).
    Common transaction_type codes: P-Purchase, S-Sale, M-Exempt, F-InKind,
    J-Other, G-Gift. sort_by/sort_dir/limit are applied locally.
    """

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    transaction_type: str | None = Field(
        default=None,
        description="FMP transaction code, e.g. P-Purchase, S-Sale. Server-side filter.",
    )
    after: str | None = Field(
        default=None,
        description="Only trades after this date (YYYY-MM-DD). Server-side filter.",
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    sort_by: Literal["filing_date", "transaction_date", "symbol"] = Field(
        default="filing_date", description=SORT_BY_DESCRIPTION
    )
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceInsiderTradingData(InsiderTradingData):
    """Insider trade row (16 FMP fields, aligned via alias)."""

    __alias_dict__ = {
        "owner_cik": "reportingCik",
        "owner_name": "reportingName",
        "owner_title": "typeOfOwner",
        "ownership_type": "directOrIndirect",
        "security_type": "securityName",
        "transaction_price": "price",
        "acquisition_or_disposition": "acquisitionOrDisposition",
        "filing_url": "link",
        "company_cik": "cik",
    }

    form_type: str | None = Field(default=None)


@command("stocks.insider-trading", "内部人交易（ConvexValue/FMP），按 filing_date 降序")
class FinanceInsiderTradingFetcher(Fetcher[FinanceInsiderTradingQueryParams, list[FinanceInsiderTradingData]]):
    """Fetcher for ConvexValue/FMP insider trades."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceInsiderTradingQueryParams:
        return FinanceInsiderTradingQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceInsiderTradingQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        return await fetch_fmp_collected(
            "insider-trading/search",
            kwargs.get("collector"),
            symbol=query.symbol,
            transactionType=query.transaction_type,
            after=query.after,
            limit=query.limit,
        )

    @staticmethod
    def transform_data(
        query: FinanceInsiderTradingQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceInsiderTradingData]]:
        del kwargs
        return finalize_list(
            data,
            FinanceInsiderTradingData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
