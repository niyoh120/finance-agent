from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.financial_ratios import (
    FinancialRatiosData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._fmp import strip_suffix
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import require_positive_int_or_none

_ALIAS: dict[str, str] = {
    "period_ending": "date",
    "fiscal_period": "period",
    "fiscal_year": "calendarYear",
    "reported_currency": "reportedCurrency",
    # Acronym that the auto camelCase generator would render as netIncomePerEbt.
    "net_income_per_ebt": "netIncomePerEBT",
}


class FinanceFinancialRatiosQueryParams(QueryParams):
    """Financial ratios query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter", "ttm"] = Field(
        default="annual",
        description="annual (default), quarter, or ttm (ratios-ttm: the latest trailing-twelve-month row).",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        description="Max records to return. None sends no limit upstream and does not truncate locally.",
    )
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year"] = Field(
        default="period_ending", description="Field to sort by locally (applied before limit)."
    )
    sort_dir: Literal["asc", "desc"] = Field(
        default="desc",
        description="Sort direction for sort_by (applied locally, before limit). None values always sort last.",
    )


class FinanceFinancialRatiosData(FinancialRatiosData):
    """Financial ratios row (FMP field set, all retained)."""

    __alias_dict__ = _ALIAS

    period_ending: dateType | None = Field(
        default=None, description="Reporting period end; empty for TTM (not printed upstream)."
    )
    fiscal_period: str | None = Field(default=None, description="FY / Q1..Q4 / TTM.")
    fiscal_year: int | None = Field(default=None)

    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    asset_turnover: float | None = Field(default=None)
    book_value_per_share: float | None = Field(default=None)
    bottom_line_profit_margin: float | None = Field(default=None)
    capex_per_share: float | None = Field(default=None)
    capital_expenditure_coverage_ratio: float | None = Field(default=None)
    cash_per_share: float | None = Field(default=None)
    cash_ratio: float | None = Field(default=None)
    continuous_operations_profit_margin: float | None = Field(default=None)
    current_ratio: float | None = Field(default=None)
    debt_service_coverage_ratio: float | None = Field(default=None)
    debt_to_assets_ratio: float | None = Field(default=None)
    debt_to_capital_ratio: float | None = Field(default=None)
    debt_to_equity_ratio: float | None = Field(default=None)
    debt_to_market_cap: float | None = Field(default=None)
    dividend_paid_and_capex_coverage_ratio: float | None = Field(default=None)
    dividend_payout_ratio: float | None = Field(default=None)
    dividend_per_share: float | None = Field(default=None)
    dividend_yield: float | None = Field(default=None)
    dividend_yield_percentage: float | None = Field(default=None)
    ebit_margin: float | None = Field(default=None)
    ebitda_margin: float | None = Field(default=None)
    ebt_per_ebit: float | None = Field(default=None)
    effective_tax_rate: float | None = Field(default=None)
    enterprise_value_multiple: float | None = Field(default=None)
    financial_leverage_ratio: float | None = Field(default=None)
    fixed_asset_turnover: float | None = Field(default=None)
    forward_price_to_earnings_growth_ratio: float | None = Field(default=None)
    free_cash_flow_operating_cash_flow_ratio: float | None = Field(default=None)
    free_cash_flow_per_share: float | None = Field(default=None)
    gross_profit_margin: float | None = Field(default=None)
    interest_coverage_ratio: float | None = Field(default=None)
    interest_debt_per_share: float | None = Field(default=None)
    inventory_turnover: float | None = Field(default=None)
    long_term_debt_to_capital_ratio: float | None = Field(default=None)
    net_income_per_ebt: float | None = Field(
        default=None, description="Net income / EBT (alias netIncomePerEBTTTM for ttm)."
    )
    net_income_per_share: float | None = Field(default=None)
    net_profit_margin: float | None = Field(default=None)
    operating_cash_flow_coverage_ratio: float | None = Field(default=None)
    operating_cash_flow_per_share: float | None = Field(default=None)
    operating_cash_flow_ratio: float | None = Field(default=None)
    operating_cash_flow_sales_ratio: float | None = Field(default=None)
    operating_profit_margin: float | None = Field(default=None)
    payables_turnover: float | None = Field(default=None)
    pretax_profit_margin: float | None = Field(default=None)
    price_to_book_ratio: float | None = Field(default=None)
    price_to_earnings_growth_ratio: float | None = Field(default=None)
    price_to_earnings_ratio: float | None = Field(default=None)
    price_to_fair_value: float | None = Field(default=None)
    price_to_free_cash_flow_ratio: float | None = Field(default=None)
    price_to_operating_cash_flow_ratio: float | None = Field(default=None)
    price_to_sales_ratio: float | None = Field(default=None)
    quick_ratio: float | None = Field(default=None)
    receivables_turnover: float | None = Field(default=None)
    revenue_per_share: float | None = Field(default=None)
    shareholders_equity_per_share: float | None = Field(default=None)
    short_term_operating_cash_flow_coverage_ratio: float | None = Field(default=None)
    solvency_ratio: float | None = Field(default=None)
    tangible_book_value_per_share: float | None = Field(default=None)
    working_capital_turnover_ratio: float | None = Field(default=None)


def _strip_ttm(row: dict[str, Any]) -> dict[str, Any]:
    """``ratios-ttm`` row -> standard field names (the shared suffix strip); ``fiscal_period`` = TTM, no
    period end (none is printed)."""
    out = strip_suffix(row, "TTM")
    out.setdefault("symbol", row.get("symbol"))
    out["period"] = "TTM"
    out["calendarYear"] = None
    out.pop("date", None)
    return out


@command("equity.fundamental.ratios", "财务比率（ConvexValue/FMP）：年报 / 季报 / TTM，按 period_ending 降序")
class FinanceFinancialRatiosFetcher(Fetcher[FinanceFinancialRatiosQueryParams, list[FinanceFinancialRatiosData]]):
    """Fetcher for ConvexValue/FMP financial ratios."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceFinancialRatiosQueryParams:
        params = dict(params)
        # A bool / float / string limit must be rejected on the raw value (pydantic would coerce True -> 1).
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceFinancialRatiosQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceFinancialRatiosQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        if query.period == "ttm":
            # ratios-ttm answers one row with every field suffixed TTM (netIncomePerEBTTTM included);
            # the suffix is stripped here so the standard field names validate, and the reporting period
            # is marked TTM with the period end left empty (the endpoint prints no date).
            # The TTM suffix is stripped *inside* the shape check, so the row schema judges the row
            # under the standard field names the model will validate.
            rows = await fetch_fmp_collected(
                "ratios-ttm",
                kwargs.get("collector"),
                _strip_ttm,
                symbol=query.symbol,
                limit=query.limit,
                coverage=coverage,
            )
        else:
            rows = await fetch_fmp_collected(
                "ratios",
                kwargs.get("collector"),
                symbol=query.symbol,
                period=query.period,
                limit=query.limit,
                coverage=coverage,
            )
        # The snapshot path already mirrored this coverage onto the collector; only publish it here.
        meta: dict[str, Any] = {"truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceFinancialRatiosQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceFinancialRatiosData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        result = finalize_list(
            data,
            FinanceFinancialRatiosData,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        extraction_metadata(
            data, into=result.metadata
        )  # merges; a local truncation is kept  # the read's named gaps travel with the rows
        return result
