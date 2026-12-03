"""Insider trading from ConvexValue /fmp/stable/insider-trading/{search,latest,reporting-name,statistics}.

Selectors (the plan's table):

- ``symbol`` and/or ``reporting_cik``: ``search`` (server-paginated, fixed request size 100), paged to the
  empty page, filtered locally on the inclusive ``after`` (transaction day, falling back to the filing
  day) and the transaction type, then counted.
- ``reporting_name`` (mutually exclusive with ``reporting_cik``): the ``reporting-name`` directory is read
  **once** (the endpoint ignores ``page`` and answers the whole substring match list — live 2026-11-30),
  exact (case-insensitive) matches come first, then the remaining candidates in a stable order; at most 10
  distinct CIKs are queried through ``search`` and the rest are reported as a gap. ``symbol`` narrows the
  trades of each CIK.
- nothing given: ``latest`` (fixed page, cross-market, forced paging).
- ``statistics=True`` requires ``symbol`` and refuses the trade filters; the rows come from
  ``statistics`` sorted by year then quarter.

``url`` is exposed as ``filing_url`` (the plan's mapping) and ``companyCik`` as ``company_cik``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.insider_trading import InsiderTradingData
from pydantic import Field, model_validator

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, record_coverage
from openbb_finance.models._fmp import payload_rows
from openbb_finance.models._routed import collector_from
from openbb_finance.models._transforms import SortDir, blank_to_none, require_bounded_limit, require_non_negative_int
from openbb_finance.models._windows import parse_naive_datetime
from openbb_finance.sources import convexvalue as cv
from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

#: Distinct reporting CIKs a name lookup may query (the plan's cap).
MAX_NAME_CIKS = 10
SEARCH_PAGE_SIZE = 100
DEFAULT_LIMIT = paging.DEFAULT_CROSS_MARKET_LIMIT
MAX_LIMIT = paging.MAX_CROSS_MARKET_LIMIT
MAX_OFFSET = paging.MAX_OFFSET


class FinanceInsiderTradingQueryParams(QueryParams):
    """Insider trading query."""

    symbol: str | None = Field(
        default=None, description="Ticker; narrows the trades of a name/CIK lookup, or selects search alone."
    )
    reporting_name: str | None = Field(
        default=None, description="Insider name (exact match first). Mutually exclusive with reporting_cik."
    )
    reporting_cik: str | None = Field(
        default=None, description="Reporting CIK (leading zeros kept). Mutually exclusive with reporting_name."
    )
    transaction_type: str | None = Field(
        default=None,
        description="FMP transaction code filter, e.g. P-Purchase, S-Sale, G-Gift (applied locally on the trades).",
    )
    after: dateType | None = Field(
        default=None,
        description="Only trades on or after this date (inclusive; transaction day, filing day as the fallback).",
    )
    statistics: bool = Field(
        default=False, description="Summary statistics per year/quarter; requires symbol and refuses the trade filters."
    )
    page: int | None = Field(
        default=None,
        ge=0,
        description="Raw upstream page (single-stream routes only); mutually exclusive with offset > 0.",
    )
    limit: int | None = Field(
        default=None,
        description=f"Max records after sorting. None (default) reads everything for a single-entity search; "
        f"the cross-market latest feed and statistics force paging (default {DEFAULT_LIMIT}, cap {MAX_LIMIT}).",
    )
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET, description="Rows to skip in the merged, sorted result.")
    sort_by: Literal["filing_date", "transaction_date", "symbol"] = Field(
        default="filing_date", description="Sort field (local)."
    )
    sort_dir: SortDir = Field(default="desc", description="Sort direction (local).")

    @model_validator(mode="after")
    def _validate(self) -> FinanceInsiderTradingQueryParams:
        if self.reporting_name and self.reporting_cik:
            raise ValueError("reporting_name and reporting_cik are mutually exclusive")
        if self.page is not None and self.offset:
            raise ValueError("page and offset are mutually exclusive")
        if self.page is not None and (self.reporting_name or self.statistics):
            raise ValueError("page is only valid for a single-stream route (symbol or reporting_cik alone)")
        if self.statistics:
            if not self.symbol:
                raise ValueError("statistics=True requires symbol")
            if self.transaction_type or self.after or self.reporting_name or self.reporting_cik:
                raise ValueError("statistics=True cannot be combined with trade filters")
        return self


class FinanceInsiderTradingData(InsiderTradingData):
    """Insider trade row (upstream fields retained via alias)."""

    __alias_dict__ = {
        "owner_cik": "reportingCik",
        "owner_name": "reportingName",
        "owner_title": "typeOfOwner",
        "ownership_type": "directOrIndirect",
        "security_type": "securityName",
        "transaction_price": "price",
        "acquisition_or_disposition": "acquisitionOrDisposition",
        "filing_url": "url",  # alternates: ``link`` and ``cik`` are mapped in _normalize_insider_row
        "company_cik": "companyCik",
        "transactions_ratio": "acquiredDisposedRatio",
    }

    form_type: str | None = Field(default=None)
    securities_owned: int | float | None = Field(default=None)
    securities_transacted: int | float | None = Field(default=None)
    year: int | None = Field(default=None, description="Calendar year (statistics rows).")
    quarter: int | None = Field(default=None, description="Calendar quarter (statistics rows).")
    acquired_transactions: int | None = Field(default=None)
    disposed_transactions: int | None = Field(default=None)
    transactions_ratio: float | None = Field(default=None, description="Acquired/disposed ratio (statistics rows).")
    total_acquired: int | float | None = Field(default=None)
    total_disposed: int | float | None = Field(default=None)
    average_acquired: float | None = Field(default=None)
    average_disposed: float | None = Field(default=None)
    total_purchases: int | None = Field(default=None)
    total_sales: int | None = Field(default=None)


def _rows(payload: Any, endpoint: str) -> list[dict[str, Any]]:
    """Validated rows, already normalized: a mixed page's kept rows go through the same transform as a
    clean page's (``read_offset_window`` hands the driver ``exc.rows``), so ``filing_url`` / ``url`` are
    mapped on every path. Statistics rows are not trades and are returned as they are."""
    if endpoint == "insider-trading/statistics":
        return payload_rows(payload, endpoint, strict=True)
    return payload_rows(payload, endpoint, strict=True, transform=_normalize_insider_row)


def _tx_day(row: dict[str, Any]) -> dateType | None:
    parsed = parse_naive_datetime(str(row.get("transactionDate") or "")) or parse_naive_datetime(
        str(row.get("filingDate") or "")
    )
    return parsed.date() if parsed else None


def _filing_day(row: dict[str, Any]) -> dateType | None:
    parsed = parse_naive_datetime(str(row.get("filingDate") or ""))
    return parsed.date() if parsed else None


def _sort_value(row: dict[str, Any], sort_by: str) -> Any:
    if sort_by == "filing_date":
        return row.get("filingDate")
    if sort_by == "transaction_date":
        return row.get("transactionDate")
    return row.get("symbol")


def _sorted(rows: list[dict[str, Any]], sort_by: str, sort_dir: str) -> list[dict[str, Any]]:
    valued = [r for r in rows if _sort_value(r, sort_by) is not None]
    unvalued = [r for r in rows if _sort_value(r, sort_by) is None]
    valued.sort(key=lambda r: _sort_value(r, sort_by), reverse=(sort_dir == "desc"))
    return valued + unvalued


def _no_record_identity(row: dict[str, Any]) -> bool:
    """True when *nothing* identifies the record: no upstream id and no filing link."""
    return paging._no_identity(
        row.get("id") or row.get("transactionId") or row.get("filingId")
    ) and paging._no_identity(row.get("url") or row.get("link"))


def _identity(row: dict[str, Any]) -> tuple[Any, ...]:
    """Two rows are the same trade only when every identifying field agrees.

    An upstream id is one component of the key (it may name the filing, which carries several
    trades). The rest keeps every distinguishing field the disclosure carries: two same-day trades
    of one filing differ by their execution price, their A/D flag, their transaction type, or the
    security they concern (common stock vs. option of the same symbol at the same price and size
    are different trades); a page-boundary repeat has every field equal and collapses.
    """
    return (
        row.get("id") or row.get("transactionId") or row.get("filingId"),
        row.get("reportingCik"),
        row.get("symbol"),
        row.get("transactionDate"),
        row.get("filingDate"),
        row.get("url") or row.get("link"),
        row.get("securitiesTransacted"),
        row.get("price"),
        row.get("acquisitionOrDisposition"),
        row.get("transactionType"),
        row.get("securityName") or row.get("security_type"),  # common stock vs. option: distinct trades
    )


def _passes(row: dict[str, Any], after: dateType | None, transaction_type: str | None) -> bool:
    if transaction_type and str(row.get("transactionType") or "") != transaction_type:
        return False
    if after is not None:
        day = _tx_day(row)
        if day is None or day < after:
            return False
    return True


@command(
    "equity.insider-trading", "内部人交易（ConvexValue/FMP）：按 symbol / reporting_cik / reporting_name 查询，或统计"
)
class FinanceInsiderTradingFetcher(Fetcher[FinanceInsiderTradingQueryParams, list[FinanceInsiderTradingData]]):
    """Fetcher for ConvexValue/FMP insider trades."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceInsiderTradingQueryParams:
        params = dict(params)
        # Blank selectors are the selectors not being given (one truth for routing and validation).
        for key in ("symbol", "reporting_cik", "reporting_name"):
            params[key] = blank_to_none(params.get(key))
        cross_market = (
            params.get("symbol") is None and not params.get("reporting_cik") and not params.get("reporting_name")
        )
        forced = cross_market or params.get("statistics") or params.get("reporting_name")
        params["limit"] = (
            require_bounded_limit(params.get("limit"), default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
            if forced
            else _positive_or_none(params.get("limit"))
        )
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        if params.get("page") is not None:
            page = params["page"]
            if isinstance(page, bool) or not isinstance(page, int) or page < 0:
                raise ValueError(f"page must be a non-negative integer, got {page!r}")
            if params.get("limit") is None:
                params["limit"] = DEFAULT_LIMIT
        return FinanceInsiderTradingQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceInsiderTradingQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            rows, meta = await _read_insider(query, coverage)
        paging.require_complete_or_raise(coverage, source="convexvalue")  # single source: every main request failed
        record_coverage(collector, coverage, rows)
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceInsiderTradingQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceInsiderTradingData]]:
        del kwargs
        records = [FinanceInsiderTradingData.model_validate(row) for row in data]
        meta = dict(getattr(data, "metadata", {}) or {})
        meta["returned"] = len(records)
        meta["sort_by"] = query.sort_by
        meta["sort_dir"] = query.sort_dir
        return AnnotatedResult(result=records, metadata=meta)


def _positive_or_none(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"limit must be a positive integer or None, got {value!r}")
    return value


async def _search_pages(
    coverage: SourceCoverage,
    *,
    after: dateType | None = None,
    transaction_type: str | None = None,
    enough: Callable[[int], bool] | None = None,
    day_state: dict[str, Any] | None = None,
    **fixed: Any,
) -> list[dict[str, Any]]:
    """``insider-trading/search`` from page 0 to the empty page (fixed request size 100): every page is
    normalized, filtered locally (``after`` inclusive, transaction type) and de-duplicated before it counts.

    ``day_state`` receives the kept rows and the last raw batch so the caller's early stop can check
    the whole filing-day boundary.
    """

    async def fetch_page(page: int) -> list[dict[str, Any]]:
        payload = await cv.fetch_fmp("insider-trading/search", **fixed, page=page, limit=SEARCH_PAGE_SIZE)
        return _rows(payload, "insider-trading/search")

    # ``on_batch`` (when given) is written before ``enough`` is consulted on every page, so the
    # caller's filing-day boundary check sees the kept rows and the raw batch it needs; ``enough``
    # itself is always passed through (it is None when no prefix stop is allowed).
    return await paging.read_offset_window(
        fetch_page,
        coverage=coverage,
        scope="insider-trading/search",
        keep=lambda r: _passes(r, after, transaction_type),
        key=_identity,
        locator=lambda r: None if _no_record_identity(r) else (r.get("url") or r.get("link") or r.get("id")),
        enough=enough,
        on_batch=day_state,
    )


def _filing_day_prefix_stop(need: int) -> tuple[Callable[[int], bool], dict[str, Any]]:
    """The filing-date-desc prefix stop shared by the search and latest feeds.

    The endpoint's own order is filing-date desc, so the caller's page is a proven prefix only once
    the UTC filing day of the need-th kept record has been read whole: the last raw row of the batch
    must sit on an earlier day. A page whose rows all share the boundary day proves nothing (rows of
    that day may continue on the next page), and neither does a short page (the endpoint may answer
    fewer rows than requested and still continue); only the day boundary ends the chain.
    """
    state: dict[str, Any] = {}

    def enough(kept: int) -> bool:
        rows_so_far = state.get("rows") or []
        batch = state.get("batch") or []
        if len(rows_so_far) < need or not batch:
            return False
        boundary = _filing_day(rows_so_far[need - 1])
        last = _filing_day(batch[-1])
        return boundary is not None and last is not None and last < boundary

    return enough, state


async def _read_insider(
    query: FinanceInsiderTradingQueryParams, coverage: SourceCoverage
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    sort = (query.sort_by, query.sort_dir)

    if query.statistics:
        payload = await cv.fetch_fmp("insider-trading/statistics", symbol=query.symbol)
        try:
            rows = _rows(payload, "insider-trading/statistics")
        except ConvexValueMixedRows as exc:
            rows = exc.rows  # the valid statistics stay, the malformed ones are a reported gap
            coverage.gap("insider-trading/statistics", exc)
        coverage.ok(len(rows))
        rows = sorted(rows, key=lambda r: (r.get("year") or 0, r.get("quarter") or 0), reverse=True)
        # One snapshot: no further page is readable upstream, so ``has_more`` follows the rows in
        # hand; malformed rows dropped from the page make the institution's total unknown, not
        # "more rows exist" (that is what ``truncated`` means elsewhere).
        page_rows, meta = paging.slice_metadata(
            rows, offset=query.offset, limit=query.limit, truncated=False, max_offset=MAX_OFFSET
        )
        if coverage.gaps:
            meta["page"]["total"] = None
        meta["filtered"] = len(rows)
        meta["endpoint"] = "insider-trading/statistics"
        meta.update(paging.coverage_metadata(coverage))
        return page_rows, meta

    if query.reporting_name:
        # The directory is a lookup, not main data: its success never stands in for the trades
        # (the plan: a successful auxiliary query does not replace main data success).
        directory_coverage = SourceCoverage("convexvalue")
        directory = await paging.read_snapshot(
            lambda: cv.fetch_fmp("insider-trading/reporting-name", name=query.reporting_name),
            coverage=directory_coverage,
            scope="insider-trading/reporting-name",
        )
        try:
            candidates = _name_candidates(_rows(directory, "insider-trading/reporting-name"), query.reporting_name)
        except ConvexValueMixedRows as exc:
            # A mixed directory page keeps its valid candidates; the malformed ones are a gap on the
            # *main* coverage (and so on the collector), so the result reports the incomplete lookup.
            candidates = _name_candidates(exc.rows, query.reporting_name)
            directory_coverage.gap("insider-trading/reporting-name", exc)  # -> main coverage + truncated
        chosen = candidates[:MAX_NAME_CIKS]
        if len(candidates) > MAX_NAME_CIKS:
            coverage.gap(
                "insider-trading/reporting-name",
                RuntimeError(
                    f"{len(candidates) - MAX_NAME_CIKS} further reporting CIK(s) were not queried (cap {MAX_NAME_CIKS})"
                ),
            )
        rows: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for cik in chosen:
            fixed: dict[str, Any] = {"cik": cik}
            if query.symbol:
                fixed["symbol"] = query.symbol
            for row in await _search_pages(
                coverage, after=query.after, transaction_type=query.transaction_type, **fixed
            ):
                k = _identity(row)
                if k in seen:
                    continue
                seen.add(k)
                rows.append(row)
        for gap in directory_coverage.gaps:
            coverage.gaps.append(gap)
        if len(candidates) > MAX_NAME_CIKS or directory_coverage.gaps:
            # The directory was capped (or failed): positions behind the queried CIKs are unread.
            coverage.truncated = True
        rows = _sorted(rows, *sort)
        page_rows, meta = paging.slice_metadata(
            rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated
        )
        meta["filtered"] = len(rows)
        meta["reporting_ciks"] = chosen
        meta["endpoint"] = "insider-trading/search"
        return page_rows, meta

    if query.symbol or query.reporting_cik:
        fixed = {k: v for k, v in {"symbol": query.symbol, "cik": query.reporting_cik}.items() if v}
        if query.page is not None:
            payload = await cv.fetch_fmp("insider-trading/search", **fixed, page=query.page, limit=SEARCH_PAGE_SIZE)
            try:
                batch = _rows(payload, "insider-trading/search")
            except ConvexValueMixedRows as exc:
                batch = exc.rows  # the valid rows stay, the malformed ones are a reported gap
                coverage.gap("insider-trading/search", exc)
            coverage.ok(len(batch))
            rows = _sorted([r for r in batch if _passes(r, query.after, query.transaction_type)], *sort)
            raw_count = len(batch)
            default_limit = query.limit or DEFAULT_LIMIT
            returned = min(len(rows), default_limit)
            meta = {
                "returned": returned,
                "filtered": len(rows),
                "upstream_page": query.page,
                "upstream_page_size": SEARCH_PAGE_SIZE,
                "omitted_on_page": max(0, len(rows) - default_limit),
                "page": {
                    "offset": 0,
                    "limit": query.limit,
                    "returned": returned,
                    # Only a legitimately empty RAW page 0 proves a total of 0; a page the local
                    # filter emptied has an unknown total like any other non-empty page.
                    "total": 0 if (raw_count == 0 and query.page == 0) else None,
                    "has_more": False,
                },
                "endpoint": "insider-trading/search",
            }
            return rows[:default_limit], meta
        need = query.offset + query.limit if query.limit is not None else None
        enough, day_state = None, None
        if query.sort_by == "filing_date" and query.sort_dir == "desc" and need is not None and query.page is None:
            enough, day_state = _filing_day_prefix_stop(need)

        rows = await _search_pages(
            coverage,
            after=query.after,
            transaction_type=query.transaction_type,
            enough=enough,
            day_state=day_state,
            **fixed,
        )
        rows = _sorted(rows, *sort)
        page_rows, meta = paging.slice_metadata(
            rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated
        )
        meta["filtered"] = len(rows)
        meta["endpoint"] = "insider-trading/search"
        return page_rows, meta

    # No selector: the cross-market latest feed (forced paging, request size 100).
    async def fetch_latest(page: int) -> list[dict[str, Any]]:
        payload = await cv.fetch_fmp("insider-trading/latest", page=page, limit=SEARCH_PAGE_SIZE)
        return _rows(payload, "insider-trading/latest")

    if query.page is not None:
        batch = await paging.read_snapshot(
            lambda: fetch_latest(query.page or 0), coverage=coverage, scope="insider-trading/latest"
        )
        rows = _sorted([r for r in batch if _passes(r, query.after, query.transaction_type)], *sort)
        return _explicit_page(rows, query, endpoint="insider-trading/latest", raw_count=len(batch))

    need = query.offset + query.limit
    # Same prefix rule as the search feed (a lone end_date / limit=1 reads the boundary day whole).
    enough, day_state = (
        _filing_day_prefix_stop(need) if query.sort_by == "filing_date" and query.sort_dir == "desc" else (None, None)
    )
    rows = await paging.read_offset_window(
        fetch_latest,
        coverage=coverage,
        scope="insider-trading/latest",
        keep=lambda r: _passes(r, query.after, query.transaction_type),  # filter BEFORE the early-stop count
        key=_identity,
        locator=lambda r: None if _no_record_identity(r) else (r.get("url") or r.get("link") or r.get("id")),
        enough=enough,
        on_batch=day_state,
    )
    rows = _sorted(rows, *sort)
    page_rows, meta = paging.slice_metadata(rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated)
    meta["filtered"] = len(rows)
    meta["endpoint"] = "insider-trading/latest"
    return page_rows, meta


def _explicit_page(
    rows: list[dict[str, Any]],
    query: FinanceInsiderTradingQueryParams,
    *,
    endpoint: str,
    raw_count: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Cut one explicit upstream page with the global limit; ``total`` is 0 only for a legitimately empty raw page 0."""
    limit = query.limit or DEFAULT_LIMIT
    returned = min(len(rows), limit)
    meta: dict[str, Any] = {
        "returned": returned,
        "filtered": len(rows),
        "upstream_page": query.page,
        "upstream_page_size": SEARCH_PAGE_SIZE,
        "omitted_on_page": max(0, len(rows) - limit),
        "page": {
            "offset": 0,
            "limit": limit,
            "returned": returned,
            "total": 0 if (raw_count == 0 and query.page == 0) else None,
            "has_more": False,
        },
        "endpoint": endpoint,
    }
    return rows[:limit], meta


def _normalize_insider_row(row: dict[str, Any]) -> dict[str, Any]:
    """Map the ``link`` / ``cik`` alternates onto the standard names (the alias dictionary binds one key each)."""
    out = dict(row)
    if out.get("url") is None and out.get("link") is not None:
        out["url"] = out["link"]
    if out.get("filing_url") is None and out.get("link") is not None:
        out["filing_url"] = out["link"]  # the model's public name (the earlier branch only set ``url``)
    if out.get("companyCik") is None and out.get("cik") is not None:
        out["companyCik"] = str(out["cik"]).zfill(10) if str(out["cik"]).isdigit() else out["cik"]
    return out


def _name_candidates(rows: list[dict[str, Any]], name: str) -> list[str]:
    """Exact (case-folded) matches first, then the remaining substring matches in upstream order.

    A CIK whose first occurrence was a fuzzy match is upgraded when the same CIK appears later with
    the exact name (the directory may print several name variants for one CIK).
    """
    target = name.strip().casefold()
    exact: set[str] = set()
    order: list[str] = []
    seen: set[str] = set()
    for row in rows:
        cik = str(row.get("reportingCik") or row.get("cik") or "").strip()
        if not cik:
            continue
        if str(row.get("reportingName") or row.get("name") or "").strip().casefold() == target:
            exact.add(cik)
        if cik not in seen:
            seen.add(cik)
            order.append(cik)
    exact_first = [cik for cik in order if cik in exact]
    rest = [cik for cik in order if cik not in exact]
    return exact_first + rest


__all__ = ["FinanceInsiderTradingData", "FinanceInsiderTradingFetcher", "FinanceInsiderTradingQueryParams"]
