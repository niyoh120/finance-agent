from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.balance_sheet import (
    BalanceSheetData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD

# FMP camelCase -> snake_case. Special cases (period_ending etc.) follow the
# openbb standard model field names; the rest are mechanical conversions.
_ALIAS: dict[str, str] = {
    "period_ending": "date",
    "fiscal_period": "period",
    "fiscal_year": "calendarYear",
    "filing_date": "fillingDate",
    "accepted_date": "acceptedDate",
    "reported_currency": "reportedCurrency",
}


class FinanceBalanceSheetQueryParams(QueryParams):
    """Balance sheet query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter", "ttm"] = Field(default="annual")
    limit: int | None = Field(
        default=None,
        ge=1,
        description="Max records to return. None sends no limit upstream and does not truncate locally.",
    )
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year", "filing_date"] = Field(
        default="period_ending", description="Field to sort by locally (applied before limit)."
    )
    sort_dir: Literal["asc", "desc"] = Field(
        default="desc",
        description="Sort direction for sort_by (applied locally, before limit). None values always sort last.",
    )


class FinanceBalanceSheetData(BalanceSheetData):
    """Balance sheet row (FMP field set, all retained)."""

    __alias_dict__ = _ALIAS

    filing_date: dateType | None = Field(default=None)
    accepted_date: datetime | None = Field(default=None)
    cik: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    account_payables: int | None = Field(default=None)
    accounts_receivables: int | None = Field(default=None)
    accrued_expenses: int | None = Field(default=None)
    accumulated_other_comprehensive_income_loss: int | None = Field(default=None)
    additional_paid_in_capital: int | None = Field(default=None)
    capital_lease_obligations: int | None = Field(default=None)
    capital_lease_obligations_current: int | None = Field(default=None)
    capital_lease_obligations_non_current: int | None = Field(default=None)
    cash_and_cash_equivalents: int | None = Field(default=None)
    cash_and_short_term_investments: int | None = Field(default=None)
    common_stock: int | None = Field(default=None)
    deferred_revenue: int | None = Field(default=None)
    deferred_revenue_non_current: int | None = Field(default=None)
    deferred_tax_liabilities_non_current: int | None = Field(default=None)
    goodwill: int | None = Field(default=None)
    goodwill_and_intangible_assets: int | None = Field(default=None)
    intangible_assets: int | None = Field(default=None)
    inventory: int | None = Field(default=None)
    long_term_debt: int | None = Field(default=None)
    long_term_investments: int | None = Field(default=None)
    minority_interest: int | None = Field(default=None)
    net_debt: int | None = Field(default=None)
    net_receivables: int | None = Field(default=None)
    other_assets: int | None = Field(default=None)
    other_current_assets: int | None = Field(default=None)
    other_current_liabilities: int | None = Field(default=None)
    other_liabilities: int | None = Field(default=None)
    other_non_current_assets: int | None = Field(default=None)
    other_non_current_liabilities: int | None = Field(default=None)
    other_payables: int | None = Field(default=None)
    other_receivables: int | None = Field(default=None)
    other_total_stockholders_equity: int | None = Field(default=None)
    preferred_stock: int | None = Field(default=None)
    prepaids: int | None = Field(default=None)
    property_plant_equipment_net: int | None = Field(default=None)
    retained_earnings: int | None = Field(default=None)
    short_term_debt: int | None = Field(default=None)
    short_term_investments: int | None = Field(default=None)
    tax_assets: int | None = Field(default=None)
    tax_payables: int | None = Field(default=None)
    total_assets: int | None = Field(default=None)
    total_current_assets: int | None = Field(default=None)
    total_current_liabilities: int | None = Field(default=None)
    total_debt: int | None = Field(default=None)
    total_equity: int | None = Field(default=None)
    total_investments: int | None = Field(default=None)
    total_liabilities: int | None = Field(default=None)
    total_liabilities_and_total_equity: int | None = Field(default=None)
    total_non_current_assets: int | None = Field(default=None)
    total_non_current_liabilities: int | None = Field(default=None)
    total_payables: int | None = Field(default=None)
    total_stockholders_equity: int | None = Field(default=None)
    treasury_stock: int | None = Field(default=None)


def _ttm_row(row: dict[str, Any]) -> dict[str, Any]:
    """A TTM statement row -> the standard field names (the ``TTM`` suffix stripped inside the shape
    check, so the standard model judges the normalized row); every stripped metric column must be a
    number or null — a metric printed as text is a malformed row."""
    from openbb_finance.models._fmp import StatementRow, strip_suffix_keep_case

    out = strip_suffix_keep_case(row, "TTM")
    StatementRow.model_validate(out)  # every metric finite; the standard model's aliases map the rest
    return out


@command("equity.fundamental.balance", "资产负债表（ConvexValue/FMP），按 period_ending 降序")
class FinanceBalanceSheetFetcher(Fetcher[FinanceBalanceSheetQueryParams, list[FinanceBalanceSheetData]]):
    """Fetcher for ConvexValue/FMP balance sheets."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceBalanceSheetQueryParams:
        return FinanceBalanceSheetQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceBalanceSheetQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        endpoint = "balance-sheet-statement-ttm" if query.period == "ttm" else "balance-sheet-statement"
        coverage = SourceCoverage("convexvalue")
        rows = await fetch_fmp_collected(
            endpoint,
            kwargs.get("collector"),
            _ttm_row if query.period == "ttm" else (lambda r: r),
            coverage=coverage,
            symbol=query.symbol,
            period=None if query.period == "ttm" else query.period,
            limit=query.limit,
        )
        # Not sliced here: ``finalize_list`` sorts, slices and counts in transform_data.
        return extracted_page(rows, None, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceBalanceSheetQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceBalanceSheetData]]:
        del kwargs
        result = finalize_list(
            data,
            FinanceBalanceSheetData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        extraction_metadata(data, into=result.metadata)
        return result
