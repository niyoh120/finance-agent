"""Index constituents and treasury / risk-premium rates from ConvexValue /fmp/stable.

| command | CV path | notes |
|---|---|---|
| ``index.constituents`` | ``{sp500,nasdaq,dowjones}-constituent`` (+ ``historical-``) | default SP500 current |
| | | ``historical=True`` keeps added/removed symbols, dates and reasons |
| ``economy.treasury-rates`` | ``treasury-rates`` | daily series in <=90-day segments; no dates = latest |
| ``economy.treasury-rates`` | ``treasury-rates`` | daily series in <=90-day segments; no dates = latest stretch |
| ``economy.risk-premium`` | ``market-risk-premium`` | whole snapshot, optional country filter, paged locally |

``treasury-rates`` rows carry ``month1..year30`` (percent points); the standard model documents fractions, so
every rate is divided by 100 (a real ``0`` stays ``0``).
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import timedelta
from typing import Any, ClassVar, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.index_constituents import IndexConstituentsData
from openbb_core.provider.standard_models.risk_premium import RiskPremiumData
from openbb_core.provider.standard_models.treasury_rates import TreasuryRatesData
from openbb_core.provider.standard_models.yield_curve import YieldCurveData
from pydantic import Field

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, extracted_page, record_coverage
from openbb_finance.models._fmp import (
    LIMIT_DESCRIPTION,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
    read_segments,
    resolve_series_window,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD, series_window_rule
from openbb_finance.models._paging import MAX_PAGE_REQUESTS, RequestBudgetSpent
from openbb_finance.models._transforms import (
    SortDir,
    require_non_negative_int,
    require_positive_int_or_none,
    sort_rows_standard,
)
from openbb_finance.models._windows import utc_today
from openbb_finance.sources import convexvalue as cv

TREASURY_SEGMENT_DAYS = 90
TREASURY_LOOKBACK_DAYS = 90
#: Request size for the daily series: the endpoint truncates a longer window to its last ~30 rows
#: (live 2026-11-30), so every request stays at or below the clip and is answered whole.
CLIPPED_SEGMENT_DAYS = 30
# The curve's backward search spans a few 90-day segments: the latest trading day on/before the
# requested date usually sits in the newest one, holidays aside.
# The curve's backward search is bounded by the command's request budget (400 dispatches shared with
# every other CV request of the invocation), reached after ~13 years of 30-day segments: the latest
# trading day on/before any reasonable date is found, and a date with no observation in that whole
# span ends with the budget's own gap (never a silent empty).
CURVE_LOOKBACK_DAYS = CLIPPED_SEGMENT_DAYS * MAX_PAGE_REQUESTS  # the 400-dispatch command budget is the real bound
_MATURITIES: dict[str, str] = {
    "month1": "month_1",
    "month2": "month_2",
    "month3": "month_3",
    "month6": "month_6",
    "year1": "year_1",
    "year2": "year_2",
    "year3": "year_3",
    "year5": "year_5",
    "year7": "year_7",
    "year10": "year_10",
    "year20": "year_20",
    "year30": "year_30",
}
#: Display label of each maturity in curve order.
_MATURITY_LABELS: list[tuple[str, str]] = [
    ("month_1", "month_1"),
    ("month_2", "month_2"),
    ("month_3", "month_3"),
    ("month_6", "month_6"),
    ("year_1", "year_1"),
    ("year_2", "year_2"),
    ("year_3", "year_3"),
    ("year_5", "year_5"),
    ("year_7", "year_7"),
    ("year_10", "year_10"),
    ("year_20", "year_20"),
    ("year_30", "year_30"),
]


def _fail_if_nothing(coverage: SourceCoverage, rows: list[Any]) -> None:
    if coverage.answered == 0 and coverage.gaps:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source="convexvalue")
    del rows


def _rate(value: Any) -> float | None:
    """Percent points -> fraction; a real 0 stays 0; non-numeric -> None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value) / 100.0
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# index.constituents
# --------------------------------------------------------------------------- #


class FinanceIndexConstituentsQueryParams(QueryParams):
    symbol: Literal["sp500", "nasdaq", "dowjones"] = Field(
        default="sp500", description="Index: sp500 (default), nasdaq or dowjones."
    )
    historical: bool = Field(default=False, description="True: historical additions/removals with dates and reasons.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(default=0, ge=0, description="Rows to skip in the sorted snapshot.")
    sort_by: Literal["symbol", "name", "date_added", "date"] = Field(default="symbol", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="asc", description=SORT_DIR_DESCRIPTION)


class FinanceIndexConstituentsData(IndexConstituentsData):
    """One constituent (current) or one addition/removal event (historical)."""

    __alias_dict__ = {
        "headquarter": "headQuarter",
        "date_added": "dateFirstAdded",
        "industry": "subSector",
        "name": "addedSecurity",
        "removed_symbol": "removedTicker",
        "removed_name": "removedSecurity",
        "date": "date",
    }

    symbol: str | None = Field(default=None, description="Constituent symbol (the added ticker for an event).")
    name: str | None = Field(default=None, description="Company name (the added security for an event).")
    sector: str | None = Field(default=None)
    industry: str | None = Field(default=None)
    headquarter: str | None = Field(default=None)
    date_added: dateType | None = Field(default=None, description="Date first added to the index.")
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)
    founded: dateType | str | None = Field(default=None)
    index: str | None = Field(default=None, description="The index this row belongs to.")
    date_added_text: str | None = Field(default=None, description="Historical: the textual 'date added' as published.")
    removed_symbol: str | None = Field(default=None, description="Symbol removed (historical events).")
    removed_name: str | None = Field(default=None, description="Name removed (historical events).")
    reason: str | None = Field(default=None, description="Reason for the change (historical events).")
    date: dateType | None = Field(default=None, description="Event date (historical).")
    change_type: str | None = Field(
        default=None, description="Event type as published (e.g. replacement, addition, removal)."
    )


def _constituent_row(row: dict[str, Any], index: str, historical: bool) -> dict[str, Any]:
    out = dict(row)
    out["symbol"] = (
        row.get("symbol") or row.get("addedTicker") or row.get("removedTicker")
    )  # a pure removal still has a symbol
    out["index"] = index
    out["change_type"] = row.get("changeType")
    if historical:
        # The historical feed prints ``dateAdded`` as free text ("November 5, 2026"): the event ``date`` is the
        # structured field, so the textual one is kept as ``date_added_text`` and never parsed as a date.
        out.pop("dateAdded", None)
        out["date_added_text"] = row.get("dateAdded") or None
    for key in ("removedSymbol", "removedSecurity", "reason"):
        # Only tidy keys the upstream actually printed: a planted ``removedSymbol`` would shadow the alias
        # ``removed_symbol`` -> ``removedTicker`` through the model's camelCase alias generator.
        if key in out and out[key] in ("''", "None"):
            out[key] = None
    out.pop("changes", None)
    return out


@command("index.constituents", "指数成分（ConvexValue/FMP sp500 / nasdaq / dowjones；historical=True 取历史增删）")
class FinanceIndexConstituentsFetcher(Fetcher[FinanceIndexConstituentsQueryParams, list[FinanceIndexConstituentsData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceIndexConstituentsQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceIndexConstituentsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceIndexConstituentsQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        endpoint = f"{'historical-' if query.historical else ''}{query.symbol}-constituent"
        coverage = SourceCoverage("convexvalue")
        rows = await paging.read_snapshot(
            lambda: cv_rows(endpoint, kwargs.get("collector")), coverage=coverage, scope=endpoint
        )
        _fail_if_nothing(coverage, rows)
        rows = [_constituent_row(row, query.symbol, query.historical) for row in rows]
        # The historical feed's structured event day is ``date``; ``date_added`` there is free text.
        sort_field = "date" if (query.historical and query.sort_by == "date_added") else query.sort_by
        rows = sort_rows_standard(rows, FinanceIndexConstituentsData, sort_field, query.sort_dir)
        record_coverage(kwargs.get("collector"), coverage, rows)
        from openbb_finance.models._directory import slice_directory

        # A snapshot with malformed rows has an unknown total and says so (coverage + truncated).
        page_rows, meta = slice_directory(rows, offset=query.offset, limit=query.limit, complete=not coverage.gaps)
        meta["truncated"] = coverage.truncated
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(page_rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceIndexConstituentsQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceIndexConstituentsData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        records = [FinanceIndexConstituentsData.model_validate(row) for row in data]
        meta = extraction_metadata(data)
        meta["sort_by"] = query.sort_by
        meta["sort_dir"] = query.sort_dir
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# economy.treasury-rates
# --------------------------------------------------------------------------- #


class FinanceTreasuryRatesQueryParams(QueryParams):
    window_rule: ClassVar[dict[str, Any]] = series_window_rule(TREASURY_LOOKBACK_DAYS)
    start_date: dateType | None = Field(default=None, description="First date (inclusive).")
    end_date: dateType | None = Field(
        default=None, description="Last date (inclusive). A lone end_date looks back 90 days."
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceTreasuryRatesData(TreasuryRatesData):
    """One day of Treasury par yields (fractions)."""

    __alias_dict__ = _MATURITIES

    date: dateType | None = Field(default=None, description="Observation date.")
    week_4: float | None = Field(default=None, description="4-week bill (fraction).")
    month_1: float | None = Field(default=None, description="1-month rate (fraction).")
    month_2: float | None = Field(default=None, description="2-month rate (fraction).")
    month_3: float | None = Field(default=None, description="3-month rate (fraction).")
    month_6: float | None = Field(default=None, description="6-month rate (fraction).")
    year_1: float | None = Field(default=None, description="1-year rate (fraction).")
    year_2: float | None = Field(default=None, description="2-year rate (fraction).")
    year_3: float | None = Field(default=None, description="3-year rate (fraction).")
    year_5: float | None = Field(default=None, description="5-year rate (fraction).")
    year_7: float | None = Field(default=None, description="7-year rate (fraction).")
    year_10: float | None = Field(default=None, description="10-year rate (fraction).")
    year_20: float | None = Field(default=None, description="20-year rate (fraction).")
    year_30: float | None = Field(default=None, description="30-year rate (fraction).")


def _treasury_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"date": str(row.get("date") or "")[:10] or None}
    for key, value in row.items():
        out[_MATURITIES.get(key, key)] = _rate(value) if key in _MATURITIES else value
    return out


async def _read_treasury(
    start: dateType, end: dateType, coverage: SourceCoverage, collector: SourceCollector | None
) -> list[dict[str, Any]]:
    """``treasury-rates`` over ``[start, end]`` in <=90-day closed segments, de-duplicated by date, newest first.

    Each segment is one request under the command budget. A segment that fails after rows were read
    keeps them and names the failed range on *coverage* (the total is then unknown); a reversed
    window is a parameter error.
    """

    async def fetch_segment(seg_start: dateType, seg_end: dateType) -> list[dict[str, Any]]:
        return await cv_rows("treasury-rates", collector, **{"from": seg_start.isoformat(), "to": seg_end.isoformat()})

    # The endpoint truncates its answers (a live 90-day window answered only its last 30 days, live
    # 2026-11-30), so the series is read directly in <=CLIPPED_SEGMENT_DAYS closed segments: every
    # request is at most the clip size and is therefore answered whole. A segment that answers no
    # observation inside its own range is a named gap (never a silent hole reported complete).
    rows = await read_segments(
        fetch_segment,
        start=start,
        end=end,
        segment_days=CLIPPED_SEGMENT_DAYS,
        coverage=coverage,
        endpoint="treasury-rates",
    )
    rows = await _report_empty_segments(rows, end, coverage=coverage)
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for row in rows:
        key = str(row.get("date") or "")[:10]
        # A row outside the requested window is an upstream overrun (a single-day query answered the
        # next day too): it is never returned under a window the caller did not ask for.
        if key and key not in seen and start.isoformat() <= key <= end.isoformat():
            seen.add(key)
            deduped.append(_treasury_row(row))
    return deduped


async def _report_empty_segments(
    rows: list[dict[str, Any]],
    end: dateType,
    *,
    coverage: SourceCoverage,
) -> list[dict[str, Any]]:
    """Name every ``CLIPPED_SEGMENT_DAYS`` range of the window that carries no observation.

    Each range was requested whole (at most the clip size), so an empty range is either a closed
    market (a holiday-only range) or an upstream omission; both are reported as a gap on exactly
    that range so the series is never claimed complete on silence.
    """

    present = {str(r.get("date") or "")[:10] for r in rows if r.get("date")}
    # The shared reader records the segments that produced a valid answer (a mixed segment counts):
    # the diagnosis walks exactly those — a failed / budget-cut segment and everything after it are
    # the reader's own failed / unread records, never re-labelled "no observation" here.
    answered_ranges: list[tuple[dateType, dateType]] = getattr(coverage, "answered_ranges", [])
    for seg_start, seg_end in answered_ranges:
        seg_end = min(seg_end, end)
        in_range = sorted(d for d in present if seg_start.isoformat() <= d <= seg_end.isoformat())
        if in_range:
            # Business days without an observation inside an otherwise answered range: the series is
            # published on business days, so a missing Tuesday is either a market holiday or an upstream
            # omission. Without a trading calendar the two are told apart only by the data, so the
            # count is surfaced as a note (never a silent hole, never a false failure on a holiday).
            business_days = sum(
                1 for i in range((seg_end - seg_start).days + 1) if (seg_start + timedelta(days=i)).weekday() < 5
            )
            if len(in_range) < business_days:
                coverage.note(
                    f"treasury-rates/{seg_start.isoformat()}..{seg_end.isoformat()}",
                    RuntimeError(
                        f"{business_days - len(in_range)} business day(s) in {seg_start.isoformat()}"
                        f"..{seg_end.isoformat()} have no observation (holiday or omission)"
                    ),
                )
        if not in_range:
            # A range made of weekends only is a legitimately empty range for a daily *business-day*
            # series (no calendar is needed to know Saturday and Sunday print nothing); any other empty
            # range is a named gap.
            weekend_only = all(
                (seg_start + timedelta(days=i)).weekday() >= 5 for i in range((seg_end - seg_start).days + 1)
            )
            if not weekend_only:
                scope = f"treasury-rates/{seg_start.isoformat()}..{seg_end.isoformat()}"
                coverage.gap(scope, RuntimeError(f"no observation in {seg_start.isoformat()}..{seg_end.isoformat()}"))
                coverage.truncated = True
    return rows


async def _read_curve_history(
    day: dateType, coverage: SourceCoverage, collector: SourceCollector | None
) -> list[dict[str, Any]]:
    """Observations ``<= day`` for the curve: newest segment first, stopping once a segment has one."""
    return await _read_curve_history_segments(day, coverage, collector, start_offset=0)


async def _read_curve_history_segments(
    day: dateType, coverage: SourceCoverage, collector: SourceCollector | None, *, start_offset: int
) -> list[dict[str, Any]]:
    """Segments read backwards from ``day - start_offset`` days, stopping at the first usable observation.

    A segment whose rows all sit after ``day`` proves nothing about earlier days: the search continues
    with the next older segment (a failed segment is a gap and the search proceeds, within the budget).
    """

    async def fetch_segment(seg_start: dateType, seg_end: dateType) -> list[dict[str, Any]]:
        return await cv_rows("treasury-rates", collector, **{"from": seg_start.isoformat(), "to": seg_end.isoformat()})

    rows: list[dict[str, Any]] = []
    try:
        cursor_end = day - timedelta(days=start_offset)
    except OverflowError:
        cursor_end = dateType.min
    try:
        floor = day - timedelta(days=CURVE_LOOKBACK_DAYS - 1)
    except OverflowError:
        floor = dateType.min  # a date near date.min has less history than the look-back: search what exists
    while cursor_end >= floor:
        try:
            # The same 30-day bound as the daily series: a longer request is clipped to its newest
            # rows and an earlier observation inside the segment would be skipped.
            seg_start = max(floor, cursor_end - timedelta(days=CLIPPED_SEGMENT_DAYS - 1))
        except OverflowError:
            seg_start = floor
        scope = f"treasury-rates/{seg_start.isoformat()}..{cursor_end.isoformat()}"
        first = not coverage.answered and not coverage.gaps
        try:
            batch = await fetch_segment(seg_start, cursor_end)
        except RequestBudgetSpent as exc:
            coverage.gap(scope, exc)
            coverage.truncated = True
            break
        except Exception as exc:  # noqa: BLE001
            from openbb_finance.models._fmp_paging import _classify
            from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

            if isinstance(exc, ConvexValueMixedRows):
                # A mixed segment is a valid answer: its valid rows are kept, the malformed ones are a
                # gap. Counted once here (not again below): one dispatch, one answer.
                coverage.ok(len(exc.rows))
                coverage.gap(scope, exc)
                coverage.truncated = True
                batch = exc.rows
            else:
                _classify(coverage, exc, scope, first_page=first)
                if not coverage.answered:
                    raise
                coverage.truncated = True
                break
        else:
            coverage.ok(len(batch))
        # An observation is honoured only inside the segment that was requested and on/before the day:
        # a row outside its own segment is an upstream overrun and proves nothing about earlier days.
        usable = [
            _treasury_row(r)
            for r in batch
            if seg_start.isoformat() <= str(r.get("date") or "")[:10] <= min(cursor_end, day).isoformat()
        ]
        rows.extend(usable)
        if usable:
            break
        # This whole segment carried only days after *day*: it proves nothing about earlier days
        # (the plan: the latest earlier trading day). Try the next older segment within the budget.
        try:
            cursor_end = seg_start - timedelta(days=1)
        except OverflowError:
            cursor_end = dateType.min
            if seg_start == dateType.min:
                break
    if not rows and not coverage.truncated and not coverage.gaps:
        # Every segment of the look-back answered nothing on/before the date (the budget did not
        # cut the search): there is no observation in the searchable history and that is said.
        coverage.gap(
            f"treasury-rates/before {day.isoformat()}",
            RuntimeError(f"no observation on or before {day.isoformat()} within {CURVE_LOOKBACK_DAYS} days"),
        )
        coverage.truncated = True
    rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    return rows


@command("economy.treasury-rates", "美国国债收益率（ConvexValue/FMP treasury-rates，≤90 天分段，小数单位）")
class FinanceTreasuryRatesFetcher(Fetcher[FinanceTreasuryRatesQueryParams, list[FinanceTreasuryRatesData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceTreasuryRatesQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        query = FinanceTreasuryRatesQueryParams(**params)
        resolve_series_window(query.start_date, query.end_date, today=utc_today(), lookback=TREASURY_LOOKBACK_DAYS)
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceTreasuryRatesQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = kwargs.get("collector")
        coverage = SourceCoverage("convexvalue")
        start, end = resolve_series_window(
            query.start_date, query.end_date, today=utc_today(), lookback=TREASURY_LOOKBACK_DAYS
        )
        with paging.cv_request_scope(need=None):
            if start is None or end is None:
                payload = await paging.read_snapshot(
                    lambda: cv_rows("treasury-rates", collector), coverage=coverage, scope="treasury-rates"
                )
                rows = [_treasury_row(row) for row in payload]
            else:
                rows = await _read_treasury(start, end, coverage, collector)
        _fail_if_nothing(coverage, rows)
        record_coverage(collector, coverage, rows)
        # The sort runs on the normalized rows and the caller's limit truncates afterwards.
        rows = sort_rows_standard(rows, FinanceTreasuryRatesData, "date", "asc")
        if query.sort_dir == "desc":
            rows.reverse()
        return extracted_page(rows, query.limit, coverage, collector=collector)

    @staticmethod
    def transform_data(
        query: FinanceTreasuryRatesQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceTreasuryRatesData]]:
        del kwargs
        records = [FinanceTreasuryRatesData.model_validate(row) for row in data]
        meta = dict(getattr(data, "metadata", {}) or {})
        meta.update({"returned": len(records), "sort_dir": query.sort_dir})
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# economy.yield-curve
# --------------------------------------------------------------------------- #


class FinanceYieldCurveQueryParams(QueryParams):
    date: dateType | None = Field(default=None, description="Curve date; default the latest available trading day.")


class FinanceYieldCurveData(YieldCurveData):
    """One point of the curve: the observed date, the maturity and the rate (fraction)."""

    date: dateType | None = Field(
        default=None, description="Actual observation date (the requested day or the latest earlier trading day)."
    )
    maturity: str = Field(description="Maturity label (month_1 .. year_30).")
    rate: float | None = Field(default=None, description="Par yield as a fraction (4.94% -> 0.0494).")


@command(
    "economy.yield-curve", "国债收益率曲线（ConvexValue/FMP treasury-rates 按指定日或最近可用交易日，rate 为小数）"
)
class FinanceYieldCurveFetcher(Fetcher[FinanceYieldCurveQueryParams, list[FinanceYieldCurveData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceYieldCurveQueryParams:
        return FinanceYieldCurveQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceYieldCurveQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = kwargs.get("collector")
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            if query.date is not None:
                # The requested day or the latest earlier trading day: read backwards in <=90-day
                # closed segments (at most CURVE_LOOKBACK_DAYS in total) until a segment answers an
                # observation on or before the date; every row is bounded by the requested date locally.
                rows = await _read_curve_history(query.date, coverage, collector)
            else:
                payload = await paging.read_snapshot(
                    lambda: cv_rows("treasury-rates", collector), coverage=coverage, scope="treasury-rates"
                )
                rows = [_treasury_row(r) for r in payload]
        _fail_if_nothing(coverage, rows)
        record_coverage(collector, coverage, rows)
        rows = [r for r in rows if r.get("date")]
        if not rows:
            # The same coverage bookkeeping as a non-empty answer: the search's gaps / truncation say
            # why no observation was found (never a bare empty list).
            meta: dict[str, Any] = {"truncated": coverage.truncated}
            meta.update(paging.coverage_metadata(coverage))
            return ExtractedRows([], meta)
        observed = max(str(r["date"]) for r in rows)
        curve = next(r for r in rows if str(r["date"]) == observed)
        # Emitted in maturity order (1 month .. 30 years); a missing tenor is a null rate.
        rows = [{"date": observed, "maturity": label, "rate": curve.get(field)} for field, label in _MATURITY_LABELS]
        meta: dict[str, Any] = {"truncated": coverage.truncated}
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceYieldCurveQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceYieldCurveData]]:
        del kwargs
        records = [FinanceYieldCurveData.model_validate(row) for row in data]
        meta: dict[str, Any] = dict(getattr(data, "metadata", {}) or {})
        meta.update({"returned": len(records), "filtered": len(records)})
        if records:
            meta["date"] = records[0].date.isoformat()
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# economy.risk-premium
# --------------------------------------------------------------------------- #


class FinanceRiskPremiumQueryParams(QueryParams):
    country: str | None = Field(default=None, description="Filter by country name (case-insensitive).")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(default=0, ge=0, description="Rows to skip (any non-negative offset traverses the snapshot).")
    sort_by: Literal["country", "continent", "total_equity_risk_premium", "country_risk_premium"] = Field(
        default="country", description=SORT_BY_DESCRIPTION
    )
    sort_dir: SortDir = Field(default="asc", description=SORT_DIR_DESCRIPTION)


class FinanceRiskPremiumData(RiskPremiumData):
    """Country risk premium (as published, percent points)."""

    country: str | None = Field(default=None, description="Market country.")
    continent: str | None = Field(default=None)
    total_equity_risk_premium: float | None = Field(
        default=None, description="Total equity risk premium (percent points)."
    )
    country_risk_premium: float | None = Field(
        default=None, description="Country-specific risk premium (percent points)."
    )


@command("economy.risk-premium", "市场风险溢价（ConvexValue/FMP market-risk-premium，整批快照本地分页）")
class FinanceRiskPremiumFetcher(Fetcher[FinanceRiskPremiumQueryParams, list[FinanceRiskPremiumData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceRiskPremiumQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceRiskPremiumQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceRiskPremiumQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        coverage = SourceCoverage("convexvalue")
        from openbb_finance.models._fmp import payload_rows

        async def fetch() -> list[dict[str, Any]]:
            # Strict here (not cv_rows) so a mixed page reaches read_snapshot, which records the
            # valid answer and the gap once and hands back the valid rows.
            payload = await cv.fetch_fmp("market-risk-premium")
            return payload_rows(payload, "market-risk-premium", strict=True)

        rows = await paging.read_snapshot(fetch, coverage=coverage, scope="market-risk-premium")
        _fail_if_nothing(coverage, rows)
        if query.country:
            needle = query.country.strip().casefold()
            rows = [r for r in rows if str(r.get("country") or "").casefold() == needle]
        rows = sort_rows_standard(rows, FinanceRiskPremiumData, query.sort_by, query.sort_dir)
        record_coverage(kwargs.get("collector"), coverage, rows)
        from openbb_finance.models._directory import slice_directory

        # A snapshot with malformed rows has an unknown total (``complete``), and says so.
        page_rows, meta = slice_directory(rows, offset=query.offset, limit=query.limit, complete=not coverage.gaps)
        meta["truncated"] = coverage.truncated
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(page_rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceRiskPremiumQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceRiskPremiumData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        records = [FinanceRiskPremiumData.model_validate(row) for row in data]
        meta = extraction_metadata(data)
        meta["sort_by"] = query.sort_by
        return AnnotatedResult(result=records, metadata=meta)


async def cv_rows(endpoint: str, collector: SourceCollector | None, **params: Any) -> list[dict[str, Any]]:
    """``_fmp.cv_rows`` with the module's collector bookkeeping (kept as the module-level name used below)."""
    from openbb_finance.models._fmp import cv_rows as _cv_rows

    return await _cv_rows(endpoint, collector, **params)


__all__ = [
    "FinanceIndexConstituentsData",
    "FinanceIndexConstituentsFetcher",
    "FinanceIndexConstituentsQueryParams",
    "FinanceRiskPremiumData",
    "FinanceRiskPremiumFetcher",
    "FinanceRiskPremiumQueryParams",
    "FinanceTreasuryRatesData",
    "FinanceTreasuryRatesFetcher",
    "FinanceTreasuryRatesQueryParams",
    "FinanceYieldCurveData",
    "FinanceYieldCurveFetcher",
    "FinanceYieldCurveQueryParams",
]
