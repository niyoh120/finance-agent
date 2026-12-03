"""Date windows shared by the news and calendar commands.

The library resolves every date default itself so the three entry points
(Python, CLI, ``batch --queries``) send the same upstream boundaries for the
same query. Everything here works on **UTC calendar days**: a publication
instant belongs to exactly one UTC day regardless of the host time zone, and a
window ``[start, end]`` is closed on both ends.

Defaults (``resolve_news_window``):

- both dates given -> that closed window;
- only ``end`` -> the week ending on ``end``;
- only ``start`` -> from ``start`` to the UTC today;
- neither -> the week ending on the UTC today.

Segmentation (``day_segments``) splits a window into chunks of at most
``size`` days so one request never spans more calendar days than the upstream
accepts in a single page range, and a failure can be pinned to the exact
dates it covers.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

#: Default look-back of the news commands when the caller gives no window.
DEFAULT_NEWS_WINDOW_DAYS = 7
#: Forced paging for the multi-request commands. ``limit`` always has a value (the default when
#: omitted) and never exceeds the hard cap, so one call can never pull an unbounded number of
#: upstream rows; page through with ``offset``. Defaults sit well inside one upstream page where
#: the source paginates (FMP news 250/page, Futu 20/page) and the caps bound the worst case.
DEFAULT_NEWS_LIMIT = 100
MAX_NEWS_LIMIT = 500
DEFAULT_CALENDAR_LIMIT = 500
MAX_CALENDAR_LIMIT = 2000
#: Longest calendar span (in days) sent to a paginated FMP endpoint per request.
MAX_SEGMENT_DAYS = 7
#: Largest page index requested from an FMP news endpoint for one window.
FMP_NEWS_MAX_PAGE = 20
#: Upstream page size verified against the live endpoint (2026-11-27): FMP news
#: feeds accept 250 rows per page.
#: Largest page index requested from an FMP calendar endpoint for one segment.
FMP_CALENDAR_MAX_PAGE = 50
#: Largest number of pages pulled from a Futunn ``seqMark`` cursor chain.

UTC = timezone.utc
NEW_YORK = ZoneInfo("America/New_York")


def utc_today(now: datetime | None = None) -> date:
    """The UTC calendar day of *now* (default: the current instant)."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).date()


def to_utc(moment: datetime) -> datetime:
    """Attach UTC to a naive instant; convert an aware one."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def utc_day(moment: datetime | date) -> date:
    """The UTC calendar day of an instant (a date-only value is already a calendar day)."""
    if isinstance(moment, datetime):
        return to_utc(moment).date()
    if isinstance(moment, date):
        return moment
    raise TypeError(f"expected datetime or date, got {type(moment).__name__}")


def new_york_naive_as_utc(text: str) -> datetime | None:
    """Interpret an FMP timestamp as an instant and return UTC.

    An explicit offset (``2026-01-14T23:30:00-05:00``, ``...Z``) is honoured
    as given. Only an offset-free timestamp is read as America/New_York, with
    DST taken from the zone database (a 2026-01-15 09:30 print is UTC 14:30
    while 2026-07-15 09:30 is UTC 13:30).
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        parsed = None
    if parsed is None:
        parsed = parse_naive_datetime(raw)
        if parsed is None:
            return None
    aware = parsed if parsed.tzinfo else parsed.replace(tzinfo=NEW_YORK)
    try:
        return aware.astimezone(UTC)
    except (OverflowError, OSError, ValueError):
        # ``9999-12-31T23:59:59-05:00`` parses but cannot exist in UTC: the same "no valid instant"
        # path as an unparseable print, so the fetcher drops the row and keeps its neighbours.
        return None


def parse_naive_datetime(text: str) -> datetime | None:
    """Parse ``YYYY-MM-DD[ HH:MM[:SS]]`` into a naive datetime, else ``None``."""
    raw = str(text or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def coerce_date(value: object) -> date | None:
    """Coerce a date / ISO string / ``None`` into a date (``None`` passes through)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return utc_day(value)
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def resolve_window(
    start: date | None,
    end: date | None,
    *,
    days: int = DEFAULT_NEWS_WINDOW_DAYS,
    today: date | None = None,
) -> tuple[date, date]:
    """Resolve a closed ``[start, end]`` window from optional bounds.

    An explicit window is returned as given; a missing bound falls back to the
    default look-back ending on the given bound (or on UTC today).
    """
    today = today or utc_today()
    if end is not None and start is not None:
        return start, end
    if end is not None:
        return _shift(end, -(days - 1)), end
    if start is not None:
        return start, max(start, today)
    return _shift(today, -(days - 1)), today


def validate_window(start: date | None, end: date | None) -> None:
    """Reject a reversed window before any upstream request (ValueError -> parameter error)."""
    if start is not None and end is not None and start > end:
        raise ValueError(f"start_date {start.isoformat()} is after end_date {end.isoformat()}")


def resolve_news_window(
    start: date | None, end: date | None, *, today: date | None = None, days: int = DEFAULT_NEWS_WINDOW_DAYS
) -> tuple[date, date]:
    """The news commands' closed UTC-day window: validate, then apply the look-back default.

    ``days`` is the look-back when only ``end`` is given (or nothing): a named
    security defaults to a week; the latest feeds (market / world news, a
    current snapshot upstream) default to ``days=1`` so a lone historical
    ``end_date`` asks for that whole UTC day.
    """
    validate_window(start, end)
    return resolve_window(start, end, days=days, today=today)


def day_start_utc(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def day_end_utc(day: date) -> datetime:
    """The exclusive upper bound of the UTC day after *day*'s last instant."""
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)


def within_days(moment: datetime | date, start: date, end: date) -> bool:
    """True when the instant's UTC day (or the date itself) lies in the closed ``[start, end]`` window."""
    day = utc_day(moment)
    return start <= day <= end


def ny_bounds_covering_utc_days(start: date, end: date) -> tuple[date, date]:
    """America/New_York calendar dates that fully cover the UTC days ``[start, end]``.

    New York is 4–5 hours behind UTC, so the UTC day *start* begins on the
    New York date ``start - 1`` and the UTC day *end* finishes on the New York
    date ``end``. Upstreams that bucket by New York dates must therefore be
    asked for ``[start - 1, end]`` and filtered locally on the UTC instant.
    """
    return _shift(start, -1), end


def _shift(day: date, days: int) -> date:
    """``day + days`` clamped to the representable range (``date.min - 1`` must not raise)."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.min if days < 0 else date.max


def iter_days(start: date, end: date) -> Iterator[date]:
    """Yield every day of the closed window in ascending order.

    Stops at ``end`` without computing the day after it: ``9999-12-31 + 1``
    overflows, and a calendar request may legitimately end on it.
    """
    day = start
    while day <= end:
        yield day
        if day == end:
            return
        day += timedelta(days=1)


def day_segments(start: date, end: date, *, size: int = MAX_SEGMENT_DAYS) -> list[tuple[date, date]]:
    """Split ``[start, end]`` into closed segments of at most *size* days."""
    segments: list[tuple[date, date]] = []
    segment_start = start
    for day in iter_days(start, end):
        if (day - segment_start).days + 1 < size:
            continue
        segments.append((segment_start, day))
        if day == end:
            return segments  # the last representable day closes the last segment; nothing follows
        segment_start = day + timedelta(days=1)
    if segment_start <= end:
        segments.append((segment_start, end))
    return segments


def date_range_key(start: date, end: date) -> str:
    """Stable human-readable label of a date range for coverage reports."""
    return start.isoformat() if start == end else f"{start.isoformat()}..{end.isoformat()}"


def clamp_dates(start: date | None, end: date | None) -> tuple[date | None, date | None]:
    """Order an accidental reversed pair instead of failing (used for tolerant callers)."""
    if start is not None and end is not None and start > end:
        return end, start
    return start, end


def utc_instant(value: Any) -> Any:
    """An ISO stamp / datetime -> aware UTC datetime; an offset-free stamp is read as UTC; anything
    unparseable — including a stamp whose UTC conversion leaves the datetime range
    (``0001-01-01T00:00:00+01:00``) — is ``None`` (a missing instant), never an exception that would
    fail the whole page. ``None`` and non-stamp values pass through as given."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace(" ", "T", 1).replace("Z", "+00:00"))
        except (ValueError, OverflowError, OSError):
            return None
    else:
        return value
    try:
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (OverflowError, OSError):  # the conversion crosses datetime.min / datetime.max
        return None
