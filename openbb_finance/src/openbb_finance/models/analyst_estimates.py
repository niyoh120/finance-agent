"""Analyst estimates from ConvexValue /fmp/stable/analyst-estimates."""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.analyst_estimates import (
    AnalystEstimatesData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import (
    LIMIT_DESCRIPTION,
    SINGLE_ENTITY_OFFSET_FIELD,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
)


class FinanceAnalystEstimatesQueryParams(QueryParams):
    """Analyst estimates query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter"] = Field(default="annual")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["date", "symbol"] = Field(default="date", description=SORT_BY_DESCRIPTION)
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceAnalystEstimatesData(AnalystEstimatesData):
    """Analyst estimates row (22 FMP fields, all aligned via alias)."""

    __alias_dict__ = {
        "estimated_revenue_low": "revenueLow",
        "estimated_revenue_high": "revenueHigh",
        "estimated_revenue_avg": "revenueAvg",
        "estimated_sga_expense_low": "sgaExpenseLow",
        "estimated_sga_expense_high": "sgaExpenseHigh",
        "estimated_sga_expense_avg": "sgaExpenseAvg",
        "estimated_ebitda_low": "ebitdaLow",
        "estimated_ebitda_high": "ebitdaHigh",
        "estimated_ebitda_avg": "ebitdaAvg",
        "estimated_ebit_low": "ebitLow",
        "estimated_ebit_high": "ebitHigh",
        "estimated_ebit_avg": "ebitAvg",
        "estimated_net_income_low": "netIncomeLow",
        "estimated_net_income_high": "netIncomeHigh",
        "estimated_net_income_avg": "netIncomeAvg",
        "estimated_eps_low": "epsLow",
        "estimated_eps_high": "epsHigh",
        "estimated_eps_avg": "epsAvg",
        "number_analysts_estimated_revenue": "numAnalystsRevenue",
        "number_analysts_eps": "numAnalystsEps",
    }


@command("equity.estimates", "分析师预测（ConvexValue/FMP），按 date 降序")
class FinanceAnalystEstimatesFetcher(Fetcher[FinanceAnalystEstimatesQueryParams, list[FinanceAnalystEstimatesData]]):
    """Fetcher for ConvexValue/FMP analyst estimates."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceAnalystEstimatesQueryParams:
        return FinanceAnalystEstimatesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceAnalystEstimatesQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await fetch_fmp_collected(
            "analyst-estimates",
            kwargs.get("collector"),
            symbol=query.symbol,
            period=query.period,
            limit=query.limit,
            coverage=coverage,
        )
        return extracted_page(
            rows, None, coverage, collector=kwargs.get("collector")
        )  # finalize_list slices and counts

    @staticmethod
    def transform_data(
        query: FinanceAnalystEstimatesQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceAnalystEstimatesData]]:
        del kwargs
        result = finalize_list(
            data,
            FinanceAnalystEstimatesData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        extraction_metadata(data, into=result.metadata)
        return result
