"""CV directory snapshots (``stock-list``, ``etf-list``): filter, sort and page locally.

The directory endpoints ignore ``limit`` and answer the whole list (96k stocks / 17k ETFs live,
2026-11-30). The plan's ``mode=directory`` therefore fetches the snapshot **once**, filters it on the
keyword (case-insensitive substring on symbol or name; an empty keyword means the whole directory),
sorts by the standard symbol then name (stable), and slices ``[offset, offset + limit)``. Any
non-negative offset may traverse to the end: ``limit=None`` means "to the end".

The plain search mode uses the server-side ``search-symbol`` / ``search-name`` endpoints instead (one
page, capped at 500 rows upstream) and keeps the source's relevance order.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openbb_finance.models._transforms import page_window


def directory_keyword_matches(row: dict[str, Any], keyword: str, *, is_symbol: bool) -> bool:
    text = keyword.strip().casefold()
    if not text:
        return True
    if is_symbol:
        return (
            str(row.get("symbol") or "").casefold().startswith(text) or str(row.get("symbol") or "").casefold() == text
        )
    return text in str(row.get("symbol") or "").casefold() or text in str(row.get("name") or "").casefold()


def sort_directory(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Standard symbol, then name (both case-insensitive), stable."""
    return sorted(rows, key=lambda r: (str(r.get("symbol") or "").upper(), str(r.get("name") or "").casefold()))


def filter_directory(
    rows: list[dict[str, Any]],
    keyword: str,
    *,
    is_symbol: bool,
    keep: Callable[[dict[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    kept = [r for r in rows if directory_keyword_matches(r, keyword, is_symbol=is_symbol)]
    if keep is not None:
        kept = [r for r in kept if keep(r)]
    return sort_directory(kept)


def slice_directory(
    rows: list[dict[str, Any]], *, offset: int, limit: int | None, complete: bool = True
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Slice the snapshot: the total is exact only when the snapshot is *complete* (``complete=False``
    when malformed rows were dropped from it), and ``has_more`` is "more rows exist in this snapshot"."""
    start, end = page_window(len(rows), offset=offset, limit=limit)
    page = {
        "offset": offset,
        "limit": limit,
        "returned": end - start,
        "total": len(rows) if complete else None,
        "has_more": end < len(rows),
    }
    return rows[start:end], {"page": page, "filtered": len(rows)}


def search_page_metadata(
    rows: list[dict[str, Any]], *, offset: int, limit: int | None, upstream_cap: int
) -> dict[str, Any]:
    """``_meta.page`` of a plain CV search: the upstream page caps at *upstream_cap*, so a full page has
    an unknown total (``total=None``) and ``has_more`` only means "more rows can be read from this snapshot"."""
    capped = len(rows) >= upstream_cap
    start, end = page_window(len(rows), offset=offset, limit=limit)
    more = end < len(rows)
    return {
        "page": {
            "offset": offset,
            "limit": limit,
            "returned": end - start,
            "total": None if capped else len(rows),
            "has_more": more,
        },
        "filtered": len(rows),
        "upstream_cap": upstream_cap if capped else None,
    }


__all__ = ["filter_directory", "search_page_metadata", "slice_directory", "sort_directory"]


async def read_directory_snapshot(
    source: Any, kind: str, *, collector: Any
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One directory snapshot with the plan's mixed-page rule applied.

    A page mixing valid and malformed rows keeps its valid rows and the malformed ones are reported
    (on the collector and in the returned ``coverage`` metadata with ``truncated`` set: the snapshot
    has a hole); every other failure is recorded and re-raised for the caller to redact.
    """
    from openbb_finance.models._coverage import SourceCoverage
    from openbb_finance.models._fmp_paging import coverage_metadata
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    coverage = SourceCoverage("convexvalue")
    try:
        rows = await source.fetch_directory(kind)
    except ConvexValueMixedRows as exc:
        coverage.ok(len(exc.rows))
        coverage.gap(f"{kind}-list", exc)
        coverage.truncated = True  # the snapshot has a hole: its total is not the directory's
        rows = exc.rows
        if collector is not None:
            collector.record_success("convexvalue")
            collector.record_error("convexvalue", exc)
    except Exception as exc:  # noqa: BLE001
        if collector is not None:
            collector.record_error("convexvalue", exc)
        raise
    else:
        coverage.ok(len(rows))
        if collector is not None:
            (collector.record_empty if not rows else collector.record_success)("convexvalue")
    meta: dict[str, Any] = {"truncated": coverage.truncated}
    meta.update(coverage_metadata(coverage))
    return rows, meta
