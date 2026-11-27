"""SEC 8-K filings from ConvexValue /fmp/stable/sec-filings-8k."""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.company_filings import (
    CompanyFilingsData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION


class FinanceCompanyFilingsQueryParams(QueryParams):
    """SEC 8-K filings query.

    from/to (YYYY-MM-DD) and page are server-side filters supported by FMP.
    """

    symbol: str | None = Field(default=None, description=QUERY_DESCRIPTIONS.get("symbol", ""))
    from_date: str | None = Field(default=None, description="Start date (YYYY-MM-DD). Server-side filter.")
    to_date: str | None = Field(default=None, description="End date (YYYY-MM-DD). Server-side filter.")
    page: int | None = Field(default=None, description="Page number. Server-side pagination.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    sort_by: Literal["filing_date", "accepted_date"] = Field(default="filing_date", description=SORT_BY_DESCRIPTION)
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceCompanyFilingsData(CompanyFilingsData):
    """SEC 8-K filing row."""

    __alias_dict__ = {
        "filing_date": "filingDate",
        "report_type": "formType",
        "report_url": "finalLink",
    }

    accepted_date: dateType | None = Field(default=None)
    cik: str | None = Field(default=None)
    has_financials: bool | None = Field(default=None)
    link: str | None = Field(default=None, description="Standard filing URL.")


@command("stocks.filings", "SEC 8-K 文件（ConvexValue/FMP），按 filing_date 降序")
class FinanceCompanyFilingsFetcher(Fetcher[FinanceCompanyFilingsQueryParams, list[FinanceCompanyFilingsData]]):
    """Fetcher for ConvexValue/FMP SEC 8-K filings."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceCompanyFilingsQueryParams:
        return FinanceCompanyFilingsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceCompanyFilingsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        return await fetch_fmp_collected(
            "sec-filings-8k",
            kwargs.get("collector"),
            symbol=query.symbol,
            **{"from": query.from_date, "to": query.to_date},
            page=query.page,
            limit=query.limit,
        )

    @staticmethod
    def transform_data(
        query: FinanceCompanyFilingsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceCompanyFilingsData]]:
        del kwargs
        return finalize_list(
            data,
            FinanceCompanyFilingsData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
