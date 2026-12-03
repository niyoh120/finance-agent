"""Revenue by geography / business line from ConvexValue /fmp/stable/revenue-*-segmentation.

``equity.fundamental.revenue-geographic`` -> ``revenue-geographic-segmentation``,
``equity.fundamental.revenue-segment`` -> ``revenue-product-segmentation`` (``structure=flat``). Each upstream row is
``{symbol, date, fiscalYear, period, data: {<region | business line>: revenue}}``; it is flattened to one
output row per segment with ``period_ending`` / ``fiscal_period`` / ``fiscal_year`` from the header.
``period`` is ``annual`` (default) or ``quarter``.
"""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.revenue_business_line import RevenueBusinessLineData
from openbb_core.provider.standard_models.revenue_geographic import RevenueGeographicData
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extraction_metadata
from openbb_finance.models._fmp import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION, cv_rows_snapshot
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none


class _SegmentQuery(QueryParams):
    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    period: Literal["annual", "quarter"] = Field(default="annual", description="annual (default) or quarter.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["period_ending", "revenue", "fiscal_year"] = Field(
        default="period_ending", description=SORT_BY_DESCRIPTION
    )
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceRevenueGeographicQueryParams(_SegmentQuery):
    """Revenue by geography query."""


class FinanceRevenueSegmentQueryParams(_SegmentQuery):
    """Revenue by business line / product segment query."""


class FinanceRevenueGeographicData(RevenueGeographicData):
    """Revenue attributed to a region for one reporting period."""

    period_ending: dateType | None = Field(default=None, description="Reporting period end.")
    fiscal_period: str | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    filing_date: dateType | None = Field(default=None)
    symbol: str | None = Field(default=None)
    region: str | None = Field(default=None, description="Region (``Segment`` suffix removed).")
    revenue: int | float | None = Field(default=None, description="Revenue attributed to the region.")


class FinanceRevenueSegmentData(RevenueBusinessLineData):
    """Revenue attributed to a business line for one reporting period."""

    period_ending: dateType | None = Field(default=None, description="Reporting period end.")
    fiscal_period: str | None = Field(default=None)
    fiscal_year: int | None = Field(default=None)
    filing_date: dateType | None = Field(default=None)
    symbol: str | None = Field(default=None)
    business_line: str | None = Field(default=None, description="Business line / product segment.")
    revenue: int | float | None = Field(default=None, description="Revenue attributed to the business line.")


def flatten_segments(
    rows: list[dict[str, Any]],
    *,
    kind: Literal["region", "business_line"],
    model: type,
    collector: Any = None,
    coverage: Any = None,
) -> list[dict[str, Any]]:
    """One output row per (period, segment); ``null`` revenues are skipped; ``0`` is kept.

    Each period row is judged *in this order*, so the three outcomes never masquerade as each other:
    the period itself (``date`` must parse — a row without a valid period is malformed whatever else
    it carries), then its segment payload (not an object = malformed; empty or all-null = the
    legitimate "no segment reported"), then each expanded record against *model* (a revenue that will
    not parse is a malformed segment, the period's other segments stand). The malformed rows and
    segments are named as one gap on *coverage* and mirrored onto *collector* once (the read's own gap
    is recorded separately by the snapshot path); a page with nothing valid left is a failed request,
    a page of valid periods reporting no segment is an empty success.
    """
    from datetime import date as dateType

    from openbb_finance.models._fmp import check_row_schema
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows, ConvexValuePayloadError

    out: list[dict[str, Any]] = []
    malformed = 0  # period rows without a valid period or with a non-object payload
    dropped = 0  # expanded segments whose revenue would not parse
    empty_payload = 0  # valid periods reporting no segment (empty object or all-null values)
    for row in rows:
        try:
            dateType.fromisoformat(str(row.get("date") or "").strip())
        except ValueError:
            malformed += 1  # the period is judged as a whole: a date with trailing text names no period
            continue
        data = row.get("data")
        if not isinstance(data, dict):
            malformed += 1
            continue
        if not data or all(value is None for value in data.values()):
            empty_payload += 1
            continue
        for name, value in data.items():
            if value is None:
                continue
            label = str(name).strip()
            if kind == "region":
                label = label.replace("Segment", "").strip()
            record = {
                "symbol": row.get("symbol"),
                "period_ending": row.get("date"),
                "fiscal_year": row.get("fiscalYear"),
                "fiscal_period": row.get("period"),
                "filing_date": row.get("filingDate"),
                kind: label,
                "revenue": value,
            }
            if check_row_schema(record, model) is not None:
                dropped += 1
                continue
            out.append(record)
    # A page with no usable period and no legitimately empty one is a failed request; a page that has
    # valid periods (some reporting no segment, some whose segments would not parse) is a partial
    # answer: the empty periods stand as "no segment reported", the bad segments are the named gap.
    if rows and not out and not empty_payload:
        raise ConvexValuePayloadError(
            f"revenue-{kind}: {malformed} malformed period row(s), {dropped} malformed segment(s)"
        )
    if (malformed or dropped) and coverage is not None:
        coverage.gap(f"revenue-{kind}", ConvexValueMixedRows(f"revenue-{kind}", out, malformed + dropped))
        coverage.truncated = True
        from openbb_finance.models._coverage import record_coverage

        record_coverage(collector, coverage, out)  # the expansion's gap (the read's was recorded by the snapshot)
    return out


@command("equity.fundamental.revenue-geographic", "分地区营收（ConvexValue/FMP revenue-geographic-segmentation）")
class FinanceRevenueGeographicFetcher(Fetcher[FinanceRevenueGeographicQueryParams, list[FinanceRevenueGeographicData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceRevenueGeographicQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceRevenueGeographicQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceRevenueGeographicQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            "revenue-geographic-segmentation",
            kwargs.get("collector"),
            symbol=query.symbol,
            period=query.period,
            structure="flat",
            coverage=coverage,
        )
        out = flatten_segments(
            rows,
            kind="region",
            model=FinanceRevenueGeographicData,
            collector=kwargs.get("collector"),
            coverage=coverage,
        )
        meta: dict[str, Any] = {"filtered": len(out), "truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(out, meta)

    @staticmethod
    def transform_data(
        query: FinanceRevenueGeographicQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceRevenueGeographicData]]:
        del kwargs
        from openbb_finance.models._cv_list import finalize_list

        result = finalize_list(
            data, FinanceRevenueGeographicData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(
            data, into=result.metadata
        )  # merges; a local truncation is kept  # the expansion's named gaps travel with the rows
        return result


@command("equity.fundamental.revenue-segment", "分业务线营收（ConvexValue/FMP revenue-product-segmentation）")
class FinanceRevenueSegmentFetcher(Fetcher[FinanceRevenueSegmentQueryParams, list[FinanceRevenueSegmentData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceRevenueSegmentQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceRevenueSegmentQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceRevenueSegmentQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await cv_rows_snapshot(
            "revenue-product-segmentation",
            kwargs.get("collector"),
            symbol=query.symbol,
            period=query.period,
            structure="flat",
            coverage=coverage,
        )
        out = flatten_segments(
            rows,
            kind="business_line",
            model=FinanceRevenueSegmentData,
            collector=kwargs.get("collector"),
            coverage=coverage,
        )
        meta: dict[str, Any] = {"filtered": len(out), "truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(out, meta)

    @staticmethod
    def transform_data(
        query: FinanceRevenueSegmentQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceRevenueSegmentData]]:
        del kwargs
        from openbb_finance.models._cv_list import finalize_list

        result = finalize_list(
            data, FinanceRevenueSegmentData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(
            data, into=result.metadata
        )  # merges; a local truncation is kept  # the expansion's named gaps travel with the rows
        return result


__all__ = [
    "FinanceRevenueGeographicData",
    "FinanceRevenueGeographicFetcher",
    "FinanceRevenueGeographicQueryParams",
    "FinanceRevenueSegmentData",
    "FinanceRevenueSegmentFetcher",
    "FinanceRevenueSegmentQueryParams",
]
