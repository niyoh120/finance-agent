from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.cash_flow import (
    CashFlowStatementData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD

_ALIAS: dict[str, str] = {
    "period_ending": "date",
    "fiscal_period": "period",
    "fiscal_year": "calendarYear",
    "filing_date": "fillingDate",
    "accepted_date": "acceptedDate",
    "reported_currency": "reportedCurrency",
}


class FinanceCashFlowQueryParams(QueryParams):
    """Cash flow statement query."""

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


class FinanceCashFlowData(CashFlowStatementData):
    """Cash flow statement row (FMP field set, all retained)."""

    __alias_dict__ = _ALIAS

    filing_date: dateType | None = Field(default=None)
    accepted_date: datetime | None = Field(default=None)
    cik: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    accounts_payables: int | None = Field(default=None)
    accounts_receivables: int | None = Field(default=None)
    acquisitions_net: int | None = Field(default=None)
    capital_expenditure: int | None = Field(default=None)
    cash_at_beginning_of_period: int | None = Field(default=None)
    cash_at_end_of_period: int | None = Field(default=None)
    change_in_working_capital: int | None = Field(default=None)
    common_dividends_paid: int | None = Field(default=None)
    common_stock_issuance: int | None = Field(default=None)
    common_stock_repurchased: int | None = Field(default=None)
    deferred_income_tax: int | None = Field(default=None)
    depreciation_and_amortization: int | None = Field(default=None)
    effect_of_forex_changes_on_cash: int | None = Field(default=None)
    free_cash_flow: int | None = Field(default=None)
    income_taxes_paid: int | None = Field(default=None)
    interest_paid: int | None = Field(default=None)
    inventory: int | None = Field(default=None)
    investments_in_property_plant_and_equipment: int | None = Field(default=None)
    long_term_net_debt_issuance: int | None = Field(default=None)
    net_cash_provided_by_financing_activities: int | None = Field(default=None)
    net_cash_provided_by_investing_activities: int | None = Field(default=None)
    net_cash_provided_by_operating_activities: int | None = Field(default=None)
    net_change_in_cash: int | None = Field(default=None)
    net_common_stock_issuance: int | None = Field(default=None)
    net_debt_issuance: int | None = Field(default=None)
    net_dividends_paid: int | None = Field(default=None)
    net_income: int | None = Field(default=None)
    net_preferred_stock_issuance: int | None = Field(default=None)
    net_stock_issuance: int | None = Field(default=None)
    operating_cash_flow: int | None = Field(default=None)
    other_financing_activities: int | None = Field(default=None)
    other_investing_activities: int | None = Field(default=None)
    other_non_cash_items: int | None = Field(default=None)
    other_working_capital: int | None = Field(default=None)
    preferred_dividends_paid: int | None = Field(default=None)
    purchases_of_investments: int | None = Field(default=None)
    sales_maturities_of_investments: int | None = Field(default=None)
    short_term_net_debt_issuance: int | None = Field(default=None)
    stock_based_compensation: int | None = Field(default=None)


def _ttm_row(row: dict[str, Any]) -> dict[str, Any]:
    """A TTM statement row -> the standard field names (the ``TTM`` suffix stripped inside the shape
    check, so the standard model judges the normalized row); every stripped metric column must be a
    number or null — a metric printed as text is a malformed row."""
    from openbb_finance.models._fmp import StatementRow, strip_suffix_keep_case

    out = strip_suffix_keep_case(row, "TTM")
    StatementRow.model_validate(out)  # every metric finite; the standard model's aliases map the rest
    return out


@command("equity.fundamental.cash", "现金流量表（ConvexValue/FMP），按 period_ending 降序")
class FinanceCashFlowFetcher(Fetcher[FinanceCashFlowQueryParams, list[FinanceCashFlowData]]):
    """Fetcher for ConvexValue/FMP cash flow statements."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceCashFlowQueryParams:
        return FinanceCashFlowQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceCashFlowQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        # FMP exposes TTM via a dedicated endpoint; routing period=ttm to the
        # normal endpoint returns the same data as quarter.
        endpoint = "cash-flow-statement-ttm" if query.period == "ttm" else "cash-flow-statement"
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
        query: FinanceCashFlowQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceCashFlowData]]:
        del kwargs
        result = finalize_list(
            data,
            FinanceCashFlowData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        extraction_metadata(data, into=result.metadata)
        return result
