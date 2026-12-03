"""Offset paging for ConvexValue/FMP lists.

Three upstream shapes exist and the plan gives each its own contract:

- **server-paginated** (``sec-filings-search``, both ``*-trades``): the
  endpoint honours ``page`` and ``limit``. Automatic paging reads from page 0
  with a fixed request size, filters and de-duplicates locally, and cuts the
  merged result once at ``[offset, offset + limit)``. An explicit ``page`` is
  the raw upstream page number and is mutually exclusive with a non-zero
  ``offset``.
- **whole snapshot** (``stock-list`` 96k rows, ``etf-list`` 17k, ``*-constituent``):
  the endpoint ignores ``limit``; the snapshot is read once, sorted locally
  and sliced stably. The page count is independent of the caller's ``limit``.
- **paged snapshot** (``shares-float-all`` 1000 rows/page): read ``page=0..``
  to the empty page with :func:`read_pages_to_end`, then slice locally.

Every request is recorded on the command's
:class:`~openbb_finance.models._coverage.SourceCoverage`; the wire-level
budget is charged inside ``cv._post`` (``charge_active``), so a 5xx retry costs
a request too. A fatal answer (401/402/429) stops the source for the rest of
the command; a first-page outage (502/503/504 that survived the retries) too.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from openbb_finance.errors import QueryError
from openbb_finance.models._coverage import SourceCoverage, is_fatal
from openbb_finance.models._paging import RequestBudgetSpent, cv_request_scope
from openbb_finance.models._transforms import page_metadata, page_window

#: Fixed request sizes of the server-paginated endpoints (upstream hard caps, verified live 2026-11-30).
SEC_PAGE_SIZE = 200
SEC_ENTITY_PAGE_SIZE = 100
TRADES_PAGE_SIZE = 100
LATEST_TRADES_PAGE_SIZE = 250
EXTRACT_PAGE_SIZE = 30
SHARES_FLOAT_ALL_PAGE_SIZE = 1000
SEARCH_PAGE_SIZE = 500
#: Upper bound of ``offset`` for the forced-paging lists: the same as the hard ``limit`` cap,
#: so every offset the validator accepts can actually be served.
MAX_OFFSET = 1000
#: Default page of the cross-market lists (SEC, Congress, big holdings); the hard cap is 1000.
DEFAULT_CROSS_MARKET_LIMIT = 200
MAX_CROSS_MARKET_LIMIT = 1000
#: Page cap of the automatic pager (the wire-level request budget is the real bound).
MAX_AUTO_PAGES = 400

FetchPage = Callable[[int], Awaitable[list[dict[str, Any]]]]


def _fingerprint(batch: list[dict[str, Any]]) -> str:
    """Ordered content identity of a page; two consecutive identical non-empty pages are a stall."""
    import hashlib
    import json

    digest = hashlib.sha1()
    for row in batch:
        digest.update(json.dumps(row, sort_keys=True, default=str).encode())
    return digest.hexdigest()


async def _fetch_checked(
    fetch_page: FetchPage, page: int, *, coverage: SourceCoverage, scope: str, first: bool
) -> list[dict[str, Any]] | None:
    """One page with the shared failure classification; ``None`` means the chain must stop.

    ``ConvexValueMixedRows`` keeps the page's valid rows (the malformed ones become a gap);
    ``RequestBudgetSpent`` and every other failure are recorded on *coverage* and re-raised
    as ``None`` through the return value.
    """
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    try:
        batch = await fetch_page(page)
    except ConvexValueMixedRows as exc:
        coverage.ok(len(exc.rows))
        coverage.gap(f"{scope}/page {page}", exc)
        coverage.truncated = True
        return exc.rows
    except RequestBudgetSpent as exc:
        coverage.gap(f"{scope}/page {page}", exc)
        coverage.truncated = True
        return None
    except Exception as exc:  # noqa: BLE001
        _classify(coverage, exc, f"{scope}/page {page}", first_page=(first and page == 0))
        coverage.truncated = True
        return None
    coverage.ok(len(batch))
    return batch


def _no_identity(k: Any) -> bool:
    """True when a de-duplication key carries no identifying value at all (every component empty)."""
    if isinstance(k, dict):
        k = tuple(k.values())
    if not isinstance(k, (tuple, list)):
        return k is None or k == ""
    return all(component is None or component == "" for component in k)


def _stalled(coverage: SourceCoverage, scope: str, page: int) -> None:
    coverage.gap(
        f"{scope}/page {page}", RuntimeError(f"page {page} repeats page {page - 1}: stopped, later rows not fetched")
    )
    coverage.truncated = True


def _is_outage(exc: BaseException) -> bool:
    from openbb_finance.sources.base import SourceHttpError

    return isinstance(exc, SourceHttpError) and exc.status_code in (502, 503, 504)


def _classify(coverage: SourceCoverage, exc: BaseException, scope: str, *, first_page: bool) -> None:
    if is_fatal(exc) or (first_page and _is_outage(exc)):
        coverage.stop(exc, scope)
    else:
        coverage.gap(scope, exc)


async def read_offset_window(
    fetch_page: FetchPage,
    *,
    coverage: SourceCoverage,
    scope: str,
    keep: Callable[[dict[str, Any]], bool] | None = None,
    key: Callable[[dict[str, Any]], Any] | None = None,
    locator: Callable[[dict[str, Any]], Any] | None = None,
    enough: Callable[[int], bool] | None = None,
    on_batch: dict[str, Any] | None = None,
    max_pages: int = MAX_AUTO_PAGES,
) -> list[dict[str, Any]]:
    """Read ``page=0..`` of one server-paginated endpoint and return the **filtered, de-duplicated rows**.

    ``keep`` filters a row before it counts (a filter that drops rows must run
    before the early stop is decided), ``key`` collapses duplicates across
    pages (a row whose ``locator`` — the field that names one record, a filing
    URL or an accession — is empty is never treated as a repeat), and
    ``enough(kept_rows)`` may return ``True`` to stop the chain
    once the caller's page can no longer change — the caller passes it only
    when the endpoint guarantees the final sort prefix and all same-key rows
    have been read (see the plan's early-stop rule). The chain ends at the
    first empty page (the verified end).

    A failure keeps the rows read before it and records the gap; the caller
    marks ``truncated`` through :func:`mark_truncated`.
    """
    rows: list[dict[str, Any]] = []
    seen: dict[Any, dict[str, Any]] = {}
    first = not coverage.answered and not coverage.gaps
    previous: str | None = None
    for page in range(max_pages + 1):
        batch = await _fetch_checked(fetch_page, page, coverage=coverage, scope=scope, first=first)
        if batch is None:
            break
        if not batch:
            break
        if page and previous is not None:
            fingerprint = _fingerprint(batch)
            if fingerprint == previous:
                _stalled(coverage, scope, page)
                break
            previous = fingerprint
        else:
            previous = _fingerprint(batch)
        for row in batch:
            if keep is not None and not keep(row):
                continue
            if key is not None:
                k = key(row)
                if (locator is not None and _no_identity(locator(row))) or _no_identity(k):
                    k = ("row", id(row))  # nothing names this record: it cannot be a repeat of another
                if k in seen:
                    continue  # a byte-identical repeat of a record already read
                seen[k] = row
            rows.append(row)
        if on_batch is not None:
            # The caller's early stop inspects the boundary between the kept rows and the raw page.
            on_batch["rows"], on_batch["batch"] = rows, batch
        if enough is not None and enough(len(rows)):
            # A caller-side prefix stop: the rows behind the boundary were never read, so the total
            # stays unknown (the plan's early-stop rule — the prefix is proven, the total is not).
            coverage.truncated = True
            break
        if page == max_pages:
            coverage.gap(f"{scope}/page > {max_pages}", RuntimeError("page cap reached before the last page"))
            coverage.truncated = True
    return rows


def mark_truncated(coverage: SourceCoverage) -> None:
    """A chain that was cut (cap, budget, failure after rows) leaves an unknown total."""
    coverage.truncated = True


def slice_metadata(
    rows: list[dict[str, Any]], *, offset: int, limit: int | None, truncated: bool, max_offset: int | None = MAX_OFFSET
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Cut ``[offset, offset + limit)`` of the merged rows and build ``_meta.page``.

    ``truncated`` means rows exist upstream that were never read: ``total`` is
    ``None`` and ``has_more`` follows the plan's rule (only when the next page's
    offset is still inside the validator's bound).
    """
    start, end = page_window(len(rows), offset=offset, limit=limit)
    meta = page_metadata(len(rows), start, end, offset=offset, limit=limit, max_offset=max_offset, truncated=truncated)
    return rows[start:end], {"page": meta}


async def read_snapshot(
    fetch: Callable[[], Awaitable[list[dict[str, Any]]]],
    *,
    coverage: SourceCoverage,
    scope: str,
) -> list[dict[str, Any]]:
    """One request; the outcome is recorded on *coverage* and the exception is re-raised.

    A mixed page (valid rows + malformed ones) is a valid answer: its normalized valid rows are
    returned and the malformed ones are a reported gap (the plan: mixed pages keep the valid
    records and report the hole in every paging shape).
    """
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    try:
        rows = await fetch()
    except ConvexValueMixedRows as exc:
        coverage.ok(len(exc.rows))
        coverage.gap(scope, exc)
        coverage.truncated = True  # rows were lost from the snapshot: its total is unknown
        return exc.rows
    except RequestBudgetSpent as exc:
        coverage.gap(scope, exc)
        raise
    except Exception as exc:  # noqa: BLE001
        first = not coverage.answered and not coverage.gaps
        _classify(coverage, exc, scope, first_page=first)
        raise
    coverage.ok(len(rows))
    return rows


async def read_pages_to_end(
    fetch_page: FetchPage,
    *,
    coverage: SourceCoverage,
    scope: str,
    max_pages: int = MAX_AUTO_PAGES,
) -> list[dict[str, Any]]:
    """Read ``page=0..`` to the first empty page and concatenate (fixed page size endpoints).

    A failure keeps the rows read before it and records the gap (the total is
    then unknown: ``truncated``); a fatal answer stops the source. A page that
    repeats the previous one is a stall (gap + truncated). ``RequestBudgetSpent``
    or a fatal answer on the first dispatch propagates as a ``QueryError``
    (nothing was read).
    """
    rows: list[dict[str, Any]] = []
    first = not coverage.answered and not coverage.gaps
    previous: str | None = None
    for page in range(max_pages + 1):
        batch = await _fetch_checked(fetch_page, page, coverage=coverage, scope=scope, first=first)
        if batch is None:
            if not rows and coverage.answered == 0:
                raise QueryError.from_exception(  # nothing was read: the caller decides what a redacted error is
                    RuntimeError(coverage.gaps[-1].message if coverage.gaps else "source stopped"), source="convexvalue"
                )
            break
        if not batch:
            break
        if page and previous is not None:
            fingerprint = _fingerprint(batch)
            if fingerprint == previous:
                _stalled(coverage, scope, page)
                break
            previous = fingerprint
        else:
            previous = _fingerprint(batch)
        rows.extend(batch)
        if page == max_pages:
            coverage.gap(f"{scope}/page > {max_pages}", RuntimeError("page cap reached before the last page"))
            coverage.truncated = True
    return rows


def require_complete_or_raise(coverage: SourceCoverage, *, source: str) -> None:
    """A single-source command: zero answered requests is a redacted ``QueryError``."""
    if coverage.answered == 0 and coverage.gaps:
        from openbb_finance.errors import QueryError

        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source=source)


def coverage_metadata(coverage: SourceCoverage | None) -> dict[str, Any]:
    """``coverage`` metadata entry when the source recorded gaps or notes."""
    if coverage is None or not (coverage.gaps or coverage.notes):
        return {}
    return {"coverage": [coverage.as_dict()]}


__all__ = [
    "DEFAULT_CROSS_MARKET_LIMIT",
    "EXTRACT_PAGE_SIZE",
    "LATEST_TRADES_PAGE_SIZE",
    "MAX_CROSS_MARKET_LIMIT",
    "MAX_OFFSET",
    "SEARCH_PAGE_SIZE",
    "SEC_ENTITY_PAGE_SIZE",
    "SEC_PAGE_SIZE",
    "SHARES_FLOAT_ALL_PAGE_SIZE",
    "TRADES_PAGE_SIZE",
    "coverage_metadata",
    "cv_request_scope",
    "mark_truncated",
    "read_offset_window",
    "read_pages_to_end",
    "read_snapshot",
    "require_complete_or_raise",
    "slice_metadata",
]
