"""Statement growth from ConvexValue /fmp/stable/{income,balance-sheet,cash-flow}-statement-growth.

``equity.fundamental.income-growth`` / ``balance-growth`` / ``cash-growth`` (one command each, three Fetchers).
``period`` is ``annual`` (default) or ``quarter``; the endpoint is not paged server-side and is read
whole (``limit`` never goes upstream: sorting and truncation happen locally, in that order).

Upstream quirks handled here (verified live 2026-11-30): the cash-flow growth payload spells four keys
with ``Activites`` (``growthNetCashProvidedByOperatingActivites`` etc.), and the balance-sheet growth
payload prints ``reportedCurrency`` where the standard model's field is ``currency``.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from openbb_fmp.models.balance_sheet_growth import FMPBalanceSheetGrowthData
from openbb_fmp.models.cash_flow_growth import FMPCashFlowStatementGrowthData
from openbb_fmp.models.income_statement_growth import FMPIncomeStatementGrowthData
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import finalize_list
from openbb_finance.models._fmp import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION, cv_rows_snapshot
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none

#: Upstream key corrections applied to every growth row before validation.
GROWTH_KEY_FIXES: dict[str, str] = {
    "growthNetCashProvidedByOperatingActivites": "growthNetCashProvidedByOperatingActivities",
    "growthNetCashUsedForInvestingActivites": "growthNetCashUsedForInvestingActivities",
    "growthNetCashUsedProvidedByFinancingActivities": "growthNetCashUsedProvidedByFinancingActivities",
    "growthOtherFinancingActivites": "growthOtherFinancingActivities",
    "growthOtherInvestingActivites": "growthOtherInvestingActivities",
}


def fix_growth_keys(row: dict[str, Any]) -> dict[str, Any]:
    return {GROWTH_KEY_FIXES.get(k, k): v for k, v in row.items()}


class _GrowthQuery(QueryParams):
    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter"] = Field(default="annual", description="annual (default) or quarter.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year"] = Field(default="period_ending", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceIncomeGrowthQueryParams(_GrowthQuery):
    """Income statement growth query."""


class FinanceBalanceGrowthQueryParams(_GrowthQuery):
    """Balance sheet growth query."""


class FinanceCashGrowthQueryParams(_GrowthQuery):
    """Cash flow statement growth query."""


_HEAD_ALIASES: dict[str, str] = {
    "period_ending": "date",
    "fiscal_year": "calendarYear",
    "fiscal_period": "period",
}


class FinanceIncomeGrowthData(FMPIncomeStatementGrowthData):
    """Income statement growth row.

    Inherits ``openbb_fmp``'s pure model (same field set and FMP aliases — the two providers map the
    identical payload the same way); the data still travels through ``cv.fetch_fmp``.
    """

    __alias_dict__ = {
        **FMPIncomeStatementGrowthData.__alias_dict__,
        **_HEAD_ALIASES,
    }

    period_ending: dateType | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    fiscal_period: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    growth_revenue: float | None = Field(default=None, description="Growth rate of total revenue.")
    growth_cost_of_revenue: float | None = Field(default=None, description="Growth rate of cost of goods sold.")
    growth_gross_profit: float | None = Field(default=None, description="Growth rate of gross profit.")
    growth_gross_profit_margin: float | None = Field(default=None, description="Growth rate of gross profit margin.")
    growth_general_and_admin_expense: float | None = Field(default=None, description="Growth rate of G&A expenses.")
    growth_research_and_development_expense: float | None = Field(
        default=None, description="Growth rate of R&D expenses."
    )
    growth_selling_and_marketing_expense: float | None = Field(
        default=None, description="Growth rate of selling & marketing."
    )
    growth_other_expenses: float | None = Field(default=None, description="Growth rate of other operating expenses.")
    growth_operating_expenses: float | None = Field(
        default=None, description="Growth rate of total operating expenses."
    )
    growth_cost_and_expenses: float | None = Field(default=None, description="Growth rate of total costs and expenses.")
    growth_depreciation_and_amortization: float | None = Field(default=None, description="Growth rate of D&A.")
    growth_interest_income: float | None = Field(default=None, description="Growth rate of interest income.")
    growth_interest_expense: float | None = Field(default=None, description="Growth rate of interest expenses.")
    growth_net_interest_income: float | None = Field(default=None, description="Growth rate of net interest income.")
    growth_ebit: float | None = Field(default=None, description="Growth rate of EBIT.")
    growth_ebitda: float | None = Field(default=None, description="Growth rate of EBITDA.")
    growth_operating_income: float | None = Field(default=None, description="Growth rate of operating income.")
    growth_non_operating_income_excluding_interest: float | None = Field(default=None)
    growth_total_other_income_expenses_net: float | None = Field(default=None)
    growth_other_adjustments_to_net_income: float | None = Field(default=None)
    growth_net_income_deductions: float | None = Field(default=None)
    growth_income_before_tax: float | None = Field(default=None, description="Growth rate of income before taxes.")
    growth_income_tax_expense: float | None = Field(default=None, description="Growth rate of income tax expenses.")
    growth_net_income_from_continuing_operations: float | None = Field(default=None)
    growth_consolidated_net_income: float | None = Field(default=None, description="Growth rate of net income.")
    growth_basic_earings_per_share: float | None = Field(default=None, description="Growth rate of EPS.")
    growth_diluted_earnings_per_share: float | None = Field(default=None, description="Growth rate of diluted EPS.")
    growth_weighted_average_basic_shares_outstanding: float | None = Field(default=None)
    growth_weighted_average_diluted_shares_outstanding: float | None = Field(default=None)


class FinanceBalanceGrowthData(FMPBalanceSheetGrowthData):
    """Balance sheet growth row.

    Inherits ``openbb_fmp``'s pure model (same field set and FMP aliases); the data still travels
    through ``cv.fetch_fmp``.
    """

    __alias_dict__ = {
        **FMPBalanceSheetGrowthData.__alias_dict__,
        **_HEAD_ALIASES,
    }

    period_ending: dateType | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    fiscal_period: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    growth_cash_and_cash_equivalents: float | None = Field(default=None)
    growth_short_term_investments: float | None = Field(default=None)
    growth_cash_and_short_term_investments: float | None = Field(default=None)
    growth_accounts_receivables: float | None = Field(default=None)
    growth_other_receivables: float | None = Field(default=None)
    growth_net_receivables: float | None = Field(default=None)
    growth_inventory: float | None = Field(default=None)
    growth_other_current_assets: float | None = Field(default=None)
    growth_total_current_assets: float | None = Field(default=None)
    growth_property_plant_equipment_net: float | None = Field(default=None)
    growth_goodwill: float | None = Field(default=None)
    growth_intangible_assets: float | None = Field(default=None)
    growth_goodwill_and_intangible_assets: float | None = Field(default=None)
    growth_long_term_investments: float | None = Field(default=None)
    growth_tax_assets: float | None = Field(default=None)
    growth_other_non_current_assets: float | None = Field(default=None)
    growth_total_non_current_assets: float | None = Field(default=None)
    growth_other_assets: float | None = Field(default=None)
    growth_total_assets: float | None = Field(default=None)
    growth_account_payables: float | None = Field(default=None)
    growth_other_payables: float | None = Field(default=None)
    growth_total_payables: float | None = Field(default=None)
    growth_accrued_expenses: float | None = Field(default=None)
    growth_prepaid_expenses: float | None = Field(default=None)
    growth_capital_lease_obligations_current: float | None = Field(default=None)
    growth_short_term_debt: float | None = Field(default=None)
    growth_tax_payables: float | None = Field(default=None)
    growth_deferred_revenue: float | None = Field(default=None)
    growth_other_current_liabilities: float | None = Field(default=None)
    growth_total_current_liabilities: float | None = Field(default=None)
    growth_deferred_revenue_non_current: float | None = Field(default=None)
    growth_long_term_debt: float | None = Field(default=None)
    growth_deferred_tax_liabilities_non_current: float | None = Field(default=None)
    growth_other_non_current_liabilities: float | None = Field(default=None)
    growth_total_non_current_liabilities: float | None = Field(default=None)
    growth_other_liabilities: float | None = Field(default=None)
    growth_total_liabilities: float | None = Field(default=None)
    growth_retained_earnings: float | None = Field(default=None)
    growth_accumulated_other_comprehensive_income: float | None = Field(default=None)
    growth_minority_interest: float | None = Field(default=None)
    growth_additional_paid_in_capital: float | None = Field(default=None)
    growth_other_total_shareholders_equity: float | None = Field(default=None)
    growth_total_shareholders_equity: float | None = Field(default=None)
    growth_common_stock: float | None = Field(default=None)
    growth_preferred_stock: float | None = Field(default=None)
    growth_treasury_stock: float | None = Field(default=None)
    growth_total_equity: float | None = Field(default=None)
    growth_total_liabilities_and_shareholders_equity: float | None = Field(default=None)
    growth_total_investments: float | None = Field(default=None)
    growth_total_debt: float | None = Field(default=None)
    growth_net_debt: float | None = Field(default=None)


class FinanceCashGrowthData(FMPCashFlowStatementGrowthData):
    """Cash flow statement growth row.

    Inherits ``openbb_fmp``'s pure model (same field set and FMP aliases); the CV 'Activites'
    spellings are corrected in the response pre-processing (``fix_growth_keys``).
    """

    __alias_dict__ = {
        **FMPCashFlowStatementGrowthData.__alias_dict__,
        **_HEAD_ALIASES,
    }

    period_ending: dateType | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    fiscal_period: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    reported_currency: str | None = Field(default=None)
    growth_net_income: float | None = Field(default=None)
    growth_depreciation_and_amortization: float | None = Field(default=None)
    growth_deferred_income_tax: float | None = Field(default=None)
    growth_stock_based_compensation: float | None = Field(default=None)
    growth_change_in_working_capital: float | None = Field(default=None)
    growth_account_receivables: float | None = Field(default=None)
    growth_inventory: float | None = Field(default=None)
    growth_account_payable: float | None = Field(default=None)
    growth_other_working_capital: float | None = Field(default=None)
    growth_other_non_cash_items: float | None = Field(default=None)
    growth_net_cash_from_operating_activities: float | None = Field(default=None)
    growth_purchase_of_property_plant_and_equipment: float | None = Field(default=None)
    growth_acquisitions: float | None = Field(default=None)
    growth_purchase_of_investment_securities: float | None = Field(default=None)
    growth_sale_and_maturity_of_investments: float | None = Field(default=None)
    growth_other_investing_activities: float | None = Field(default=None)
    growth_net_cash_from_investing_activities: float | None = Field(default=None)
    growth_short_term_net_debt_issuance: float | None = Field(default=None)
    growth_long_term_net_debt_issuance: float | None = Field(default=None)
    growth_net_debt_issuance: float | None = Field(default=None)
    growth_repayment_of_debt: float | None = Field(default=None)
    growth_common_equity_issuance: float | None = Field(default=None)
    growth_common_equity_repurchased: float | None = Field(default=None)
    growth_net_equity_issuance: float | None = Field(default=None)
    growth_dividends_paid: float | None = Field(default=None)
    growth_preferred_dividends_paid: float | None = Field(default=None)
    growth_other_financing_activities: float | None = Field(default=None)
    growth_net_cash_from_financing_activities: float | None = Field(default=None)
    growth_effect_of_exchange_rate_changes_on_cash: float | None = Field(default=None)
    growth_net_change_in_cash_and_equivalents: float | None = Field(default=None)
    growth_cash_at_beginning_of_period: float | None = Field(default=None)
    growth_cash_at_end_of_period: float | None = Field(default=None)
    growth_operating_cash_flow: float | None = Field(default=None)
    growth_capital_expenditure: float | None = Field(default=None)
    growth_income_taxes_paid: float | None = Field(default=None)
    growth_interest_paid: float | None = Field(default=None)
    growth_free_cash_flow: float | None = Field(default=None)


def _transform(query: Any, data: list[dict[str, Any]], data_cls: type) -> AnnotatedResult[list[Any]]:
    result = finalize_list(data, data_cls, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit)
    extraction_metadata(data, into=result.metadata)  # the read's named gaps travel with the rows
    return result


def _query(params: dict[str, Any], cls: type) -> Any:
    params = dict(params)
    params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
    return cls(**params)


@command(
    "equity.fundamental.income-growth", "利润表增长（ConvexValue/FMP income-statement-growth），按 period_ending 降序"
)
class FinanceIncomeGrowthFetcher(Fetcher[FinanceIncomeGrowthQueryParams, list[FinanceIncomeGrowthData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIncomeGrowthQueryParams:
        return _query(params, FinanceIncomeGrowthQueryParams)

    @staticmethod
    async def aextract_data(
        query: FinanceIncomeGrowthQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            "income-statement-growth",
            kwargs.get("collector"),
            fix_growth_keys,
            coverage=coverage,
            symbol=query.symbol,
            period=query.period,
        )
        return extracted_page(rows, None, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceIncomeGrowthQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceIncomeGrowthData]]:
        del kwargs
        return _transform(query, data, FinanceIncomeGrowthData)


@command(
    "equity.fundamental.balance-growth",
    "资产负债表增长（ConvexValue/FMP balance-sheet-statement-growth），按 period_ending 降序",
)
class FinanceBalanceGrowthFetcher(Fetcher[FinanceBalanceGrowthQueryParams, list[FinanceBalanceGrowthData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceBalanceGrowthQueryParams:
        return _query(params, FinanceBalanceGrowthQueryParams)

    @staticmethod
    async def aextract_data(
        query: FinanceBalanceGrowthQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            "balance-sheet-statement-growth",
            kwargs.get("collector"),
            fix_growth_keys,
            coverage=coverage,
            symbol=query.symbol,
            period=query.period,
        )
        return extracted_page(rows, None, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceBalanceGrowthQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceBalanceGrowthData]]:
        del kwargs
        return _transform(query, data, FinanceBalanceGrowthData)


@command(
    "equity.fundamental.cash-growth",
    "现金流量表增长（ConvexValue/FMP cash-flow-statement-growth），按 period_ending 降序",
)
class FinanceCashGrowthFetcher(Fetcher[FinanceCashGrowthQueryParams, list[FinanceCashGrowthData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceCashGrowthQueryParams:
        return _query(params, FinanceCashGrowthQueryParams)

    @staticmethod
    async def aextract_data(
        query: FinanceCashGrowthQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            "cash-flow-statement-growth",
            kwargs.get("collector"),
            fix_growth_keys,
            coverage=coverage,
            symbol=query.symbol,
            period=query.period,
        )
        return extracted_page(rows, None, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceCashGrowthQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceCashGrowthData]]:
        del kwargs
        return _transform(query, data, FinanceCashGrowthData)


__all__ = [
    "FinanceBalanceGrowthData",
    "FinanceBalanceGrowthFetcher",
    "FinanceBalanceGrowthQueryParams",
    "FinanceCashGrowthData",
    "FinanceCashGrowthFetcher",
    "FinanceCashGrowthQueryParams",
    "FinanceIncomeGrowthData",
    "FinanceIncomeGrowthFetcher",
    "FinanceIncomeGrowthQueryParams",
]
