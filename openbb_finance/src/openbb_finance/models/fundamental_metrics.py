"""Key metrics from ConvexValue /fmp/stable/key-metrics and key-metrics-ttm: ``equity.fundamental.metrics``.

``period`` selects the path: ``annual`` / ``quarter`` read ``key-metrics?period=`` (the upstream keys carry no
suffix), ``ttm`` reads ``key-metrics-ttm`` (one row, every metric suffixed ``TTM``; the suffix is stripped so the
same field names validate, ``fiscal_period`` = ``TTM`` and the period end is left empty because the endpoint
prints none). The CV misspelling ``researchAndDevelopementToRevenue[TTM]`` is mapped onto
``research_and_development_to_revenue``. ``limit=None`` reads everything; sorting and truncation are local.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.key_metrics import KeyMetricsData
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extraction_metadata
from openbb_finance.models._cv_list import finalize_list
from openbb_finance.models._fmp import (
    LIMIT_DESCRIPTION,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
    camel_to_snake,
    cv_rows_snapshot,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none

#: Upstream misspellings on the CV/FMP key-metrics payloads (verified live 2026-11-30).
ALIAS_FIXES: dict[str, str] = {
    "research_and_developement_to_revenue": "research_and_development_to_revenue",
    "research_and_development_to_revenue_ttm": "research_and_development_to_revenue",
}


class FinanceKeyMetricsQueryParams(QueryParams):
    """Key metrics query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter", "ttm"] = Field(
        default="annual", description="annual (default), quarter or ttm."
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year"] = Field(default="period_ending", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceKeyMetricsData(KeyMetricsData):
    """Key metrics row (FMP field set, all retained)."""

    __alias_dict__ = {
        "period_ending": "date",
        "fiscal_period": "period",
        "fiscal_year": "calendarYear",
        "currency": "reportedCurrency",
    }

    period_ending: dateType | None = Field(default=None, description="Reporting period end; empty for TTM.")
    fiscal_period: str | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    market_cap: int | float | None = Field(default=None, description="Market capitalization.")
    enterprise_value: int | float | None = Field(default=None, description="Enterprise Value.")
    ev_to_sales: float | None = Field(default=None, description="Enterprise Value to Sales ratio.")
    ev_to_operating_cash_flow: float | None = Field(
        default=None, description="Enterprise Value to Operating Cash Flow ratio."
    )
    ev_to_free_cash_flow: float | None = Field(default=None, description="Enterprise Value to Free Cash Flow ratio.")
    ev_to_ebitda: float | None = Field(default=None, description="Enterprise Value to EBITDA ratio.")
    net_debt_to_ebitda: float | None = Field(default=None, description="Net Debt to EBITDA ratio.")
    current_ratio: float | None = Field(default=None, description="Current Ratio.")
    income_quality: float | None = Field(default=None, description="Income Quality.")
    graham_number: float | None = Field(default=None, description="Graham Number.")
    graham_net_net: float | None = Field(default=None, description="Graham Net Net.")
    tax_burden: float | None = Field(default=None, description="Tax Burden.")
    interest_burden: float | None = Field(default=None, description="Interest Burden.")
    working_capital: int | float | None = Field(default=None, description="Working Capital.")
    invested_capital: int | float | None = Field(default=None, description="Invested Capital.")
    return_on_assets: float | None = Field(default=None, description="Return on Assets.")
    operating_return_on_assets: float | None = Field(default=None, description="Operating Return on Assets.")
    return_on_tangible_assets: float | None = Field(default=None, description="Return on Tangible Assets.")
    return_on_equity: float | None = Field(default=None, description="Return on Equity.")
    return_on_invested_capital: float | None = Field(default=None, description="Return on Invested Capital.")
    return_on_capital_employed: float | None = Field(default=None, description="Return on Capital Employed.")
    earnings_yield: float | None = Field(default=None, description="Earnings Yield.")
    free_cash_flow_yield: float | None = Field(default=None, description="Free Cash Flow Yield.")
    capex_to_operating_cash_flow: float | None = Field(default=None, description="Capex to Operating Cash Flow.")
    capex_to_depreciation: float | None = Field(default=None, description="Capex to Depreciation.")
    capex_to_revenue: float | None = Field(default=None, description="Capex to Revenue.")
    sales_general_and_administrative_to_revenue: float | None = Field(default=None, description="SG&A to Revenue.")
    research_and_development_to_revenue: float | None = Field(default=None, description="R&D to Revenue.")
    stock_based_compensation_to_revenue: float | None = Field(
        default=None, description="Stock Based Compensation to Revenue."
    )
    intangibles_to_total_assets: float | None = Field(default=None, description="Intangibles to Total Assets.")
    average_receivables: int | float | None = Field(default=None, description="Average Receivables.")
    average_payables: int | float | None = Field(default=None, description="Average Payables.")
    average_inventory: int | float | None = Field(default=None, description="Average Inventory.")
    days_of_sales_outstanding: float | None = Field(default=None, description="Days of Sales Outstanding.")
    days_of_payables_outstanding: float | None = Field(default=None, description="Days of Payables Outstanding.")
    days_of_inventory_outstanding: float | None = Field(default=None, description="Days of Inventory Outstanding.")
    operating_cycle: float | None = Field(default=None, description="Operating Cycle.")
    cash_conversion_cycle: float | None = Field(default=None, description="Cash Conversion Cycle.")
    free_cash_flow_to_equity: float | None = Field(default=None, description="Free Cash Flow to Equity.")
    free_cash_flow_to_firm: float | None = Field(default=None, description="Free Cash Flow to Firm.")
    tangible_asset_value: int | float | None = Field(default=None, description="Tangible Asset Value.")
    net_current_asset_value: int | float | None = Field(default=None, description="Net Current Asset Value.")


def normalize_metrics_row(row: dict[str, Any], *, ttm: bool) -> dict[str, Any]:
    """Map upstream camelCase keys onto the standard snake_case names for the selected period.

    The TTM payload carries ``xxxTTM`` keys; the suffix is dropped so the same model validates. Keys that
    already are the standard names (``symbol``, ``date``, ``period``, ``calendarYear``) pass through.
    """
    out: dict[str, Any] = {}
    for key, value in row.items():
        name = key
        if ttm and key.endswith("TTM"):
            name = key[: -len("TTM")]
        snake = ALIAS_FIXES.get(camel_to_snake(name), camel_to_snake(name)) if name not in _PASSTHROUGH else name
        out[snake] = value
    out["symbol"] = row.get("symbol")
    if ttm:
        out["period"] = "TTM"
        out["calendarYear"] = None
        out.pop("date", None)
    else:
        out["date"] = row.get("date")
        out["period"] = row.get("period")
        out["calendarYear"] = row.get("calendarYear") or row.get("fiscalYear")
    return out


#: Keys that are already in the model's (snake_case or alias) form and must not be re-snaked.
_PASSTHROUGH = frozenset({"symbol", "date", "period", "calendarYear", "fiscalYear", "reportedCurrency"})


@command(
    "equity.fundamental.metrics", "关键指标（ConvexValue/FMP key-metrics）：年报 / 季报 / TTM，按 period_ending 降序"
)
class FinanceKeyMetricsFetcher(Fetcher[FinanceKeyMetricsQueryParams, list[FinanceKeyMetricsData]]):
    """Fetcher for ConvexValue/FMP key metrics."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceKeyMetricsQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceKeyMetricsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceKeyMetricsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        collector = kwargs.get("collector")
        # Normalization (TTM suffix stripping, the CV misspelling) runs *inside* the shape check, so
        # the row schema judges each row under the standard field names the model will validate.
        ttm = query.period == "ttm"
        coverage = SourceCoverage("convexvalue")
        if ttm:
            rows = await cv_rows_snapshot(
                "key-metrics-ttm",
                collector,
                lambda r: normalize_metrics_row(r, ttm=True),
                coverage=coverage,
                symbol=query.symbol,
            )
        else:
            # The whole series is read (the endpoint is one page); the caller's limit truncates locally
            # after the sort, so an early record can never be lost to an upstream pre-cut.
            rows = await cv_rows_snapshot(
                "key-metrics",
                collector,
                lambda r: normalize_metrics_row(r, ttm=False),
                coverage=coverage,
                symbol=query.symbol,
                period=query.period,
            )
        meta: dict[str, Any] = {"truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceKeyMetricsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceKeyMetricsData]]:
        del kwargs
        result = finalize_list(
            data, FinanceKeyMetricsData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(data, into=result.metadata)
        return result


__all__ = ["FinanceKeyMetricsData", "FinanceKeyMetricsFetcher", "FinanceKeyMetricsQueryParams"]
