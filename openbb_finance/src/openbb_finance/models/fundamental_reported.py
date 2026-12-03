"""As-reported financials from ConvexValue /fmp/stable/*-as-reported: ``equity.fundamental.reported``.

``statement_type`` selects the endpoint: ``income`` -> ``income-statement-as-reported``, ``balance`` ->
``balance-sheet-statement-as-reported``, ``cash`` -> ``cash-flow-statement-as-reported``, ``full`` ->
``financial-statement-full-as-reported``. ``period`` is ``annual`` or ``quarter``.

The upstream row is ``{symbol, date, fiscalYear, period, reportedCurrency?, data: {<xbrl-ish key>: value}}``.
The standard ``ReportedFinancialsData`` model runs a ``replace_zero`` validator that turns every ``0`` into
``None``; the plan requires the dynamic ``data`` columns to keep ``0``, ``0.0``, ``False`` and ``null``
each with its own value **and** type. The model here therefore overrides that validator: the standard
header (``period_ending`` / ``fiscal_period`` / ``fiscal_year``) is validated from the row, the dynamic
columns are flattened onto the record (standard header keys win on a collision), and every dynamic value
is passed through untouched. The result schema is marked dynamic so ``describe``/CLI do not list columns.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.reported_financials import ReportedFinancialsData
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field, model_validator

from openbb_finance.commands import command
from openbb_finance.models._fmp import (
    LIMIT_DESCRIPTION,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
    cv_rows,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none

StatementType = Literal["income", "balance", "cash", "full"]
ENDPOINTS: dict[str, str] = {
    "income": "income-statement-as-reported",
    "balance": "balance-sheet-statement-as-reported",
    "cash": "cash-flow-statement-as-reported",
    "full": "financial-statement-full-as-reported",
}


class FinanceReportedFinancialsQueryParams(QueryParams):
    """As-reported financials query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    statement_type: StatementType = Field(default="balance", description="income / balance (default) / cash / full.")
    period: Literal["annual", "quarter"] = Field(default="annual", description="annual (default) or quarter.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "fiscal_year"] = Field(default="period_ending", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceReportedFinancialsData(ReportedFinancialsData):
    """As-reported row: standard header + every dynamic column (0/0.0/False/null kept as given)."""

    # The standard names are the *only* validation aliases of the header fields: the flatten step
    # already writes them, and the Core Data base's camelCase alias generator would otherwise let a
    # dynamic column printed under a header's camelCase name (``periodEnding``) claim the field.
    period_ending: dateType | None = Field(default=None, validation_alias="period_ending")
    fiscal_period: str | None = Field(default=None, validation_alias="fiscal_period")
    fiscal_year: int | None = Field(default=None, validation_alias="fiscal_year")
    symbol: str | None = Field(default=None, validation_alias="symbol")
    reported_currency: str | None = Field(default=None, validation_alias="reported_currency")
    cik: str | None = Field(default=None, validation_alias="cik", coerce_numbers_to_str=True)

    @model_validator(mode="before")
    @classmethod
    def replace_zero(cls, values: Any) -> Any:
        """Override the standard model's ``replace_zero``: zeros, ``0.0`` and ``False`` are data here."""
        return values

    @model_validator(mode="before")
    @classmethod
    def _flatten(cls, values: Any) -> Any:
        """Flatten the dynamic ``data`` payload under the standard header, every value untouched."""
        return flatten_reported_row(values)


#: Header key -> the standard field it owns. A standard field is filled from the header only: a
#: dynamic column printed under a standard field's name (``data={"cik": ...}`` when the header has no
#: ``cik``) is the statement's own column, never the record's identity.
class FlattenedRow(dict):
    """An as-reported record already flattened (the dynamic ``data`` columns under the standard header
    fields). A distinct type — not a marker key inside the row — so a dynamic column the upstream
    names ``_flattened`` is a column, and a second pass (the model's ``before`` validator) recognises
    the record by its type."""


_HEADER_TO_STANDARD = {
    "symbol": "symbol",
    "date": "period_ending",
    "period": "fiscal_period",
    "fiscalYear": "fiscal_year",
    "reportedCurrency": "reported_currency",
    "cik": "cik",
}


def flatten_reported_row(values: Any) -> Any:
    """The as-reported row as the model validates it: the dynamic ``data`` columns (every value kept
    as printed) under the standard header fields, which are read from the header only."""
    if isinstance(values, FlattenedRow):
        return values  # already flattened (the shape check flattened once; the validator runs again)
    if not isinstance(values, dict):
        return values
    row = dict(values)
    payload = row.pop("data", None) if isinstance(row.get("data"), dict) else None
    out: dict[str, Any] = {}
    for key, value in (payload or {}).items():
        out[_safe_key(key)] = _typed(value)
    for key, standard in _HEADER_TO_STANDARD.items():
        out.pop(standard, None)  # a dynamic column under a standard name never fills it
        if key in row:
            out[standard] = row[key]  # present upstream: the header's statement, null included
    # Every dynamic column keeps its printed type (0 / 0.0 / False / null are data — the plan's
    # contract); the one thing it may never be is a float the JSON wire cannot carry (inf / nan), or
    # a non-scalar (an object / array where a figure belongs). Judged here on the columns alone; the
    # header is judged by the row schema afterwards.
    import math

    for key, value in (payload or {}).items():
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"dynamic column {key!r} is not finite: {value!r}")
        if value is not None and not isinstance(value, (bool, int, float, str)):
            raise ValueError(f"dynamic column {key!r} is not a scalar: {type(value).__name__}")
    return FlattenedRow(out)


def _safe_key(key: str) -> str:
    """A dynamic column key, kept exactly as the upstream printed it. pydantic ``extra="allow"``
    stores any string key, so no escaping is needed — and none may be done: an escaping that mapped
    ``-`` to ``_`` would collapse ``adjusted-EPS`` and ``x_adjusted_EPS`` onto one column and lose
    one of them. Only a blank key (which names nothing) is rejected upstream of here."""
    text = str(key)
    if not text.strip():
        raise ValueError("a dynamic column with a blank key")
    return text  # as printed: ``" EPS"`` and ``"EPS"`` are two columns


def _typed(value: Any) -> Any:
    """Keep the upstream JSON type: ``0`` stays int, ``0.0`` stays float, ``False`` stays bool, ``null`` stays None."""
    return value


@command(
    "equity.fundamental.reported",
    "原始报表（ConvexValue/FMP as-reported）：利润表 / 资产负债表 / 现金流量表 / 全表，动态列保留 0/0.0/False",
    dynamic_schema=True,
)
class FinanceReportedFinancialsFetcher(
    Fetcher[FinanceReportedFinancialsQueryParams, list[FinanceReportedFinancialsData]]
):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceReportedFinancialsQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceReportedFinancialsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceReportedFinancialsQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        from openbb_finance.models import _fmp_paging as paging
        from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, record_coverage

        # The whole statement is read (the endpoint is one page); the caller's limit truncates locally
        # after the sort, so an early record can never be lost to an upstream pre-cut.
        coverage = SourceCoverage("convexvalue")
        # The row is flattened *inside* the shape check and judged as the final record (the standard
        # model), so a dynamic column that would fail modelling — under a standard name or not — is a
        # named bad row, never a page failure.
        rows = await paging.read_snapshot(
            lambda: cv_rows(
                ENDPOINTS[query.statement_type],
                kwargs.get("collector"),
                flatten_reported_row,
                symbol=query.symbol,
                period=query.period,
            ),
            coverage=coverage,
            scope=ENDPOINTS[query.statement_type],
        )
        # Every row here passed the shared shape check (header existence, the flattened record against
        # the standard model): the rows are the result as they stand.
        record_coverage(kwargs.get("collector"), coverage, rows)  # the one place coverage reaches the collector
        meta: dict[str, Any] = {"truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceReportedFinancialsQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceReportedFinancialsData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata
        from openbb_finance.models._transforms import head, sort_records, truncate_metadata

        records = [FinanceReportedFinancialsData.model_validate(row) for row in data]
        rows = sort_records(records, sort_by=query.sort_by, sort_dir=query.sort_dir)
        limited = head(rows, query.limit)
        meta = truncate_metadata(rows, limited)
        extraction_metadata(
            data, into=meta
        )  # merges; a local truncation is kept  # the extraction's named gaps travel with the records
        if query.sort_by:
            meta["sort_by"] = query.sort_by
            meta["sort_dir"] = query.sort_dir
        return AnnotatedResult(result=limited, metadata=meta)


__all__ = ["FinanceReportedFinancialsData", "FinanceReportedFinancialsFetcher", "FinanceReportedFinancialsQueryParams"]
