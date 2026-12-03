"""Income statement from ConvexValue /fmp/stable/income-statement.

Inherits the standard openbb IncomeStatementData and mirrors the openbb-fmp
field layout: __alias_dict__ maps FMP camelCase -> openbb snake_case, and the
FMP-specific fields are redeclared as typed extensions. period defaults to
annual (CV/FMP supports annual, quarter, ttm). ``limit=None`` sends no limit
upstream; sorting and truncation happen locally in ``transform_data``.
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.income_statement import (
    IncomeStatementData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import finalize_list
from openbb_finance.models._fmp import cv_rows_snapshot
from openbb_finance.models._list_query import (
    LIMIT_DESCRIPTION,
    SINGLE_ENTITY_OFFSET_FIELD,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
)


class FinanceIncomeStatementQueryParams(QueryParams):
    """Income statement query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter", "ttm"] = Field(default="annual")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year", "filing_date"] = Field(
        default="period_ending", description=SORT_BY_DESCRIPTION
    )
    sort_dir: Literal["asc", "desc"] = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceIncomeStatementData(IncomeStatementData):
    """Income statement row (FMP field set, all retained)."""

    __alias_dict__ = {
        "period_ending": "date",
        "fiscal_period": "period",
        "fiscal_year": "calendarYear",
        "filing_date": "fillingDate",
        "accepted_date": "acceptedDate",
        "reported_currency": "reportedCurrency",
        "revenue": "revenue",
        "cost_of_revenue": "costOfRevenue",
        "gross_profit": "grossProfit",
        "general_and_admin_expense": "generalAndAdministrativeExpenses",
        "research_and_development_expense": "researchAndDevelopmentExpenses",
        "selling_and_marketing_expense": "sellingAndMarketingExpenses",
        "selling_general_and_admin_expense": "sellingGeneralAndAdministrativeExpenses",
        "other_expenses": "otherExpenses",
        "total_operating_expenses": "operatingExpenses",
        "cost_and_expenses": "costAndExpenses",
        "interest_income": "interestIncome",
        "total_interest_expense": "interestExpense",
        "depreciation_and_amortization": "depreciationAndAmortization",
        "ebit": "ebit",
        "ebitda": "ebitda",
        "total_operating_income": "operatingIncome",
        "total_other_income_expenses": "totalOtherIncomeExpensesNet",
        "total_pre_tax_income": "incomeBeforeTax",
        "income_tax_expense": "incomeTaxExpense",
        "consolidated_net_income": "netIncome",
        "basic_earnings_per_share": "eps",
        "diluted_earnings_per_share": "epsDiluted",
        "weighted_average_basic_shares_outstanding": "weightedAverageShsOut",
        "weighted_average_diluted_shares_outstanding": "weightedAverageShsOutDil",
    }

    filing_date: dateType | None = Field(default=None)
    accepted_date: datetime | None = Field(default=None)
    cik: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    revenue: int | None = Field(default=None)
    cost_of_revenue: int | None = Field(default=None)
    gross_profit: int | None = Field(default=None)
    general_and_admin_expense: int | None = Field(default=None)
    research_and_development_expense: int | None = Field(default=None)
    selling_and_marketing_expense: int | None = Field(default=None)
    selling_general_and_admin_expense: int | None = Field(default=None)
    other_expenses: int | None = Field(default=None)
    total_operating_expenses: int | None = Field(default=None)
    cost_and_expenses: int | None = Field(default=None)
    interest_income: int | None = Field(default=None)
    total_interest_expense: int | None = Field(default=None)
    net_interest_income: int | None = Field(default=None)
    depreciation_and_amortization: int | None = Field(default=None)
    ebit: int | None = Field(default=None)
    ebitda: int | None = Field(default=None)
    total_operating_income: int | None = Field(default=None)
    non_operating_income_excluding_interest: int | None = Field(default=None)
    net_income_from_continuing_operations: int | None = Field(default=None)
    net_income_from_discontinued_operations: int | None = Field(default=None)
    total_other_income_expenses: int | None = Field(default=None)
    total_pre_tax_income: int | None = Field(default=None)
    income_tax_expense: int | None = Field(default=None)
    other_adjustments_to_net_income: int | None = Field(default=None)
    net_income_deductions: int | None = Field(default=None)
    consolidated_net_income: int | None = Field(default=None)
    bottom_line_net_income: int | None = Field(default=None)
    basic_earnings_per_share: float | None = Field(default=None)
    diluted_earnings_per_share: float | None = Field(default=None)
    weighted_average_basic_shares_outstanding: int | None = Field(default=None)
    weighted_average_diluted_shares_outstanding: int | None = Field(default=None)


def _ttm_row(row: dict[str, Any]) -> dict[str, Any]:
    """A TTM statement row -> the standard field names (the ``TTM`` suffix stripped inside the shape
    check, so the standard model judges the normalized row); every stripped metric column must be a
    number or null — a metric printed as text is a malformed row."""
    from openbb_finance.models._fmp import StatementRow, strip_suffix_keep_case

    out = strip_suffix_keep_case(row, "TTM")
    StatementRow.model_validate(out)  # every metric finite; the standard model's aliases map the rest
    return out


@command("equity.fundamental.income", "利润表（ConvexValue/FMP），按 period_ending 降序")
class FinanceIncomeStatementFetcher(Fetcher[FinanceIncomeStatementQueryParams, list[FinanceIncomeStatementData]]):
    """Fetcher for ConvexValue/FMP income statements."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIncomeStatementQueryParams:
        return FinanceIncomeStatementQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceIncomeStatementQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        endpoint = "income-statement-ttm" if query.period == "ttm" else "income-statement"
        # Read through the snapshot path: the shared page check (identifying fields, types against the
        # standard model) runs per row, a mixed page keeps its valid rows and names its gap, and the
        # coverage is mirrored onto the collector once.
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            endpoint,
            kwargs.get("collector"),
            _ttm_row if query.period == "ttm" else (lambda r: r),
            coverage=coverage,
            symbol=query.symbol,
            period=None if query.period == "ttm" else query.period,
            limit=query.limit,
        )
        return extracted_page(rows, None, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceIncomeStatementQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceIncomeStatementData]]:
        del kwargs
        # Validate first so sort_by resolves aliases (period_ending comes from the HTTP row's ``date``).
        result = finalize_list(
            data, FinanceIncomeStatementData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(data, into=result.metadata)
        return result
