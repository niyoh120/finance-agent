"""SEC filings from ConvexValue /fmp/stable/sec-filings-*.

Routing (the plan's table):

- ``symbol`` **or** ``cik`` given (mutually exclusive): ``sec-filings-search/symbol`` or
  ``/cik`` — every form type, filtered locally by ``form_type`` when given. Default
  window: the 365 UTC days ending on ``to_date`` (or UTC today).
- no security: by ``form_type`` -> ``sec-filings-search/form-type`` (default 90 days);
  ``has_financials=True`` -> ``sec-filings-financials``; neither -> ``sec-filings-8k`` (the
  historical default route). The financial-disclosures stream is mutually exclusive with the
  other selectors.

Dates are UTC **closed** intervals on the acceptance day (``acceptedDate``): a lone
``to_date=D`` looks back W days (W = 365 or 90) from ``D-(W-1)``, a lone ``from_date`` reads to
UTC today. ``filing_date`` is the filing calendar day and may sit outside the window.

Paging: the endpoints are server-paginated (``page``, ``limit`` up to 1000). Automatic
paging reads page 0 upward with a fixed request size, filters and de-duplicates locally, sorts
and cuts once at ``[offset, offset + limit)``; an explicit ``page`` is the raw upstream page
number (mutually exclusive with a non-zero ``offset``). Only a sort on ``accepted_date`` desc
(the endpoint's own order) can stop early; every other sort reads to the empty page.
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.company_filings import CompanyFilingsData
from pydantic import Field, model_validator

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, record_coverage
from openbb_finance.models._fmp import payload_rows
from openbb_finance.models._routed import collector_from
from openbb_finance.models._sec_time import normalize_sec_row
from openbb_finance.models._transforms import (
    SortDir,
    require_bounded_limit,
    require_non_negative_int,
    require_positive_int_or_none,
)
from openbb_finance.models._windows import utc_today
from openbb_finance.sources import convexvalue as cv

#: Row keys added for windowing/sorting that never reach the public record.
UTC = timezone.utc
_HELPER_KEYS = frozenset({"accepted_day", "filing_day"})
ENTITY_WINDOW_DAYS = 365
FORM_WINDOW_DAYS = 90
DEFAULT_LIMIT = paging.DEFAULT_CROSS_MARKET_LIMIT
MAX_LIMIT = paging.MAX_CROSS_MARKET_LIMIT
MAX_OFFSET = paging.MAX_OFFSET


class FinanceFilingsQueryParams(QueryParams):
    """SEC filings query."""

    symbol: str | None = Field(default=None, description="Ticker. Mutually exclusive with cik.")
    cik: str | None = Field(default=None, description="CIK (leading zeros kept). Mutually exclusive with symbol.")
    form_type: str | None = Field(
        default=None,
        description="SEC form type. With symbol/cik: a local filter over every form type. Without: selects "
        "sec-filings-search/form-type (default window 90 days).",
    )
    has_financials: bool | None = Field(
        default=None,
        description="Without symbol/cik: True selects the sec-filings-financials stream (10-K/10-Q/8-K with "
        "financial data). Mutually exclusive with form_type.",
    )
    from_date: dateType | None = Field(
        default=None,
        description="Start date (YYYY-MM-DD, inclusive) on the acceptance UTC day. Default: 365 days ending on "
        "to_date with a security, 90 days otherwise; a lone from_date reads to UTC today.",
    )
    to_date: dateType | None = Field(
        default=None, description="End date (YYYY-MM-DD, inclusive) on the acceptance UTC day."
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            "Max records after sorting. With symbol/cik: None (default) reads everything within the window and "
            "the request budget. Without a security the list is forced-paged: None means the default "
            f"{DEFAULT_LIMIT} and the cap is {MAX_LIMIT}."
        ),
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=MAX_OFFSET,
        description="Rows to skip in the merged, sorted result (0 when an explicit page is given).",
    )
    page: int | None = Field(
        default=None, ge=0, description="Raw upstream page number (0-based); mutually exclusive with offset > 0."
    )
    sort_by: Literal["filing_date", "accepted_date", "symbol"] = Field(
        default="filing_date", description="Sort field (local)."
    )
    sort_dir: SortDir = Field(default="desc", description="Sort direction (local).")

    @property
    def is_entity(self) -> bool:
        """A single security (symbol/cik) was selected: the single-entity list contract applies."""
        return bool(self.symbol or self.cik)

    @model_validator(mode="after")
    def _validate(self) -> FinanceFilingsQueryParams:
        if self.symbol and self.cik:
            raise ValueError("symbol and cik are mutually exclusive")
        if (self.symbol or self.cik) and self.has_financials is not None:
            raise ValueError("has_financials applies only without symbol/cik")
        if self.has_financials is not None and self.form_type:
            raise ValueError("has_financials and form_type are mutually exclusive")
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise ValueError("from_date is after to_date")
        if self.page is not None and self.offset:
            raise ValueError("page and offset are mutually exclusive")
        return self


class FinanceFilingsData(CompanyFilingsData):
    """SEC filing row."""

    __alias_dict__ = {
        "filing_date": "filingDate",
        "report_type": "formType",
        "report_url": "finalLink",
        "accepted_date": "acceptedDate",
    }

    accepted_date: dateType | None = Field(
        default=None,
        description="Acceptance day: the UTC day of the full instant when the upstream prints a time, else the "
        "printed date.",
    )
    accepted_at: datetime | None = Field(
        default=None,
        description="Full acceptance instant (UTC). Null when the upstream prints a date only. "
        "An offset-free upstream stamp is read as UTC.",
    )
    cik: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    has_financials: bool | None = Field(default=None)
    link: str | None = Field(default=None, description="Standard filing URL (the index page).")


@command("equity.filings", "SEC 文件（ConvexValue/FMP）：按 symbol/cik 查全类型，或按表格类型 / 财务披露流跨市场查询")
class FinanceFilingsFetcher(Fetcher[FinanceFilingsQueryParams, list[FinanceFilingsData]]):
    """Fetcher for ConvexValue/FMP SEC filings."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceFilingsQueryParams:
        params = dict(params)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        if params.get("page") is not None:
            page = params["page"]
            if isinstance(page, bool) or not isinstance(page, int) or page < 0:
                raise ValueError(f"page must be a non-negative integer, got {page!r}")
        entity = bool(params.get("symbol") or params.get("cik"))
        limit = params.get("limit")
        if entity:
            # Single-entity list: a positive integer, or None (default) = read everything within the budget.
            params["limit"] = require_positive_int_or_none(limit, name="limit")
            if params["limit"] is not None and params["limit"] > MAX_LIMIT:
                raise ValueError(f"limit must be <= {MAX_LIMIT}")
        else:
            # Cross-market list: forced paging, the cap cannot be lifted.
            params["limit"] = require_bounded_limit(limit, default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
        return FinanceFilingsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceFilingsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            rows, meta = await _read_filings(query, coverage)
        paging.require_complete_or_raise(coverage, source="convexvalue")  # single source: every main request failed
        record_coverage(collector, coverage, rows)
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceFilingsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceFilingsData]]:
        del kwargs
        records = [
            FinanceFilingsData.model_validate({k: v for k, v in row.items() if k not in _HELPER_KEYS}) for row in data
        ]
        meta = dict(getattr(data, "metadata", {}) or {})
        meta["returned"] = len(records)
        meta["sort_by"] = query.sort_by
        meta["sort_dir"] = query.sort_dir
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #


def _endpoint(query: FinanceFilingsQueryParams) -> tuple[str, dict[str, Any]]:
    """The CV path plus its fixed query params for the selected route."""
    if query.symbol:
        return "sec-filings-search/symbol", {"symbol": query.symbol}
    if query.cik:
        return "sec-filings-search/cik", {"cik": query.cik}
    if query.has_financials:
        return "sec-filings-financials", {}
    if query.form_type:
        return "sec-filings-search/form-type", {"formType": query.form_type}
    return "sec-filings-8k", {}


def _supports_one_sided_dates(endpoint: str) -> bool:
    """The 8-K and financial-disclosures streams accept a lone ``from`` or ``to`` natively."""
    return endpoint in ("sec-filings-8k", "sec-filings-financials")


async def _fetch_page(
    endpoint: str,
    fixed: dict[str, Any],
    start: dateType | None,
    end: dateType | None,
    page: int,
    size: int,
) -> list[dict[str, Any]]:
    dates: dict[str, Any] = {}
    if start is not None:
        dates["from"] = start.isoformat()
    if end is not None:
        dates["to"] = end.isoformat()
    payload = await cv.fetch_fmp(endpoint, **fixed, **dates, page=page, limit=size)
    return _rows(payload, endpoint)


def _window(query: FinanceFilingsQueryParams) -> tuple[dateType | None, dateType | None]:
    """The acceptance-day window (UTC closed interval) used for the local filter.

    Returns the resolved ``(start, end)``; a resolved side that the endpoint accepts natively is
    sent as is (see :func:`_wire_window`). The local filter always runs on the resolved bounds.
    """
    days = ENTITY_WINDOW_DAYS if query.is_entity else FORM_WINDOW_DAYS
    today = utc_today()
    start, end = query.from_date, query.to_date
    if end is not None and start is not None:
        return start, end
    if end is not None:
        return end - timedelta(days=days - 1), end
    if start is not None:
        return start, max(start, today)
    return today - timedelta(days=days - 1), today


def _wire_window(
    endpoint: str, query: FinanceFilingsQueryParams, start: dateType, end: dateType
) -> tuple[dateType | None, dateType | None]:
    """What goes on the wire: the resolved bounds, except that the 8-K / financials streams receive a
    lone caller date natively (an expanded interval could be capped by their own window rule)."""
    if _supports_one_sided_dates(endpoint):
        return query.from_date, query.to_date
    return start, end


def _rows(payload: Any, endpoint: str) -> list[dict[str, Any]]:
    """Validate the list shape before anything counts as success (the plan's CV list rule); a mixed
    page raises carrying its valid rows, already normalized so their fingerprints compare with a
    clean page's."""
    return payload_rows(payload, endpoint, strict=True, transform=normalize_sec_row)


def _in_window(row: dict[str, Any], start: dateType | None, end: dateType | None) -> bool:
    day = row.get("accepted_day")
    if not isinstance(day, dateType):
        return False
    if start is not None and day < start:
        return False
    return end is None or day <= end


def _match_form(row: dict[str, Any], form_type: str | None) -> bool:
    return form_type is None or str(row.get("formType") or "").upper() == form_type.upper()


def _identity(row: dict[str, Any]) -> tuple[Any, ...]:
    return (row.get("acceptedDate"), row.get("cik"), row.get("formType"), row.get("link") or row.get("finalLink"))


def _sort_value(row: dict[str, Any], sort_by: str) -> Any:
    """Comparable sort value; ``None`` (no accepted instant / filing day / symbol) sorts last."""
    if sort_by == "accepted_date":
        # One comparable type for every row: the aware instant, or midnight UTC of the printed day.
        moment: Any = row.get("accepted_at")
        if isinstance(moment, datetime):
            return moment
        day = row.get("accepted_day")
        return datetime(day.year, day.month, day.day, tzinfo=UTC) if isinstance(day, dateType) else None
    if sort_by == "filing_date":
        return row.get("filing_day")
    return row.get("symbol")


def _sorted(rows: list[dict[str, Any]], sort_by: str, sort_dir: str) -> list[dict[str, Any]]:
    """Stable sort with ``None`` last (same contract as ``_transforms.sort_records``)."""
    valued = [r for r in rows if _sort_value(r, sort_by) is not None]
    unvalued = [r for r in rows if _sort_value(r, sort_by) is None]
    valued.sort(key=lambda r: _sort_value(r, sort_by), reverse=(sort_dir == "desc"))
    return valued + unvalued


def _early_stop(sort_by: str, sort_dir: str) -> bool:
    """Only the endpoint's own order (acceptance desc) has a proven prefix — and only once the UTC day of
    the last row the caller's page needs has been read whole (see :func:`_prefix_proven`)."""
    return sort_by == "accepted_date" and sort_dir == "desc"


def _prefix_proven(rows: list[dict[str, Any]], need: int, batch: list[dict[str, Any]], size: int) -> bool:
    """True when the ``need`` newest kept rows are a proven final prefix of the acceptance-desc order.

    The endpoint orders by acceptance, so the prefix is final once the whole UTC day of the
    ``need``-th row has been read: the page that reaches it must contain a row from an earlier day.
    A page whose rows all share the boundary day proves nothing — rows of that day may continue on
    the next page — and a short page is no proof either (the endpoint may answer fewer rows than
    requested and still continue); only an empty page is the verified end.
    """
    del size
    if len(rows) < need:
        return False
    boundary = rows[need - 1].get("accepted_day")
    last = batch[-1].get("accepted_day")
    return isinstance(boundary, dateType) and isinstance(last, dateType) and last < boundary


async def _read_filings(
    query: FinanceFilingsQueryParams, coverage: SourceCoverage
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    endpoint, fixed = _endpoint(query)
    start, end = _window(query)
    assert start is not None and end is not None
    wire_start, wire_end = _wire_window(endpoint, query, start, end)
    size = paging.SEC_ENTITY_PAGE_SIZE if query.is_entity else paging.SEC_PAGE_SIZE

    async def fetch_page(page: int, request_size: int = size) -> list[dict[str, Any]]:
        return await _fetch_page(endpoint, fixed, wire_start, wire_end, page, request_size)

    if query.page is not None:
        return await _read_explicit_page(query, coverage, endpoint, fetch_page, size, start, end)

    def keep(row: dict[str, Any]) -> bool:
        return _in_window(row, start, end) and _match_form(row, query.form_type)

    limit = query.limit
    if _early_stop(query.sort_by, query.sort_dir) and limit is not None:
        rows, stopped_at_prefix = await _read_acceptance_prefix(
            fetch_page, coverage, endpoint, keep, query.offset + limit, size
        )
        if stopped_at_prefix:
            # The prefix stop fired before the chain's verified end: the rows after the boundary were
            # never read, so the total is unknown (the plan: an accurate total needs the full response).
            coverage.truncated = True
    else:
        rows = await paging.read_offset_window(
            fetch_page,
            coverage=coverage,
            scope=endpoint,
            keep=keep,
            key=_identity,
            locator=lambda r: r.get("link") or r.get("finalLink") or r.get("linkToHtml"),
        )
    rows = _sorted(rows, query.sort_by, query.sort_dir)
    page_rows, meta = paging.slice_metadata(rows, offset=query.offset, limit=limit, truncated=coverage.truncated)
    meta["filtered"] = len(rows)
    meta.update(_route_meta(endpoint, start, end))
    meta.update(paging.coverage_metadata(coverage))
    return page_rows, meta


async def _read_acceptance_prefix(
    fetch_page: Any,
    coverage: SourceCoverage,
    endpoint: str,
    keep: Any,
    need: int,
    size: int,
) -> tuple[list[dict[str, Any]], bool]:
    """Acceptance-desc early stop: read pages until the ``need`` newest rows are a proven prefix
    (their UTC day read whole), the chain ends, or the budget / a failure stops it.

    Returns the rows and whether the **prefix stop** (not the chain's end) fired: behind a proven
    prefix the rows were never read, so the caller leaves the total unknown.
    """
    rows: list[dict[str, Any]] = []
    seen: set[Any] = set()
    first = not coverage.answered and not coverage.gaps
    previous: str | None = None
    stopped_at_prefix = False
    for page in range(paging.MAX_AUTO_PAGES + 1):
        batch = await paging._fetch_checked(fetch_page, page, coverage=coverage, scope=endpoint, first=first)
        if batch is None:
            break
        if not batch:
            break
        fingerprint = paging._fingerprint(batch)
        if page and fingerprint == previous:
            paging._stalled(coverage, endpoint, page)
            break
        previous = fingerprint
        for row in batch:
            if not keep(row):
                continue
            k = _identity(row)
            if paging._no_identity(row.get("link") or row.get("finalLink") or row.get("linkToHtml")):
                k = ("row", id(row))  # no filing link names this record: never a repeat
            if k in seen:
                continue
            seen.add(k)
            rows.append(row)
        if _prefix_proven(rows, need, batch, size):
            stopped_at_prefix = True
            break
        if page == paging.MAX_AUTO_PAGES:
            coverage.gap(f"{endpoint}/page > {paging.MAX_AUTO_PAGES}", RuntimeError("page cap reached"))
            coverage.truncated = True
    return rows, stopped_at_prefix


async def _read_explicit_page(
    query: FinanceFilingsQueryParams,
    coverage: SourceCoverage,
    endpoint: str,
    fetch_page: Any,
    size: int,
    start: dateType,
    end: dateType,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One raw upstream page.

    With a security the page is read at its 100-row position and the caller's ``limit`` is applied
    after the local filter (the plan: the local ``form_type`` filter reads the page at its raw
    position); cross-market the caller's size is passed through as the request size.
    """
    limit = query.limit if query.limit is not None else DEFAULT_LIMIT
    # The local form filter reads its page at the fixed 100-row raw position (the plan: the page is
    # read at its raw position and filtered locally); every other explicit page passes the caller's
    # size through as the request size, bounded only by the endpoint's own cap (1000, live 2026-11-30).
    # The fixed 200 is the *automatic* cross-market paging size and never applies to an explicit page.
    if query.is_entity and query.form_type:
        request_size = size
    else:
        request_size = limit
    batch = await paging.read_snapshot(
        lambda: fetch_page(query.page or 0, request_size), coverage=coverage, scope=endpoint
    )
    raw_count = len(batch)
    rows = _sorted(
        [r for r in batch if _in_window(r, start, end) and _match_form(r, query.form_type)],
        query.sort_by,
        query.sort_dir,
    )
    returned = min(len(rows), limit)
    meta: dict[str, Any] = {
        "returned": returned,
        "filtered": len(rows),
        "upstream_page": query.page,
        "upstream_page_size": request_size,
        "omitted_on_page": max(0, len(rows) - limit),
        "page": {
            "offset": 0,
            "limit": limit,
            "returned": returned,
            # Only a legitimately empty RAW first page proves a total of 0; a non-empty page that the
            # local filter emptied has an unknown total like any other non-empty page.
            "total": 0 if (raw_count == 0 and query.page == 0) else None,
            "has_more": False,
        },
    }
    meta.update(_route_meta(endpoint, start, end))
    meta.update(paging.coverage_metadata(coverage))
    return rows[:limit], meta


def _route_meta(endpoint: str, start: dateType, end: dateType) -> dict[str, Any]:
    return {"endpoint": endpoint, "window": {"from": start.isoformat(), "to": end.isoformat()}}


__all__ = ["FinanceFilingsData", "FinanceFilingsFetcher", "FinanceFilingsQueryParams"]
