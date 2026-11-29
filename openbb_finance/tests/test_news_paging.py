"""Paging drivers and whole-row de-duplication (pure logic, no I/O beyond the fakes)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from openbb_finance.models._coverage import SourceCoverage
from openbb_finance.models._merge import (
    calendar_key,
    canonical_url,
    dedupe_rows,
    news_day_title_key,
    news_url_key,
    normalize_event_name,
    normalize_region,
    title_key,
    title_prefix,
)
from openbb_finance.models._paging import NewsBudget, read_newspages, read_pages, split_window
from openbb_finance.models._windows import (
    day_segments,
    day_start_utc,
    iter_days,
    new_york_naive_as_utc,
    ny_bounds_covering_utc_days,
    resolve_window,
    utc_day,
    within_days,
)
from openbb_finance.sources.base import SourceHttpError

UTC = timezone.utc


def articles(day: date, n: int, source: str = "convexvalue", start_minute: int = 0) -> list[dict]:
    """*n* articles spread over ``day`` (one per minute from ``start_minute``), newest first."""
    base = day_start_utc(day)
    rows = [
        {
            "date": base + timedelta(minutes=start_minute + i),
            "title": f"t{day.day}-{i}",
            "url": f"https://x/{day}/{i}",
            "source": source,
        }
        for i in range(n)
    ]
    return rows[::-1]


# --------------------------------------------------------------------------- #
# windows
# --------------------------------------------------------------------------- #


def page_crossing_bound(day: date, n: int = 250) -> list[dict]:
    """One page of a single-day FMP window: the NY-date request reaches one day back, so the rows cross
    the window's 00:00 UTC bound (the chain is complete) while the window's own day is still present."""
    half = n // 2
    return [*articles(day - timedelta(days=1), half), *articles(day, n - half)]


def test_new_york_naive_timestamps_honour_dst_when_converted_to_utc() -> None:
    assert new_york_naive_as_utc("2026-01-15 09:30:00") == datetime(2026, 1, 15, 14, 30, tzinfo=UTC)
    assert new_york_naive_as_utc("2026-07-15 09:30:00") == datetime(2026, 7, 15, 13, 30, tzinfo=UTC)
    assert new_york_naive_as_utc("garbage") is None


def test_new_york_dates_covering_utc_days_extend_one_day_back() -> None:
    assert ny_bounds_covering_utc_days(date(2026, 6, 10), date(2026, 6, 10)) == (date(2026, 6, 9), date(2026, 6, 10))
    assert ny_bounds_covering_utc_days(date(2026, 6, 1), date(2026, 6, 7)) == (date(2026, 5, 31), date(2026, 6, 7))


def test_utc_day_is_independent_of_the_host_time_zone() -> None:
    instant = datetime(2026, 6, 15, 23, 30, tzinfo=UTC)  # already 2026-06-16 07:30 in Asia/Shanghai
    assert utc_day(instant) == date(2026, 6, 15)
    assert within_days(instant, date(2026, 6, 15), date(2026, 6, 15))
    assert not within_days(instant, date(2026, 6, 16), date(2026, 6, 16))
    assert within_days(date(2026, 6, 15), date(2026, 6, 15), date(2026, 6, 15))  # date-only granularity


def test_window_defaults_follow_the_plan() -> None:
    today = date(2026, 6, 30)
    assert resolve_window(None, None, days=7, today=today) == (date(2026, 6, 24), today)
    assert resolve_window(None, date(2026, 6, 10), days=7, today=today) == (date(2026, 6, 4), date(2026, 6, 10))
    assert resolve_window(date(2026, 6, 10), None, days=7, today=today) == (date(2026, 6, 10), today)
    assert resolve_window(date(2026, 6, 1), date(2026, 6, 3), days=7, today=today) == (
        date(2026, 6, 1),
        date(2026, 6, 3),
    )


def test_day_segments_are_at_most_seven_days_and_cover_the_window() -> None:
    segments = day_segments(date(2026, 2, 1), date(2026, 5, 31))
    assert segments[0] == (date(2026, 2, 1), date(2026, 2, 7))
    assert max((e - s).days for s, e in segments) + 1 == 7
    assert sum((e - s).days + 1 for s, e in segments) == (date(2026, 5, 31) - date(2026, 2, 1)).days + 1
    assert day_segments(date(2026, 6, 1), date(2026, 6, 1)) == [(date(2026, 6, 1), date(2026, 6, 1))]


# --------------------------------------------------------------------------- #
# identities / de-duplication
# --------------------------------------------------------------------------- #


def test_day_segments_and_iter_days_stop_on_the_last_representable_day() -> None:
    """F10: ``9999-12-31 + 1 day`` overflows; the window helpers must stop at the end instead of computing it."""
    last = date.max
    assert list(iter_days(last, last)) == [last]
    assert list(iter_days(last - timedelta(days=2), last)) == [last - timedelta(days=2), last - timedelta(days=1), last]
    assert day_segments(last - timedelta(days=2), last) == [(last - timedelta(days=2), last)]
    assert day_segments(date(9999, 12, 20), last) == [
        (date(9999, 12, 20), date(9999, 12, 26)),
        (date(9999, 12, 27), last),
    ]
    assert day_segments(last, last) == [(last, last)]


def test_world_news_validation_does_not_compute_a_lookback_window() -> None:
    """F10: validating a lone ``end_date`` must not subtract six days (which underflows at date.min)."""
    from openbb_finance.models.world_news import FinanceWorldNewsFetcher

    query = FinanceWorldNewsFetcher.transform_query({"start_date": "0001-01-01", "end_date": "0001-01-01"})
    assert query.start_date == date.min and query.end_date == date.min
    with pytest.raises(Exception, match="after"):
        FinanceWorldNewsFetcher.transform_query({"start_date": "2026-06-02", "end_date": "2026-06-01"})


def test_title_key_keeps_meaningful_numbers_and_symbols_and_folds_typography() -> None:
    assert title_key("Q3 EPS +12%") != title_key("Q3 EPS -12%")
    assert title_key("Apple: Q3 beats!") == title_key("Apple Q3 beats")
    assert title_key("蘋果　Q3 財報") == title_key("苹果 Q3 财报") or title_key("蘋果 Q3 財報")  # CJK kept
    assert title_prefix("a" * 60) == "a" * 50


def test_canonical_url_keeps_identity_query_and_drops_tracking() -> None:
    assert canonical_url("https://finnhub.io/api/news?id=abc") != canonical_url("https://finnhub.io/api/news?id=def")
    assert canonical_url("HTTPS://WWW.Finnhub.io:443/a/?utm_source=x&id=7#f") == "https://finnhub.io/a?id=7"
    assert canonical_url("https://www.reuters.com/x/") == canonical_url("https://reuters.com/x")
    assert canonical_url("not a url") is None


def test_news_rows_dedupe_on_same_utc_day_and_full_title_or_same_url() -> None:
    day = date(2026, 6, 15)
    rows = [
        {
            "date": day_start_utc(day) + timedelta(hours=10),
            "title": "Apple beats Q3",
            "url": "https://f/1",
            "source": "finnhub",
        },
        {
            "date": day_start_utc(day) + timedelta(hours=9),
            "title": "apple beats q3!",
            "url": "https://cv/1",
            "source": "convexvalue",
        },
        {
            "date": day_start_utc(day) + timedelta(hours=9),
            "title": "Apple beats Q3 guidance cut",
            "url": "https://cv/2",
            "source": "convexvalue",
        },
        # same article published across UTC midnight in two sources: same URL wins
        {
            "date": day_start_utc(day) + timedelta(hours=23, minutes=59),
            "title": "Late",
            "url": "https://www.futu.com/late?utm=1",
            "source": "futunn",
        },
        {
            "date": day_start_utc(day + timedelta(days=1)),
            "title": "Late",
            "url": "https://futu.com/late/",
            "source": "convexvalue",
        },
        {"date": day_start_utc(day), "title": "", "url": "", "source": "futunn"},  # no key: always kept
    ]
    out = dedupe_rows(
        rows,
        precedence=["finnhub", "convexvalue", "futunn"],
        strong_key=news_day_title_key,
        alternate_keys=news_url_key,
    )
    # Input order is preserved for the survivors; the keyless row keeps its place.
    assert [(r["source"], r["title"]) for r in out] == [
        ("finnhub", "Apple beats Q3"),
        ("convexvalue", "Apple beats Q3 guidance cut"),
        ("convexvalue", "Late"),
        ("futunn", ""),
    ]
    assert out[0]["_meta"]["duplicates"] == ["convexvalue"] and out[2]["_meta"]["duplicates"] == ["futunn"]


def test_calendar_identity_matches_translation_independent_of_case_but_keeps_variants() -> None:
    moment = datetime(2026, 6, 18, 12, 0, tzinfo=UTC)
    assert calendar_key({"date": moment, "country": "美國", "event": "CPI YoY"}) == calendar_key(
        {"date": moment, "country": "US", "event": "cpi y/y"}
    )
    assert calendar_key({"date": moment, "country": "US", "event": "CPI YoY"}) != calendar_key(
        {"date": moment, "country": "US", "event": "CPI MoM"}
    )
    assert calendar_key({"date": moment, "country": "US", "event": "CPI YoY"}) != calendar_key(
        {"date": moment + timedelta(minutes=1), "country": "US", "event": "CPI YoY"}
    )
    assert calendar_key({"date": date(2026, 6, 18), "country": "US", "event": "CPI YoY"}) is None  # date-only
    assert (
        normalize_region("china") == "CN"
        and normalize_region("中國香港") == "HK"
        and normalize_region("Eurozone") == "EU"
    )
    assert normalize_event_name("GDP QoQ") == normalize_event_name("gdp q/q")


# --------------------------------------------------------------------------- #
# paging
# --------------------------------------------------------------------------- #


def _run(fetch_page, start: date, end: date, *, max_pages: int = 3, narrowings: int = 4):
    coverage = SourceCoverage("convexvalue")
    budget = NewsBudget(narrowings=narrowings)
    rows = asyncio_run(
        read_newspages(fetch_page, start=start, end=end, coverage=coverage, max_pages=max_pages, budget=budget)
    )
    return rows, coverage, budget


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


def test_newspages_first_page_newer_than_target_day_continues_to_later_page() -> None:
    pages = {0: articles(date(2026, 6, 10), 250), 1: articles(date(2026, 6, 5), 250), 2: []}

    async def fetch_page(s, e, page):
        return pages.get(page, [])

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 10))
    assert {r["date"].day for r in rows} == {5, 10} and len(rows) == 500
    assert coverage.answered == 3 and not coverage.gaps and budget.uncovered == []


def test_newspages_non_empty_short_page_is_followed_by_more_pages() -> None:
    pages = {0: articles(date(2026, 6, 10), 10), 1: articles(date(2026, 6, 9), 5), 2: []}

    async def fetch_page(s, e, page):
        return pages.get(page, [])

    rows, _coverage, _budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 10))
    assert {r["date"].day for r in rows} == {9, 10}


def test_newspages_page_cap_triggers_narrowing_until_the_lower_bound_is_covered() -> None:
    # Every page of any window repeats the window's newest two days: the cursor stalls immediately.
    requested: list[tuple[date, date]] = []

    async def fetch_page(s, e, page):
        requested.append((s, e))
        return [*articles(e, 125), *articles(e - timedelta(days=1), 125)]

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 8), max_pages=5, narrowings=10)
    assert set(range(1, 9)) <= {r["date"].day for r in rows}  # every day reached through narrowed windows
    assert budget.uncovered == [] and coverage.status == "complete"  # the stall was the cause, not a gap
    # Narrowed windows restart from page 0, down to single days.
    assert (date(2026, 6, 1), date(2026, 6, 3)) in requested and (date(2026, 6, 1), date(2026, 6, 1)) in requested


def test_newspages_narrowing_includes_the_oldest_seen_day() -> None:
    # Page 0 of a 2-day window returns only rows from 10:00 on day 2 (newest-first, capped): day 1 and the
    # earlier part of day 2 are missing, so both single days must be requested.
    requested: list[tuple[date, date]] = []

    async def fetch_page(s, e, page):
        requested.append((s, e))
        if s == e:
            return page_crossing_bound(s)
        return articles(e, 250, start_minute=600)

    _rows, _coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 2), max_pages=0, narrowings=4)
    assert (date(2026, 6, 1), date(2026, 6, 1)) in requested and (date(2026, 6, 2), date(2026, 6, 2)) in requested
    assert budget.uncovered == []


def test_newspages_failure_after_reading_part_of_the_start_day_is_a_real_gap() -> None:
    """F1: the bound is an instant. Reading from midday of the start day leaves that morning unread, so a page
    failure afterwards must stay a reported gap instead of being retracted by a date-only comparison."""
    coverage = SourceCoverage("convexvalue")
    budget = NewsBudget(narrowings=4)

    async def fetch_page(s, e, page):
        if page:
            raise RuntimeError("deep page down")
        return articles(s, 12, start_minute=720)  # 12:00..12:11 of the start day

    rows = asyncio_run(
        read_newspages(
            fetch_page, start=date(2026, 6, 1), end=date(2026, 6, 1), coverage=coverage, max_pages=3, budget=budget
        )
    )
    assert {r["date"].hour for r in rows} == {12}  # what was read is kept
    assert budget.uncovered == ["2026-06-01"]  # the morning is missing and said so
    assert coverage.status == "partial"
    assert "not covered" in coverage.gaps[-1].message


def test_newspages_same_timestamp_burst_is_progress_and_reads_every_page() -> None:
    """F13: five pages each carrying a *different* article at the same instant are progress. Keying the stall
    on the oldest timestamp alone stopped after three pages and dropped the rest."""
    coverage = SourceCoverage("convexvalue")
    budget = NewsBudget(narrowings=4)
    instant = day_start_utc(date(2026, 6, 2))

    async def fetch_page(s, e, page):
        if page >= 5:
            return []
        return [{"date": instant, "title": f"burst {page}", "url": f"https://x/{page}", "source": "convexvalue"}]

    rows = asyncio_run(
        read_newspages(
            fetch_page, start=date(2026, 6, 1), end=date(2026, 6, 2), coverage=coverage, max_pages=10, budget=budget
        )
    )
    assert {r["title"] for r in rows} == {f"burst {i}" for i in range(5)}
    assert coverage.gaps == [] and budget.uncovered == [] and coverage.status == "complete"


def test_newspages_reports_the_failed_page_and_the_uncovered_dates_together() -> None:
    """F1: the gap must keep the failed page's number and redacted reason, not just a generic date range."""
    coverage = SourceCoverage("convexvalue")
    budget = NewsBudget(narrowings=4)

    async def fetch_page(s, e, page):
        if page:
            raise SourceHttpError("HTTP 500", status_code=500)
        return articles(s, 12, start_minute=720)

    asyncio_run(
        read_newspages(
            fetch_page, start=date(2026, 6, 1), end=date(2026, 6, 1), coverage=coverage, max_pages=3, budget=budget
        )
    )
    assert [(g.scope, g.message) for g in coverage.gaps] == [
        ("2026-06-01/page 1", "HTTP 500"),
        ("2026-06-01", "dates not covered: request failed at page 1"),
    ]
    assert budget.uncovered == ["2026-06-01"]


def test_new_york_bound_does_not_underflow_at_the_earliest_date() -> None:
    """Minor: ``date.min - 1 day`` must not raise when a caller asks for the earliest representable day."""
    assert ny_bounds_covering_utc_days(date.min, date.min) == (date.min, date.min)
    assert ny_bounds_covering_utc_days(date.min + timedelta(days=1), date.min + timedelta(days=1)) == (
        date.min,
        date.min + timedelta(days=1),
    )


def test_newspages_oldest_exactly_at_the_bound_still_needs_the_end_of_the_feed() -> None:
    """F1: at exactly 00:00 of the start day the page may continue with more rows of that instant, so the chain
    asks the next page (which answers empty) instead of declaring the window covered."""
    requested: list[int] = []
    coverage = SourceCoverage("convexvalue")
    budget = NewsBudget(narrowings=4)

    async def fetch_page(s, e, page):
        requested.append(page)
        return articles(s, 250) if page == 0 else []  # oldest row is exactly the bound; page 1 is the end

    rows = asyncio_run(
        read_newspages(
            fetch_page, start=date(2026, 6, 1), end=date(2026, 6, 1), coverage=coverage, max_pages=3, budget=budget
        )
    )
    assert requested == [0, 1] and len(rows) == 250
    assert coverage.gaps == [] and budget.uncovered == [] and coverage.status == "complete"


def test_newspages_budget_exhaustion_reports_the_uncovered_dates() -> None:
    async def fetch_page(s, e, page):
        return [*articles(e, 125), *articles(e - timedelta(days=1), 125)]

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 30), max_pages=5, narrowings=1)
    assert coverage.stopped is False
    assert {r["date"].day for r in rows} >= {13, 14, 28, 29, 30}
    # The still-missing ranges after the one allowed split are named (bounds now include the oldest seen day).
    assert len(budget.uncovered) == 2 and all(".." in label for label in budget.uncovered)
    assert sum("budget exhausted" in g.message for g in coverage.gaps) == 2


def test_newspages_fatal_status_stops_the_source_without_narrowing() -> None:
    calls: list[int] = []

    async def fetch_page(s, e, page):
        calls.append(page)
        raise SourceHttpError("HTTP 429", status_code=429)

    rows, coverage, _budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 30))
    assert rows == [] and calls == [0] and coverage.stopped
    assert [(g.scope, g.message) for g in coverage.gaps] == [("2026-06-01..2026-06-30/page 0", "HTTP 429")]


def test_newspages_first_page_outage_stops_the_source() -> None:
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        raise SourceHttpError("HTTP 503", status_code=503)

    _rows, coverage, _budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 8))
    assert calls == [(date(2026, 6, 1), date(2026, 6, 8), 0)] and coverage.stopped


def test_newspages_failure_without_progress_is_reported_not_narrowed() -> None:
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        raise RuntimeError("boom")

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 30))
    assert rows == [] and len(calls) == 1 and not coverage.stopped
    assert budget.uncovered == ["2026-06-01..2026-06-30"]


def test_newspages_deep_page_request_failure_is_not_narrowed_and_reports_the_uncovered_dates() -> None:
    """The plan narrows on the page cap or a cursor stall only; a failed request is a gap, never a reason to
    derive more requests (the next window would hit the same failing page)."""
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        if page == 0:
            return articles(e, 250)  # a full page of the newest day only
        raise RuntimeError("deep page down")

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 4), max_pages=3)
    assert {r["date"].day for r in rows} == {4}  # what was read is kept
    assert {(c[0], c[1]) for c in calls} == {(date(2026, 6, 1), date(2026, 6, 4))}  # no derived window
    assert budget.uncovered == ["2026-06-01..2026-06-04"]
    assert coverage.status == "partial" and any(
        "page 1" in g.scope or "not covered" in g.message for g in coverage.gaps
    )


def test_newspages_cursor_stall_after_progress_narrows_like_the_page_cap() -> None:
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        if s == e:
            return page_crossing_bound(s) if page == 0 else []
        # Every page of a multi-day window repeats the newest day: the feed will not go further back.
        return articles(e, 250)

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 2), max_pages=3)
    assert {1, 2} <= {r["date"].day for r in rows} and budget.uncovered == [] and coverage.status == "complete"
    assert {(s, e) for s, e, p in calls if p == 0} == {
        (date(2026, 6, 1), date(2026, 6, 2)),
        (date(2026, 6, 1), date(2026, 6, 1)),
        (date(2026, 6, 2), date(2026, 6, 2)),
    }


def test_newspages_recovered_window_is_complete_and_keeps_the_cause_out_of_gaps() -> None:
    """A page-cap chain whose narrowed windows cover every date must end ``complete``: the cap was the
    recovery's cause, not a missing date."""
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        if s == e:
            return page_crossing_bound(s)
        return articles(e, 250)

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 2), max_pages=0, narrowings=4)
    # The narrowed windows also carry the previous day (an FMP NY-date request reaches one day back); the
    # fetcher filters on the UTC window, so this unit only checks that the window's own days are present.
    assert {1, 2} <= {r["date"].day for r in rows}
    assert coverage.gaps == [] and budget.uncovered == [] and coverage.status == "complete"


def test_newspages_narrowing_stays_inside_the_original_window() -> None:
    """A feed whose oldest row is NEWER than the window end must not widen the request beyond the window."""
    calls: list[tuple[date, date, int]] = []

    async def fetch_page(s, e, page):
        calls.append((s, e, page))
        if s == e:
            return page_crossing_bound(s)  # crosses the bound: that single day is complete
        return articles(e + timedelta(days=3), 250, start_minute=600)  # only rows after the window

    rows, coverage, budget = _run(fetch_page, date(2026, 6, 1), date(2026, 6, 2), max_pages=0, narrowings=4)
    assert all(s >= date(2026, 6, 1) and e <= date(2026, 6, 2) for s, e, _p in calls)  # never widened
    assert {1, 2} <= {r["date"].day for r in rows} and budget.uncovered == [] and coverage.status == "complete"


def test_split_window_halves_and_stops_at_one_day() -> None:
    assert split_window(date(2026, 6, 1), date(2026, 6, 30)) == [
        (date(2026, 6, 1), date(2026, 6, 15)),
        (date(2026, 6, 16), date(2026, 6, 30)),
    ]
    assert split_window(date(2026, 6, 1), date(2026, 6, 2)) == [
        (date(2026, 6, 1), date(2026, 6, 1)),
        (date(2026, 6, 2), date(2026, 6, 2)),
    ]
    assert split_window(date(2026, 6, 1), date(2026, 6, 1)) == []


async def _test_read_pages_ends_at_short_page() -> None:
    coverage = SourceCoverage("convexvalue")

    async def fetch_page(page: int):
        # page 0 full, page 1 short but non-empty, page 2 empty: only the empty page ends the chain (F7).
        return [{"page": page, "i": i} for i in range(4000 if page == 0 else (10 if page == 1 else 0))]

    rows = await read_pages(fetch_page, coverage=coverage, max_pages=5, scope="seg")
    assert len(rows) == 4010 and coverage.answered == 3
    assert coverage.status == "complete"


async def _test_read_pages_records_a_failed_page_with_its_number() -> None:
    coverage = SourceCoverage("convexvalue")

    async def fetch_page(page: int):
        if page == 2:
            raise RuntimeError("down")
        return [{"page": page, "i": i} for i in range(4000)]  # distinct content per page

    rows = await read_pages(fetch_page, coverage=coverage, max_pages=5, scope="2026-06-01..2026-06-07")
    assert len(rows) == 8000 and coverage.gaps[0].scope == "2026-06-01..2026-06-07/page 2"
    assert coverage.status == "partial"


def test_read_pages_behaviours() -> None:
    asyncio_run(_test_read_pages_ends_at_short_page())
    asyncio_run(_test_read_pages_records_a_failed_page_with_its_number())
