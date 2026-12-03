"""Economic calendar: FMP (ConvexValue) ∪ Futu economic data, or either source alone.

``source`` selects the route:

- ``auto`` (default) — the **union** of FMP ``economic-calendar`` and Futu
  ``tabs=4`` economic data. Both sources produce whole rows; the same event
  (same UTC minute, same normalized region, same normalized full indicator
  name — period / yoy / sa qualifiers included) keeps the FMP row. A
  translation difference or an uncertain identity/time keeps both rows.
  FMP keeps speeches, holidays and pending releases (``actual`` null).
- ``convexvalue`` / ``futunn`` — that source only.

``country`` is optional. An explicit country is normalized to an ISO code,
mapped to Futu's ``nation`` (US -> 5, CN -> 1, ...) and the returned rows are
filtered on their real region. Omitted, every available region is requested.

Dates are UTC calendar days, closed on both ends; the default is UTC today.
FMP is asked in <=7-day segments (its ``from``/``to`` are dates in the
endpoint's time zone = UTC) and every page of each segment is read. Futu is
asked for the window with repeated ``nation[]`` / ``star[]`` array keys and
followed along ``seqMark`` to the last page.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date as dateType
from datetime import datetime, time, timezone
from typing import Any, ClassVar, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.economic_calendar import (
    EconomicCalendarData,
    EconomicCalendarQueryParams,
)
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extraction_metadata, is_fatal
from openbb_finance.models._list_query import day_window_rule
from openbb_finance.models._merge import _content_identity, calendar_key, dedupe_rows, normalize_region
from openbb_finance.models._paging import (
    ACTIVE_BUDGET,
    ACTIVE_STOPPED,
    RowBudget,
    StoppedFlag,
    read_pages,
)
from openbb_finance.models._routed import collector_from, resolve_registry
from openbb_finance.models._transforms import (
    page_metadata,
    page_window,
    record_fields,
    require_bounded_limit,
    require_non_negative_int,
)
from openbb_finance.models._windows import (
    DEFAULT_CALENDAR_LIMIT,
    FMP_CALENDAR_MAX_PAGE,
    MAX_CALENDAR_LIMIT,
    MAX_SEGMENT_DAYS,
    day_segments,
    utc_today,
    validate_window,
)

CalendarSource = Literal["auto", "convexvalue", "futunn"]
#: Duplicate precedence: the first source's whole row wins a strong match.
CALENDAR_PRECEDENCE = ("convexvalue", "futunn")


class FinanceEconomicCalendarQueryParams(EconomicCalendarQueryParams):
    """Economic calendar query (dates are UTC calendar days, closed on both ends)."""

    window_rule: ClassVar[dict[str, Any]] = day_window_rule()

    start_date: dateType | None = Field(
        default=None,
        description="Start date (inclusive, UTC). Default: UTC today.",
    )
    end_date: dateType | None = Field(
        default=None,
        description="End date (inclusive, UTC). Default: start_date.",
    )
    country: str | None = Field(
        default=None,
        description="ISO code or country name (US, CN, china, 德国...). Omit for every available region.",
    )
    limit: int = Field(
        default=DEFAULT_CALENDAR_LIMIT,
        ge=1,
        le=MAX_CALENDAR_LIMIT,
        description=f"Max records returned (after merging and sorting); default {DEFAULT_CALENDAR_LIMIT}, at most "
        f"{MAX_CALENDAR_LIMIT}. Page through with offset.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=MAX_CALENDAR_LIMIT,
        description="Rows to skip after merging and sorting (page through with limit).",
    )
    source: CalendarSource = Field(
        default="auto",
        description="auto = FMP ∪ Futu whole-row union; convexvalue or futunn = that source only.",
    )


class FinanceEconomicCalendarData(EconomicCalendarData):
    """One calendar event from a single source (whole row)."""

    date: Any = Field(description="Event instant, UTC (date-only when the source gives no time).")
    source: str | None = Field(default=None, description="Data source of this whole row: convexvalue / futunn.")


@command("economy.calendar", "财经日历（FMP ∪ 富途经济数据并集，可选国家与单源）")
class FinanceEconomicCalendarFetcher(Fetcher[FinanceEconomicCalendarQueryParams, list[FinanceEconomicCalendarData]]):
    """Fetcher for multi-source merged economic calendar data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEconomicCalendarQueryParams:
        # Forced paging on the raw values (pydantic would coerce True -> 1 before the model sees it).
        params = dict(params)
        params["limit"] = require_bounded_limit(
            params.get("limit"), default=DEFAULT_CALENDAR_LIMIT, maximum=MAX_CALENDAR_LIMIT
        )
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        query = FinanceEconomicCalendarQueryParams(**params)
        validate_window(query.start_date, query.end_date)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceEconomicCalendarQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        start, end = resolve_calendar_window(query.start_date, query.end_date)
        region = normalize_region(query.country) or None
        # Paging budget: the FMP segments are read in date order and stop once ``offset + limit`` rows
        # that can enter the result are in hand. The country filter runs per row (no request) and
        # rows without a date sort last, so neither is counted: a segment holding only rows the
        # filter discards never satisfies the budget.
        budget = RowBudget(need=query.offset + query.limit)
        keep = (lambda row: normalize_region(row.get("country")) == region) if region else None
        explicit = query.source != "auto"
        if explicit:
            # An explicitly selected source that is not enabled is a configuration error,
            # never an empty success.
            selected = registry.ordered_by_names([query.source])
            if not selected:
                raise QueryError.from_source(
                    query.source,
                    f"{query.source} is not enabled; select it in openbb_finance.toml or use source=auto",
                )
            sources = [
                s for s in selected if hasattr(s, "calendar_records") or hasattr(s, "fetch_economic_calendar_page")
            ]
        else:
            sources = route_calendar_sources(registry, "auto")
        coverages: dict[str, SourceCoverage] = {}

        async def fetch(source: Any) -> list[dict[str, Any]]:
            if source.name == "convexvalue":
                coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
                return await fetch_fmp_calendar(
                    source, start=start, end=end, coverage=coverage, budget=budget, keep=keep
                )
            coverage = coverages.setdefault(source.name, SourceCoverage(source.name))
            return await fetch_futu_calendar(
                source, start=start, end=end, region=region, coverage=coverage, budget=budget, keep=keep
            )

        rows: list[dict[str, Any]] = []
        token = ACTIVE_BUDGET.set(budget)  # one wire-level attempt = one request, retries included
        stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
        try:
            for source in sources:
                rows.extend(await _collect(source, fetch, collector, coverages, single=explicit))
        finally:
            ACTIVE_STOPPED.reset(stopped_token)
            ACTIVE_BUDGET.reset(token)

        # Minute matching joins rows of *different* sources only; two rows of one
        # source merge only when identical (a repeated page), so a same-source
        # revision (actual 0 -> 1) survives.
        merged = dedupe_rows(
            rows, precedence=list(CALENDAR_PRECEDENCE), strong_key=calendar_key, cross_source_only=True
        )
        merged.sort(key=_chronological)
        start_i, end_i = page_window(len(merged), offset=query.offset, limit=query.limit)
        meta = coverage_metadata(coverages)
        meta["page"] = page_metadata(
            len(merged),
            start_i,
            end_i,
            offset=query.offset,
            limit=query.limit,
            max_offset=MAX_CALENDAR_LIMIT,
            truncated=budget.truncated,
        )
        return ExtractedRows(merged[start_i:end_i], meta)

    @staticmethod
    def transform_data(
        query: FinanceEconomicCalendarQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[FinanceEconomicCalendarData]:
        del query, kwargs
        records = [FinanceEconomicCalendarData(**record_fields(FinanceEconomicCalendarData, row)) for row in data]
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


def resolve_calendar_window(
    start: dateType | None, end: dateType | None, *, today: dateType | None = None
) -> tuple[dateType, dateType]:
    """Closed UTC-day window: no dates -> UTC today; one end -> that day; both -> inclusive."""
    validate_window(start, end)
    if start is None and end is None:
        day = today or utc_today()
        return day, day
    if end is None:
        return start, start  # type: ignore[return-value]
    return (end if start is None else start), end


def route_calendar_sources(registry: Any, source: str) -> list[Any]:
    """Enabled, capable sources for ``source`` in precedence order."""
    names = ("convexvalue", "futunn") if source == "auto" else (source,)
    return [
        s
        for s in registry.ordered_by_names(list(names))
        if hasattr(s, "fetch_economic_calendar") or hasattr(s, "fetch_economic_calendar_page")
    ]


async def fetch_fmp_calendar(
    source: Any,
    *,
    start: dateType,
    end: dateType,
    coverage: SourceCoverage,
    budget: RowBudget | None = None,
    keep: Callable[[dict[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    """FMP economic calendar: <=7-day UTC segments, every page of each.

    With a ``RowBudget`` the later segments are skipped (and reported as ``skipped: paging``) once
    enough rows that can enter the result are in hand: ``keep`` (the country filter) runs per row,
    and only dated rows count (rows without a date sort last and never fill a page before them).
    """
    from openbb_finance.models._windows import within_days

    budget = budget or RowBudget(need=None)
    rows: list[dict[str, Any]] = []
    counted = 0  # rows that can enter the caller's page: kept, dated and not a repeat of one already counted
    counted_keys: set[tuple[Any, ...]] = set()
    skipped_ranges: list[tuple[dateType, dateType]] = []
    for seg_start, seg_end in day_segments(start, end, size=MAX_SEGMENT_DAYS):
        if budget.satisfied(counted):
            skipped_ranges.append((seg_start, seg_end))  # one closed interval, reported after the loop
            continue
        if budget.exhausted:
            skipped_ranges.append((seg_start, seg_end))
            budget.truncated = True
            continue
        if coverage.stopped:
            skipped_ranges.append((seg_start, seg_end))
            continue

        async def fetch_page(page: int, _s: dateType = seg_start, _e: dateType = seg_end) -> list[dict[str, Any]]:
            return await source.fetch_economic_calendar_page(start=_s, end=_e, page=page)

        batch = await read_pages(
            fetch_page,
            coverage=coverage,
            max_pages=FMP_CALENDAR_MAX_PAGE,
            scope=_range_label(seg_start, seg_end),
            paginates=False,  # the live endpoint answers every page with the same rows: a repeat is the end
            budget=budget,
        )
        for row in batch:
            moment = row.get("date")
            if moment is None or within_days(moment, seg_start, seg_end):
                if keep is not None and not keep(row):
                    continue
                rows.append(row)
                if moment is not None:
                    # The final merge folds identical same-source rows (a repeated page), so a repeat
                    # must not fill the page budget: count the identity the merge will collapse.
                    identity = (str(row.get("source")), _content_identity(row))
                    if identity not in counted_keys:
                        counted_keys.add(identity)
                        counted += 1

    if skipped_ranges:
        # A wide window with a small page skips thousands of segments: one interval, not thousands of gaps.
        coverage.gap(
            f"{_range_label(min(s for s, _ in skipped_ranges), max(e for _, e in skipped_ranges))}",
            RuntimeError(f"skipped: paging (not needed for this page; {len(skipped_ranges)} segment(s))"),
        )
        budget.truncated = True
    return rows


async def fetch_futu_calendar(
    source: Any,
    *,
    start: dateType,
    end: dateType,
    region: str | None,
    coverage: SourceCoverage,
    budget: RowBudget | None = None,
    keep: Callable[[dict[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Futu ``tabs=4``: one cursor chain; every answered page is recorded, rows read before a failure are kept.

    Without a ``region`` the combined ``nation[]=0..11`` query is **checked
    against per-region chains** (the plan's rule): Futu has been seen to
    answer the combined array with a subset of regions, so each known region
    is paged on its own and events the combined chain missed are added (by
    event id; exact repeats are dropped). A failed region chain is a gap
    carrying the region name; a stopped source derives no further chains.
    """
    from openbb_finance.models._windows import within_days

    budget = budget or RowBudget(need=None)

    async def read_window(ws: dateType, we: dateType) -> list[dict[str, Any]]:
        label = _range_label(ws, we)  # this segment, never the whole query window
        params = source.economic_calendar_params(ws, we, region=region)
        result = await source.calendar_records(params, max_requests=budget.remaining)
        for _ in range(result.pages_ok):
            coverage.ok()
        coverage.rows += len(result.records)
        combined_incomplete_flag = result.capped or not result.complete
        if result.capped:
            coverage.gap(label, RuntimeError("truncated: request budget exhausted before the last page"))
        # One predicate decides both whether the combined chain's failure can still be filled and whether
        # the per-region check runs: exactly one region chain is exact, so a mapped region needs no check.
        can_verify = (region is None or not _region_is_mapped(region)) and result.pages_ok > 0
        if result.error is not None:
            scope = f"{label}/page {result.failed_page}" if result.failed_page is not None else label
            if is_fatal(result.error):
                coverage.stop(result.error, scope)
            elif can_verify and not coverage.stopped:
                coverage.note(scope, result.error)  # a cause: a gap only if the region check cannot fill it
            else:
                coverage.gap(scope, result.error)  # one exact region, or nothing answered: nothing can fill it
        combined_dropped = 0
        combined_incomplete = False
        if result.malformed:
            coverage.gap(f"{label}/malformed rows", RuntimeError(f"{result.malformed} non-event entries were dropped"))
            combined_incomplete = True
        # Normalise the combined chain's records first: an item only normalisation can reject is dropped
        # here (and counted), so it never seeds the de-duplication set and hides the same broken item
        # when a region chain carries it too — that chain must still be able to report its own loss.
        records: list[dict[str, Any]] = []
        normalised: dict[int, dict[str, Any]] = {}  # id(raw item) -> its normalised row (the only pass)
        for item in result.records:
            row = _safe_economic(item)
            if row is None:
                combined_dropped += 1
                continue
            normalised[id(item)] = row
            records.append(item)
        if combined_dropped:
            coverage.gap(f"{label}/malformed rows", RuntimeError(f"{combined_dropped} malformed event(s) were dropped"))
            combined_incomplete = True
        # The per-region check only makes sense once the combined chain answered: a source that
        # failed its first page has nothing to check against and must not be asked nine more times.
        if can_verify and not coverage.stopped:
            seen_ids = {_event_identity(item) for item in records}
            skipped: list[str] = []
            region_gaps = 0
            for region_code in _region_check_codes():
                if coverage.stopped:
                    skipped.append(region_code)  # one gap for all of them below; the stop itself is already recorded
                    continue
                if budget.exhausted:
                    skipped.append(region_code)  # reported with the others below: the budget, visibly
                    continue
                region_params = source.economic_calendar_params(ws, we, nation_codes=(region_code,))
                chain = await source.calendar_records(region_params, max_requests=budget.remaining)
                for _ in range(chain.pages_ok):
                    coverage.ok()
                coverage.rows += len(chain.records)
                if chain.capped:
                    # The region chain stopped at the request budget: its dates are unverified and rows
                    # exist upstream, so the caller must see a truncation, not a complete answer.
                    budget.truncated = True
                    region_gaps += 1
                    coverage.gap(
                        f"{label}/region {_region_label(region_code)}",
                        RuntimeError("truncated: request budget exhausted before the last page"),
                    )
                if chain.error is not None:
                    named = _region_label(region_code)
                    scope = (
                        f"{label}/region {named}/page {chain.failed_page}"
                        if chain.failed_page is not None
                        else f"{label}/region {named}"
                    )
                    region_gaps += 1  # any failed region chain, fatal or not, leaves dates unverified
                    if is_fatal(chain.error):
                        coverage.stop(chain.error, scope)
                    else:
                        coverage.gap(scope, chain.error)
                if chain.malformed:
                    named = _region_label(region_code)
                    coverage.gap(
                        f"{label}/region {named}/malformed rows",
                        RuntimeError(f"{chain.malformed} non-event entries were dropped"),
                    )
                    region_gaps += 1  # that region's answer is incomplete: it cannot vouch for the combined chain
                # Normalise here, before the recovery decision: an event that only normalisation can reject
                # (an instant that overflows in UTC, an unparseable shape) is a dropped row of THIS region
                # and counts against it, so the combined chain's failure is never retracted on its behalf.
                region_dropped = 0
                for item in chain.records:
                    identity = _event_identity(item)  # id + whole content: a revision is not a duplicate
                    if identity in seen_ids:
                        continue
                    row = _safe_economic(item)
                    if row is None:
                        region_dropped += 1
                        continue
                    seen_ids.add(identity)
                    normalised[id(item)] = row
                    records.append(item)
                if region_dropped:
                    named = _region_label(region_code)
                    coverage.gap(
                        f"{label}/region {named}/malformed rows",
                        RuntimeError(f"{region_dropped} malformed event(s) were dropped"),
                    )
                    region_gaps += 1
            if skipped:
                # The reason is whichever stopped the loop: a spent budget or a stopped source (never "None").
                reason = coverage.stop_reason or "request budget exhausted"
                coverage.gap(f"{label}/regions {','.join(skipped)}", RuntimeError(f"skipped: {reason}"))
                region_gaps += 1
                if coverage.stop_reason is None:
                    budget.truncated = True  # unverified regions: rows may exist upstream
            recovered = region_gaps == 0 and not combined_incomplete
            if recovered:
                # Every region chain read its last page and the combined chain lost nothing at
                # normalisation: together they cover what its failed page would have held, so that
                # failure is not a missing event — and the read is complete after all.
                coverage.retract_notes()
            else:
                coverage.commit_notes()
                budget.truncated = True  # a gap remains: rows upstream were never read
        elif combined_incomplete_flag:
            budget.truncated = True  # a failed/repeated page already names its own cause
        rows = [normalised[id(item)] for item in records]  # every kept item was normalised (and kept) above
        return [
            row
            for row in rows
            if (row.get("date") is None or within_days(row["date"], ws, we)) and (keep is None or keep(row))
        ]

    if budget.need is None:
        return await read_window(start, end)
    rows: list[dict[str, Any]] = []
    counted = 0
    counted_keys: set[tuple[Any, ...]] = set()
    skipped_ranges: list[tuple[dateType, dateType]] = []
    for seg_start, seg_end in day_segments(start, end, size=MAX_SEGMENT_DAYS):
        if budget.satisfied(counted):
            skipped_ranges.append((seg_start, seg_end))
            continue
        if budget.exhausted:
            skipped_ranges.append((seg_start, seg_end))
            budget.truncated = True
            continue
        if coverage.stopped:
            skipped_ranges.append((seg_start, seg_end))
            continue
        for row in await read_window(seg_start, seg_end):
            rows.append(row)
            moment = row.get("date")
            if moment is not None:
                identity = (str(row.get("source")), _content_identity(row))
                if identity not in counted_keys:
                    counted_keys.add(identity)
                    counted += 1
    if skipped_ranges:
        coverage.gap(
            _range_label(min(a for a, _ in skipped_ranges), max(b for _, b in skipped_ranges)),
            RuntimeError(f"skipped: paging (not needed for this page; {len(skipped_ranges)} segment(s))"),
        )
        budget.truncated = True
    return rows


def _region_is_mapped(region: str) -> bool:
    """True when ``region`` maps to its own ``nation`` code (then one exact chain is enough)."""
    from openbb_finance.sources.futunn import NATION_BY_REGION

    return region.upper() in NATION_BY_REGION


def _region_label(code: str) -> str:
    """``US`` for a mapped code, ``nation 0`` for the "other" group (several regions share it)."""
    from openbb_finance.sources.futunn import NATION_BY_REGION

    for name, nation in NATION_BY_REGION.items():
        if nation == code and code != "0":
            return name
    return f"nation {code}"


def _region_check_codes() -> list[str]:
    """Every ``nation`` code the combined request asks for, in the request's order.

    The check must be as wide as the combined chain: the live endpoint answers
    ``nation=0`` (EU, New Zealand, India, Spain, Switzerland, Russia, Italy...)
    and ``nation=8`` (Singapore) with data that the combined chain can omit,
    so checking only the codes that carry a mapped region name would leave
    those regions silently uncovered. Codes without data answer an empty page.
    """
    from openbb_finance.sources.futunn import ALL_NATION_CODES

    return list(ALL_NATION_CODES)


def _safe_economic(item: dict[str, Any]) -> dict[str, Any] | None:
    from openbb_finance.sources.futunn import _normalize_economic

    try:
        return _normalize_economic(item)
    except Exception:  # noqa: BLE001 — a malformed event drops itself
        return None


def _event_identity(item: dict[str, Any]) -> str:
    from openbb_finance.sources.futunn import _event_identity as futu_event_identity

    return futu_event_identity(item)


async def _collect(
    source: Any,
    fetch: Callable[[Any], Awaitable[list[dict[str, Any]]]],
    collector: Any,
    coverages: dict[str, SourceCoverage],
    *,
    single: bool,
) -> list[dict[str, Any]]:
    """Run one source.

    Single-source route (``source=convexvalue|futunn``): zero answered requests
    raises ``QueryError``; answered requests plus gaps return the rows.
    Union route: a failed source is recorded and the healthy source still
    contributes.
    """
    from openbb_finance.sources.base import SourceSkippedError

    try:
        rows = await fetch(source)
    except SourceSkippedError:
        if single:
            raise QueryError.from_source(source.name, f"{source.name} is not configured") from None
        return []
    except Exception as exc:  # noqa: BLE001
        if collector is not None:
            collector.record_error(source.name, exc)
        if single:
            raise QueryError.from_exception(exc, source=source.name) from exc
        return []
    coverage = coverages.get(source.name)
    failed = coverage is not None and coverage.answered == 0 and coverage.gaps
    if failed and single:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source=source.name)
    if collector is not None:
        (collector.record_success if rows else collector.record_empty)(source.name)
        for gap in coverage.gaps if coverage else []:
            collector.record_error(source.name, RuntimeError(gap.message))
    return rows


def coverage_metadata(coverages: dict[str, SourceCoverage]) -> dict[str, Any]:
    """``coverage`` entries of the sources with gaps; empty when every request answered."""
    partial = [coverage.as_dict() for coverage in coverages.values() if coverage.gaps]
    return {"coverage": partial} if partial else {}


def _range_label(start: dateType, end: dateType) -> str:
    from openbb_finance.models._windows import date_range_key

    return date_range_key(start, end)


def _chronological(row: dict[str, Any]) -> tuple[Any, ...]:
    """Event instant ascending (a date-only row sorts at the start of its day), then region, then name."""
    moment = row.get("date")
    if moment is None:
        return (float("inf"), "", "")
    if isinstance(moment, datetime):
        aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        stamp = aware.timestamp()
    elif isinstance(moment, dateType):
        stamp = datetime.combine(moment, time.min, tzinfo=timezone.utc).timestamp()
    else:
        stamp = float("inf")
    return (stamp, normalize_region(row.get("country")), str(row.get("event") or ""))


__all__ = [
    "CALENDAR_PRECEDENCE",
    "FinanceEconomicCalendarData",
    "FinanceEconomicCalendarFetcher",
    "FinanceEconomicCalendarQueryParams",
]
