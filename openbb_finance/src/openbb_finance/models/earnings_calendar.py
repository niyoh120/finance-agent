"""Earnings calendar by listing market: FMP (US) or Futu (HK / CN A-shares).

``market`` routes to exactly one provider per market:

- ``us`` — ConvexValue/FMP ``earnings-calendar``. FMP mixes every exchange it
  covers, so US listings are identified by **listing venue** (see
  :mod:`openbb_finance.sources.us_listings`): the ``available-exchanges``
  directory (US venues print ``symbolSuffix = N/A``, i.e. US symbols are bare;
  foreign venues carry ``GRG.L``-style suffixes), ``profile.exchange`` for a
  dotted code the directory cannot settle, and the US class-share notation
  (library ``BRK.B`` <-> FMP ``BRK-B``). US-listed ADRs (``BABA``, NYSE) stay;
  ``GRG.L`` / ``0700.HK`` are dropped.
- ``hk`` / ``cn`` — Futu ``tabs=1`` with ``marketList`` 2 / 4. Codes keep
  their listing suffix and leading zeros (``00700.HK``, ``000001.XSHE``).

Rows are filtered by the provider's **report date** (FMP ``date``, Futu's
group date). FMP is asked in <=7-day segments, each paged from ``page=0`` to
an empty page; Futu's cursor chain is read to the last page of the end date
(a last page may carry next-day rows, which are dropped). Results are
de-duplicated, sorted by report date then standard symbol, and truncated to
``limit`` only when the final first-N rows are known.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.calendar_earnings import (
    CalendarEarningsData,
    CalendarEarningsQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import ErrorDetail, QueryError
from openbb_finance.models._coverage import (
    STATUS_FAILED,
    ExtractedRows,
    SourceCoverage,
    extraction_metadata,
    is_fatal,
)
from openbb_finance.models._paging import (
    ACTIVE_BUDGET,
    ACTIVE_STOPPED,
    RowBudget,
    StoppedFlag,
    read_pages,
    stop_active,
)
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import (
    SortDir,
    page_metadata,
    page_window,
    record_fields,
    require_bounded_limit,
    require_non_negative_int,
)
from openbb_finance.models._windows import (
    FMP_CALENDAR_MAX_PAGE,
    MAX_SEGMENT_DAYS,
    day_segments,
    utc_today,
    validate_window,
)
from openbb_finance.sources.us_listings import (
    EMPTY_DIRECTORY,
    ExchangeDirectory,
    ListingResolver,
    parse_exchange_directory,
    standard_symbol_key,
    to_fmp_symbol,
    to_library_symbol,
)

EarningsMarket = Literal["us", "hk", "cn"]
DEFAULT_EARNINGS_LIMIT = 200
#: Hard cap of one call (FMP answers 4000 rows a page, Futu 20: 1000 rows is under one FMP page
#: or 50 Futu pages — the most a single command invocation may pull from upstream).
MAX_EARNINGS_LIMIT = 1000


class FinanceEarningsCalendarQueryParams(CalendarEarningsQueryParams):
    """Earnings calendar query; dates are report dates (inclusive), defaults resolve to UTC today."""

    market: EarningsMarket = Field(default="us", description="Listing market: us (FMP), hk or cn (Futu).")
    start_date: dateType | None = Field(
        default=None,
        description="First report date (inclusive). Default: end_date.",
    )
    end_date: dateType | None = Field(
        default=None,
        description="Last report date (inclusive). Default: UTC today.",
    )
    symbol: str | None = Field(
        default=None,
        description="Keep only this security. US class shares use the dotted form (BRK.B).",
    )
    limit: int | None = Field(
        default=DEFAULT_EARNINGS_LIMIT,
        ge=1,
        description="Max records returned (after filtering, sorting and ``offset``); the default applies when "
        "omitted or None, the hard cap is MAX_EARNINGS_LIMIT.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=MAX_EARNINGS_LIMIT,
        description="Rows to skip after filtering and sorting (page through with ``limit``). With "
        "sort_by=report_date the upstream is read only as far as this window needs.",
    )
    sort_by: str | None = Field(
        default="report_date",
        description="Sort field: report_date (default) or symbol.",
    )
    sort_dir: SortDir = Field(default="asc", description="Sort direction: asc (default) or desc.")


class FinanceEarningsCalendarData(CalendarEarningsData):
    """One earnings event from one provider (whole row).

    The standard fields carry the FMP values; Futu rows leave them null and
    provide ``name``, ``pub_type`` and the price change instead.
    """

    report_date: dateType = Field(description="Report date as the provider publishes it.")
    symbol: str = Field(
        description="Security code with its listing suffix (00700.HK, 000001.XSHE) or US ticker (BRK.B)."
    )
    market: str = Field(description="Listing market the row was selected by: us / hk / cn.")
    source: str = Field(description="Data source: convexvalue (FMP) or futunn.")
    name: str | None = Field(default=None, description="Company name (Futu).")
    eps_actual: float | None = Field(default=None, description="Reported EPS (FMP).")
    eps_estimated: float | None = Field(default=None, description="Consensus EPS estimate (FMP).")
    revenue_actual: float | None = Field(default=None, description="Reported revenue (FMP).")
    revenue_estimated: float | None = Field(default=None, description="Consensus revenue estimate (FMP).")
    last_updated: str | None = Field(default=None, description="Date the provider last refreshed the row (FMP).")
    pub_type: Any | None = Field(default=None, description="Publication session code as given by Futu (raw).")
    change_ratio: Any | None = Field(default=None, description="Price change ratio as given by Futu (raw).")
    change_price: Any | None = Field(default=None, description="Price change as given by Futu (raw).")


@command("stocks.earnings-calendar", "财报日历（美股 FMP 按挂牌地筛选，中港富途）")
class FinanceEarningsCalendarFetcher(Fetcher[FinanceEarningsCalendarQueryParams, list[FinanceEarningsCalendarData]]):
    """Fetcher for the per-market earnings calendar."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEarningsCalendarQueryParams:
        # Forced paging, checked on the raw value (pydantic would coerce True -> 1, "5" -> 5 first):
        # ``limit`` gets its default when omitted and can never be lifted (None) or exceed the cap.
        params = dict(params)
        params["limit"] = require_bounded_limit(
            params.get("limit"), default=DEFAULT_EARNINGS_LIMIT, maximum=MAX_EARNINGS_LIMIT
        )
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        query = FinanceEarningsCalendarQueryParams(**params)
        validate_window(query.start_date, query.end_date)
        if query.sort_by not in (None, "report_date", "symbol"):
            raise ValueError(f"sort_by must be report_date or symbol, got {query.sort_by!r}")
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceEarningsCalendarQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        start, end = resolve_earnings_window(query.start_date, query.end_date)
        source_name = "convexvalue" if query.market == "us" else "futunn"
        selected = registry.ordered_by_names([source_name])
        if not selected:
            # The market selects exactly one source: an unconfigured one is a configuration error.
            raise QueryError.from_source(
                source_name, f"{source_name} is not enabled; {query.market} earnings need it (configure the API key)"
            )
        source = selected[0]

        coverage = SourceCoverage(source_name)
        # Paging budget: with ``sort_by=report_date`` the upstream is read newest/oldest-first in
        # date order, so once enough rows are in hand for ``[0, offset + limit)`` the remaining
        # date segments cannot change the window and are never requested. Any other sort key needs
        # every row to sort, so the window is cut afterwards (documented).
        need = query.offset + query.limit if query.sort_by in (None, "report_date") else None
        budget = RowBudget(need=need)
        # Cross-segment de-duplication: the same (source, report date, symbol) row is one result row,
        # so a repeat in a later segment must not consume the page budget again.
        seen: set[tuple[Any, ...]] = set()

        async def read_rows() -> list[dict[str, Any]]:
            if query.market == "us":
                # The venue / symbol filter runs per segment (the directory is fetched once, lazily,
                # and never when the source already stopped), so the budget counts rows that can
                # enter the result.
                listings = USListingFilter(source, coverage=coverage, budget=budget)
                wanted = to_library_symbol(to_fmp_symbol(query.symbol)) if query.symbol else None
                read = await fetch_us_earnings(
                    source,
                    start=start,
                    end=end,
                    coverage=coverage,
                    budget=budget,
                    descending=query.sort_dir == "desc",
                    keep_rows=lambda kept: listings.filter(kept, wanted),
                    seen=seen,
                )
                listings.report_if_unused()  # a source that stopped before the directory was needed: say so
                return read
            wanted = _normalize_requested(query.symbol) if query.symbol else None
            return await fetch_futu_earnings(
                source,
                market=query.market,
                start=start,
                end=end,
                coverage=coverage,
                budget=budget,
                descending=query.sort_dir == "desc",
                keep=(lambda row: _same_security(row["symbol"], wanted)) if wanted is not None else None,
                seen=seen,
            )

        token = ACTIVE_BUDGET.set(budget)  # every wire-level attempt charges this budget (retries included)
        stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
        try:
            rows = await read_rows()
        finally:
            ACTIVE_STOPPED.reset(stopped_token)
            ACTIVE_BUDGET.reset(token)
        if coverage.truncated:
            budget.truncated = True  # the venue filter could not confirm some codes: rows are missing

        rows = _dedupe(rows)
        rows = _sort(rows, query.sort_by, query.sort_dir)
        _finalize(coverage, collector, rows)
        start_i, end_i = page_window(len(rows), offset=query.offset, limit=query.limit)
        window = rows[start_i:end_i]
        meta = coverage_metadata(coverage)
        meta["page"] = page_metadata(
            len(rows),
            start_i,
            end_i,
            offset=query.offset,
            limit=query.limit,
            max_offset=MAX_EARNINGS_LIMIT,
            truncated=budget.truncated,
        )
        return ExtractedRows(window, meta)

    @staticmethod
    def transform_data(
        query: FinanceEarningsCalendarQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEarningsCalendarData]:
        del kwargs
        # The extraction stage already cut ``[offset, offset + limit)`` (so the upstream read could stop
        # early); applying ``limit`` again here would double-truncate.
        records = [
            FinanceEarningsCalendarData(**_numeric_cells(record_fields(FinanceEarningsCalendarData, row)))
            for row in data
        ]
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


def resolve_earnings_window(
    start: dateType | None, end: dateType | None, *, today: dateType | None = None
) -> tuple[dateType, dateType]:
    """Closed report-date window: no dates -> UTC today; one end -> that day; both -> inclusive."""
    validate_window(start, end)
    if start is None and end is None:
        day = today or utc_today()
        return day, day
    if end is None:
        return start, start  # type: ignore[return-value]
    if start is None:
        return end, end
    return start, end


def _segments(start: dateType, end: dateType, *, descending: bool) -> list[tuple[dateType, dateType]]:
    segments = day_segments(start, end, size=MAX_SEGMENT_DAYS)
    return segments[::-1] if descending else segments


async def fetch_us_earnings(
    source: Any,
    *,
    start: dateType,
    end: dateType,
    coverage: SourceCoverage,
    budget: RowBudget | None = None,
    descending: bool = False,
    keep: Callable[[dict[str, Any]], bool] | None = None,
    keep_rows: Callable[[list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]] | None = None,
    seen: set[tuple[Any, ...]] | None = None,
) -> list[dict[str, Any]]:
    """FMP earnings calendar: <=7-day segments in date order, every page of each, rows kept by report date.

    With a ``RowBudget`` the remaining segments are skipped (and reported as ``skipped: paging``)
    once enough rows are in hand — a page of 200 rows costs one or two segments, not twelve.
    ``keep`` (the caller's venue / symbol filter) runs per row before the count, so only rows that
    can enter the result are budgeted. The request budget bounds the pages read overall.
    """
    budget = budget or RowBudget(need=None)
    rows: list[dict[str, Any]] = []
    skipped_ranges: list[tuple[dateType, dateType]] = []
    for seg_start, seg_end in _segments(start, end, descending=descending):
        if budget.satisfied(len(rows)):
            skipped_ranges.append((seg_start, seg_end))  # reported once, as one closed interval
            budget.truncated = True
            continue
        if budget.exhausted:
            skipped_ranges.append((seg_start, seg_end))
            budget.truncated = True
            continue
        if coverage.stopped:
            skipped_ranges.append((seg_start, seg_end))
            continue

        async def fetch_page(page: int, _s: dateType = seg_start, _e: dateType = seg_end) -> list[dict[str, Any]]:
            return await source.fetch_earnings_calendar_page(start=_s, end=_e, page=page)

        batch = await read_pages(
            fetch_page,
            coverage=coverage,
            max_pages=FMP_CALENDAR_MAX_PAGE,
            scope=_label(seg_start, seg_end),
            budget=budget,
        )
        kept = _rows_in_window(batch, seg_start, seg_end, coverage, _label(seg_start, seg_end))
        if keep_rows is not None:
            kept = await keep_rows(kept)  # the caller's venue filter (memoized directory lookups)
        rows.extend(_accept(kept, keep=keep, seen=seen))
    if skipped_ranges:
        # One closed interval, not one gap per segment: a wide window with a small page skips
        # thousands of segments and must not inflate the response with thousands of gaps.
        coverage.gap(
            f"{_label(min(s for s, _ in skipped_ranges), max(e for _, e in skipped_ranges))}",
            RuntimeError(f"skipped: paging (not needed for this page; {len(skipped_ranges)} segment(s))"),
        )
        budget.truncated = True
    return rows


_NUMERIC_FIELDS = (
    "eps_actual",
    "eps_estimated",
    "eps_consensus",
    "eps_previous",
    "revenue_actual",
    "revenue_estimated",
)


def _numeric_cells(record: dict[str, Any]) -> dict[str, Any]:
    """Optional numeric cells: a non-numeric string (``N/A``, ``""``) is ``None``, never a validation error.

    One bad cell must not fail the whole command (the plan: optional fields are null when absent).
    """
    for key in _NUMERIC_FIELDS:
        value = record.get(key)
        if value is None or isinstance(value, (int, float)) and not isinstance(value, bool):
            continue
        try:
            record[key] = float(value) if isinstance(value, str) and value.strip() else None
        except ValueError:
            record[key] = None
    return record


def _rows_in_window(
    batch: list[dict[str, Any]], start: dateType, end: dateType, coverage: SourceCoverage, label: str
) -> list[dict[str, Any]]:
    """Rows whose report date parses and lies in ``[start, end]``; a malformed date drops that row only.

    One bad row must not turn a whole segment (and the rows before it) into a
    ``QUERY_ERROR``: the row is skipped, counted, and reported once per segment.
    """
    out: list[dict[str, Any]] = []
    bad = 0
    for row in batch:
        report = row.get("report_date")
        if report is None:
            bad += 1
            continue
        try:
            day = dateType.fromisoformat(str(report)[:10])
        except ValueError:
            bad += 1
            continue
        if start <= day <= end:
            out.append(row)
    if bad:
        coverage.gap(f"{label}/malformed rows", RuntimeError(f"{bad} row(s) without a valid report date were dropped"))
    return out


async def fetch_futu_earnings(
    source: Any,
    *,
    market: str,
    start: dateType,
    end: dateType,
    coverage: SourceCoverage,
    budget: RowBudget | None = None,
    descending: bool = False,
    keep: Callable[[dict[str, Any]], bool] | None = None,
    seen: set[tuple[Any, ...]] | None = None,
) -> list[dict[str, Any]]:
    """Futu earnings (``tabs=1``) in <=7-day segments; within a segment every page is read.

    The endpoint silently truncates a window longer than about a week (live 2026-11-28: the whole
    of October answered ``total=29`` while its weeks sum to 1,079), so the window is split into
    the same <=7-day segments the FMP calendars use and each segment is paged on its own (the
    adapter reads a segment's pages concurrently). Rows read before a failed page are kept and
    the page is reported; a stopped source skips the remaining segments (visibly).
    """
    from openbb_finance.sources.futunn import MARKET_BY_LISTING, _normalize_earnings

    budget = budget or RowBudget(need=None)
    rows: list[dict[str, Any]] = []
    skipped_ranges: list[tuple[dateType, dateType]] = []
    for seg_start, seg_end in _segments(start, end, descending=descending):
        label = _label(seg_start, seg_end)
        if budget.satisfied(len(rows)):
            skipped_ranges.append((seg_start, seg_end))  # reported once, as one closed interval
            budget.truncated = True
            continue
        if budget.exhausted:
            skipped_ranges.append((seg_start, seg_end))
            budget.truncated = True
            continue
        if coverage.stopped:
            skipped_ranges.append((seg_start, seg_end))
            continue
        result = await source.earnings_records(seg_start, seg_end, market=market, max_requests=budget.remaining)
        for _ in range(result.pages_ok):
            coverage.ok()
        coverage.rows += len(result.records)
        if result.capped:
            budget.truncated = True
            coverage.gap(label, RuntimeError("truncated: request budget exhausted before the last page"))
        elif not result.complete:
            # A failed or stalled page already names its own cause: this only marks that rows are
            # missing, so the page total is unknown and the caller must page on.
            budget.truncated = True
        if result.error is not None:
            scope = f"{label}/page {result.failed_page}" if result.failed_page is not None else label
            if is_fatal(result.error):
                coverage.stop(result.error, scope)
            else:
                coverage.gap(scope, result.error)
        bad = result.malformed  # non-object entries the adapter already dropped
        for item in result.records:
            try:
                row = _normalize_earnings(item, market=market)
            except Exception:  # noqa: BLE001 — a malformed item drops itself, never the pages before it
                bad += 1
                continue
            if not row.get("symbol"):
                bad += 1  # no code: the required output field would fail the whole command
                continue
            row_market = MARKET_BY_LISTING.get(str(row.get("listing_market") or ""))
            if row_market is None:
                bad += 1  # no recognised stockMarket: the venue is unconfirmed, so never labelled as the request's
                continue
            if row_market != market:
                continue  # a row of the other venue inside this page: it belongs to that market's query
            report = row.get("report_date")
            if report is None:
                bad += 1
                continue
            if seg_start <= report <= seg_end:
                rows.extend(_accept([row], keep=keep, seen=seen))
        if bad:
            coverage.gap(f"{label}/malformed rows", RuntimeError(f"{bad} malformed item(s) were dropped"))
    if skipped_ranges:
        # One closed interval, not one gap per segment: a wide window with a small page skips
        # thousands of segments and must not inflate the response with thousands of gaps.
        coverage.gap(
            f"{_label(min(s for s, _ in skipped_ranges), max(e for _, e in skipped_ranges))}",
            RuntimeError(f"skipped: paging (not needed for this page; {len(skipped_ranges)} segment(s))"),
        )
        budget.truncated = True
    return rows


def is_budget_spent() -> bool:
    """True when the running command has no request left (the wire layer refuses further dispatches)."""
    budget = ACTIVE_BUDGET.get()
    return budget is not None and bool(budget.exhausted)


def _needs_directory(code: str) -> bool:
    """True when the code's venue cannot be settled by shape alone (a separator: class share or suffix)."""
    value = code.strip().upper()
    return "." in value or "-" in value


def _profile_lookup(source: Any, coverage: SourceCoverage):
    async def _lookup(fmp_symbol: str) -> dict[str, Any] | None:
        if coverage.stopped:
            stop_active()  # every task of this command sees it (a shared box, not a task-local flag)
            raise RuntimeError(f"skipped: {coverage.stop_reason}")
        if is_budget_spent():
            raise RuntimeError("skipped: request budget exhausted")  # the symbol stays unconfirmed
        try:
            return await source.fetch_profile(fmp_symbol)  # the wire layer charges this request

        except Exception as exc:  # noqa: BLE001 — recorded; the symbol stays unconfirmed
            scope = f"profile/{fmp_symbol}"
            if is_fatal(exc):
                coverage.stop(exc, scope)
                stop_active()  # every task of this command (a sibling waiting out a backoff) must stop
            else:
                coverage.gap(scope, exc)
            raise

    return _lookup


def _normalize_requested(symbol: str) -> str:
    from openbb_finance.sources.symbols import to_openbb_symbol

    value = symbol.strip().upper()
    if value.isdigit() and len(value) == 5:
        return f"{value}.HK"
    return to_openbb_symbol(value)


def _same_security(row_symbol: str | None, wanted: str) -> bool:
    return (row_symbol or "").upper() == wanted


def _row_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """Identity ``_dedupe`` collapses: one source, one report date, one security."""
    return (row.get("source"), row.get("report_date"), row.get("symbol"))


def _accept(
    rows: list[dict[str, Any]],
    *,
    keep: Callable[[dict[str, Any]], bool] | None = None,
    seen: set[tuple[Any, ...]] | None = None,
) -> list[dict[str, Any]]:
    """Rows that can enter the result: the caller's filter passes and the row is not a repeat.

    Counting these (and only these) keeps the page budget honest: a segment of discarded or
    duplicate rows can never satisfy it before the rows that will actually be paged.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        if keep is not None and not keep(row):
            continue
        if seen is not None:
            key = _row_key(row)
            if key in seen:
                continue
            seen.add(key)
        out.append(row)
    return out


class USListingFilter:
    """Per-row US-listing filter applied while the segments are read.

    The exchange directory is fetched once, lazily: a source that already stopped is never asked
    for it, and the lookup counts against the request budget like any other request. Lookup
    failures stay visible (a coverage gap) and leave the symbol unconfirmed.
    """

    def __init__(self, source: Any, *, coverage: SourceCoverage, budget: RowBudget | None = None) -> None:
        self._source = source
        self._coverage = coverage
        self._budget = budget
        self._resolver: ListingResolver | None = None
        self._cache: dict[str, bool] = {}

    async def _ready(self, codes: list[str]) -> ListingResolver:
        """The resolver, fetching the directory only when a code's venue cannot be told from its shape.

        A bare code is US by FMP's own convention, so a segment of bare codes never costs a
        directory request (and a source that stopped before a separated code is never asked at all).
        """
        if self._resolver is None and not any(_needs_directory(code) for code in codes):
            return ListingResolver(directory=EMPTY_DIRECTORY)
        if self._resolver is None:
            coverage, budget = self._coverage, self._budget
            if coverage.stopped:
                coverage.gap("available-exchanges", RuntimeError(f"skipped: {coverage.stop_reason}"))
                directory = ExchangeDirectory()
            elif budget is not None and budget.exhausted:
                coverage.gap("available-exchanges", RuntimeError("skipped: request budget exhausted"))
                directory = ExchangeDirectory()
            else:
                try:
                    directory = parse_exchange_directory(await self._source.fetch_available_exchanges())
                except Exception as exc:  # noqa: BLE001 — visible, never silent
                    coverage.gap("available-exchanges", exc)
                    if is_fatal(exc):
                        coverage.stop(exc, "available-exchanges")
                    directory = ExchangeDirectory()
            self._resolver = ListingResolver(
                directory=directory, profile_lookup=_profile_lookup(self._source, coverage)
            )
        return self._resolver

    def report_if_unused(self) -> None:
        """Record the directory as skipped when the source stopped before it was ever needed.

        Without the directory only unambiguous symbols are confirmed, so the loss must be visible
        even when no separated code was read (the source stopped on the first segment).
        """
        if self._resolver is None and self._coverage.stopped:
            self._coverage.gap("available-exchanges", RuntimeError(f"skipped: {self._coverage.stop_reason}"))

    async def filter(self, rows: list[dict[str, Any]], wanted: str | None) -> list[dict[str, Any]]:
        """Keep the rows that are **confirmed** US listings and match ``wanted`` (``None`` = all).

        A code whose venue could not be confirmed (the lookup failed, or the request budget was
        spent) is reported as a coverage gap and marks the read truncated: dropping it silently
        would publish an incomplete page as if it were complete. Bare codes are US by FMP's own
        convention, so they need no directory — a spent budget never hides them.
        """
        candidates: list[str] = []
        needs_lookup: list[str] = []
        for row in rows:
            code = str(row.get("symbol") or "").strip().upper()
            if not code:
                continue  # a row without a code is never a US listing (it would pass the bare-symbol rule)
            if wanted is not None and to_library_symbol(code) != wanted:
                continue
            if code in self._cache or code in candidates:
                continue
            candidates.append(code)
            if _needs_directory(code):
                needs_lookup.append(code)
        # A bare code is US by FMP's own convention: settle it here, before the budget is consulted, so a
        # spent budget never hides a row that needed no request at all.
        for code in candidates:
            if not _needs_directory(code):
                self._cache[code] = True
        unconfirmed: list[str] = []
        if needs_lookup:
            if is_budget_spent():
                unconfirmed = needs_lookup
            else:
                resolver = await self._ready(needs_lookup)
                verdicts = await resolver.verdicts(candidates)
                for code, verdict in zip(candidates, verdicts, strict=True):
                    if verdict is None:
                        unconfirmed.append(code)
                    else:
                        self._cache[code] = verdict == "us"
                # a code the directory settles by shape is cached even when its batch carried lookups
                for code in candidates:
                    if not _needs_directory(code):
                        self._cache[code] = True
        if unconfirmed:
            listed = ",".join(unconfirmed[:5]) + ("…" if len(unconfirmed) > 5 else "")
            reason = "skipped: request budget exhausted" if is_budget_spent() else "the profile lookup did not answer"
            self._coverage.gap(
                f"profile/{listed}",
                RuntimeError(f"{len(unconfirmed)} separated code(s) could not be confirmed as US listings ({reason})"),
            )
            self._coverage.truncated = True
        out: list[dict[str, Any]] = []
        for row in rows:
            fmp_symbol = str(row.get("symbol") or "").strip().upper()
            if not self._cache.get(fmp_symbol):
                continue
            row = dict(row)
            row["symbol"] = to_library_symbol(fmp_symbol)
            row["market"] = "us"
            out.append(row)
        return out


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = (row.get("source"), row.get("report_date"), row.get("symbol"))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _sort(rows: list[dict[str, Any]], sort_by: str | None, sort_dir: str) -> list[dict[str, Any]]:
    """Sort by ``sort_by`` in ``sort_dir``; ties keep report date then standard symbol in the same direction.

    The provider order is not stable (FMP pages are date-descending with an
    arbitrary symbol order), so every tie is broken deterministically here.
    """
    reverse = sort_dir == "desc"
    key_name = sort_by or "report_date"

    with_value = [row for row in rows if row.get(key_name) is not None]
    without_value = [row for row in rows if row.get(key_name) is None]
    # Two passes: the tiebreak (standard symbol, always ascending) first, then a
    # stable sort on the primary key alone so only the primary key follows the direction.
    with_value.sort(key=lambda row: standard_symbol_key(str(row.get("symbol") or "")))
    with_value.sort(key=lambda row: _primary(row, key_name), reverse=reverse)
    return with_value + without_value


def _primary(row: dict[str, Any], key_name: str) -> Any:
    value = row.get(key_name)
    if key_name == "symbol":
        return standard_symbol_key(str(value or ""))
    return str(value or "")


def _label(start: dateType, end: dateType) -> str:
    return start.isoformat() if start == end else f"{start.isoformat()}..{end.isoformat()}"


def _finalize(coverage: SourceCoverage, collector: Any, rows: list[dict[str, Any]]) -> None:
    """Raise for a single-source zero-success route; otherwise record outcomes on the collector."""
    if coverage.status == STATUS_FAILED:
        message = coverage.gaps[-1].message if coverage.gaps else "no request succeeded"
        raise QueryError(ErrorDetail(source=coverage.source, category="upstream", message=message))
    if collector is not None:
        (collector.record_success if rows else collector.record_empty)(coverage.source)
        for gap in coverage.gaps:
            collector.record_error(coverage.source, RuntimeError(gap.message))


def coverage_metadata(coverage: SourceCoverage) -> dict[str, Any]:
    """``coverage`` entry of a source with gaps (scope of every failed/skipped request)."""
    return {"coverage": [coverage.as_dict()]} if coverage.gaps else {}


__all__ = [
    "DEFAULT_EARNINGS_LIMIT",
    "FinanceEarningsCalendarData",
    "FinanceEarningsCalendarFetcher",
    "FinanceEarningsCalendarQueryParams",
]
