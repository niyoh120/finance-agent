"""Index available with routed data sources (tickflow universe + static fallback)."""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.available_indices import (
    AvailableIndicesData,
    AvailableIndicesQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage
from openbb_finance.models._directory import slice_directory
from openbb_finance.models._fmp import SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION
from openbb_finance.models._fmp_paging import MAX_OFFSET, coverage_metadata
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import (
    SortDir,
    require_non_negative_int,
    require_positive_int_or_none,
    sort_rows_standard,
)
from openbb_finance.sources.tickflow import static_available_indices


class FinanceAvailableIndicesData(AvailableIndicesData):
    """Finance available indices data."""

    source: str | None = Field(default=None, description="Selected data source.")


class FinanceIndexAvailableQueryParams(AvailableIndicesQueryParams):
    """``index.available`` with stable local paging of the merged catalogue."""

    limit: int | None = Field(default=None, ge=1, description="Max records after sorting (None = the whole catalogue).")
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET, description="Rows to skip after sorting.")
    sort_by: Literal["symbol", "name"] = Field(default="symbol", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="asc", description=SORT_DIR_DESCRIPTION)


@command("index.available", "可用指数列表（tickflow 宇宙 → CV index-list 回退，静态目录按 symbol 合并兜底）")
class FinanceAvailableIndicesFetcher(Fetcher[FinanceIndexAvailableQueryParams, list[FinanceAvailableIndicesData]]):
    """Fetcher for available indices data.

    A failed tickflow request falls through to the ConvexValue ``index-list``;
    when both fail the static catalogue is returned and the failures land in
    ``metadata.source_errors``.
    """

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIndexAvailableQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        # A bool must be rejected on the raw value (pydantic would coerce True -> 1).
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceIndexAvailableQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: AvailableIndicesQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        fallback = static_available_indices()
        from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

        coverage = SourceCoverage("convexvalue")
        merged: list[dict[str, Any]] | None = None
        # Tickflow first, then the CV index-list (429 rows live); the static catalogue is merged by symbol.
        for source in registry.ordered_by_names(["tickflow", "convexvalue"]):
            method = "fetch_index_list" if hasattr(source, "fetch_index_list") else "fetch_available_indices"
            if not hasattr(source, method):
                continue
            try:
                results = await getattr(source, method)()
            except ConvexValueMixedRows as exc:
                # A mixed page keeps its valid indices; the malformed ones are a named gap and the
                # catalogue's total is unknown (the valid rows are never thrown away for the static list).
                results = exc.rows
                if getattr(source, "name", None) == "convexvalue":
                    coverage.ok(len(results))
                    coverage.gap("index-list", exc)
                    coverage.truncated = True
                if collector is not None:
                    collector.record_error(getattr(source, "name", "convexvalue"), exc)
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error(source.name, exc)
                continue
            else:
                if getattr(source, "name", None) == "convexvalue":
                    coverage.ok(len(results))
                if collector is not None:
                    (collector.record_empty if not results else collector.record_success)(source.name)
            if results:
                merged = _merge_available_indices(results, fallback)
                break
        if merged is None:
            merged = _merge_available_indices([], fallback)
        # Stable paging of the merged catalogue: sorted on the standard field names, then sliced.
        merged = sort_rows_standard(merged, FinanceAvailableIndicesData, query.sort_by, query.sort_dir)
        page_rows, meta = slice_directory(merged, offset=query.offset, limit=query.limit, complete=not coverage.gaps)
        meta["truncated"] = coverage.truncated
        meta.update(coverage_metadata(coverage))
        return ExtractedRows(page_rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceIndexAvailableQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceAvailableIndicesData]]:
        del query, kwargs
        records = [FinanceAvailableIndicesData.model_validate(item) for item in data]
        meta = dict(getattr(data, "metadata", {}) or {})
        meta["returned"] = len(records)
        return AnnotatedResult(result=records, metadata=meta)


def _merge_available_indices(
    primary: list[dict[str, Any]],
    fallback: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = list(primary)
    seen = {str(item.get("symbol", "")).upper() for item in primary}
    for item in fallback:
        symbol = str(item.get("symbol", "")).upper()
        if symbol and symbol not in seen:
            merged.append(item)
            seen.add(symbol)
    return merged
