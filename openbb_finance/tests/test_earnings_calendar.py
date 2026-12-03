"""Earnings calendar by listing market: routing, US listing identification, paging, sorting, coverage."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

import openbb_finance.models._routed as routed
import pytest
from openbb_finance.config import SourceConfig
from openbb_finance.models.earnings_calendar import (
    MAX_EARNINGS_LIMIT,
    FinanceEarningsCalendarFetcher,
    resolve_earnings_window,
)
from openbb_finance.sources.base import SourceHttpError
from openbb_finance.sources.futunn import FutunnSource
from openbb_finance.sources.us_listings import (
    ListingResolver,
    parse_exchange_directory,
    standard_symbol_key,
    to_fmp_symbol,
    to_library_symbol,
)

from openbb_finance import ParameterValidationError, QueryError, api

pytestmark = pytest.mark.anyio

EXCHANGES = [
    {"exchange": "NASDAQ", "countryCode": "US", "symbolSuffix": "N/A"},
    {"exchange": "NYSE", "countryCode": "US", "symbolSuffix": "N/A"},
    {"exchange": "OTC", "countryCode": "US", "symbolSuffix": "N/A"},
    {"exchange": "LSE", "countryCode": "GB", "symbolSuffix": ".L"},
    {"exchange": "HKSE", "countryCode": "HK", "symbolSuffix": ".HK"},
    {"exchange": "STU", "countryCode": "DE", "symbolSuffix": ".SG"},
    {"exchange": "NEO", "countryCode": "CA", "symbolSuffix": ".NE"},
    {"exchange": "VIE", "countryCode": "AT", "symbolSuffix": ".VI"},
]


def fmp_row(symbol: str, day: date, **extra) -> dict:
    row = {
        "report_date": day.isoformat(),
        "symbol": symbol,
        "eps_actual": None,
        "eps_estimated": 1.5,
        "eps_consensus": 1.5,
        "revenue_actual": None,
        "revenue_estimated": 1000,
        "last_updated": "2026-11-26",
        "source": "convexvalue",
        **extra,
    }
    row["eps_consensus"] = row["eps_estimated"]
    return row


class FakeCV:
    """ConvexValue earnings calendar: every page of every segment; rows keyed by (segment start)."""

    name = "convexvalue"
    enabled = True

    def __init__(
        self,
        rows_by_day: dict[date, list[dict]],
        *,
        fail_segment: tuple[date, date] | None = None,
        status: int | None = 429,
    ) -> None:
        self.rows_by_day = rows_by_day
        self.fail_segment = fail_segment
        self.status = status
        self.calls: list[tuple[date, date, int]] = []
        self.profile_calls: list[str] = []
        self.directory_calls = 0

    async def fetch_earnings_calendar_page(self, *, start: date, end: date, page: int):
        self.calls.append((start, end, page))
        if self.fail_segment and (start, end) == self.fail_segment:
            raise SourceHttpError(f"HTTP {self.status}", status_code=self.status)
        if page:
            return []
        return [row for day, rows in self.rows_by_day.items() if start <= day <= end for row in rows]

    async def fetch_available_exchanges(self):
        self.directory_calls += 1
        return EXCHANGES

    async def fetch_profile(self, symbol: str):
        self.profile_calls.append(symbol)
        # A separated code the directory cannot settle (class shares included): the venue decides.
        return {"exchange": "NYSE"} if symbol in ("BRK-B", "BRK-A", "BRK.B", "BRK.A") else {"exchange": "STU"}


class FakeFutu(FutunnSource):
    """Futu earnings through the real adapter: only the HTTP page is replaced."""

    def __init__(self, rows: list[dict], *, fail_pages: set[int] | None = None, repeat_pages: bool = False) -> None:
        super().__init__(SourceConfig(name="futunn", enabled=True))
        self.rows = rows
        self.fail_pages = fail_pages or set()
        self.repeat_pages = repeat_pages
        self.pages = 0
        self.market_lists: list[str] = []

    async def calendar_page(self, params, seq_mark):
        self.market_lists.append(dict(params)["marketList"])
        self.pages += 1
        if (self.pages - 1) in self.fail_pages:
            raise SourceHttpError("HTTP 503", status_code=503)
        # Every page carries the same rows under the HK group date; a healthy chain ends after page 0.
        has_more = 1 if (self.repeat_pages and self.pages == 1) else 0
        return {
            "list": {"2026/11/20": [{"itemType": 1001, "itemData": r} for r in self.rows]},
            "seqMark": f"p{self.pages}",
            "hasMore": has_more,
            "total": str(len(self.rows)),
        }


class Reg:
    def __init__(self, *sources: object) -> None:
        self.sources = {s.name: s for s in sources}  # type: ignore[attr-defined]

    def ordered_by_names(self, names: list[str]) -> list:
        return [self.sources[n] for n in names if n in self.sources]

    def get(self, name: str):
        return self.sources.get(name)


def use(monkeypatch: pytest.MonkeyPatch, *sources: object) -> None:
    monkeypatch.setattr(routed, "build_default_registry", lambda: Reg(*sources))


# --------------------------------------------------------------------------- #
# US listing rules
# --------------------------------------------------------------------------- #


def test_us_listing_rules_from_symbol_directory_and_profile() -> None:
    directory = parse_exchange_directory(EXCHANGES)
    resolver = ListingResolver(directory=directory)

    assert to_fmp_symbol("brk.b") == "BRK-B" and to_library_symbol("BRK-B") == "BRK.B"
    assert to_library_symbol("BRK-A") == "BRK.A"
    # bare = US by FMP's convention; foreign suffix = foreign; class shares and unknown dotted
    # suffixes are decided by ``profile.exchange`` at runtime (plan: confirm the venue).
    assert resolver.classify("AAPL") == "us"
    assert resolver.classify("BRK-B") == "unknown"
    assert resolver.classify("BRK.A") == "unknown"
    assert resolver.classify("GRG.L") == "foreign"
    assert resolver.classify("0700.HK") == "foreign"
    assert resolver.classify("BRK.NE") == "foreign"
    assert resolver.classify("XYZ.ABC") == "unknown"
    assert standard_symbol_key("BRK.B") > standard_symbol_key("ZZZ")  # bare tickers first


async def test_us_listing_unknown_suffix_resolves_through_profile_exchange() -> None:
    directory = parse_exchange_directory(EXCHANGES)

    async def profile(symbol: str):
        return {"exchange": "NYSE"} if symbol == "ABC.US" else {"exchange": "STU"}

    resolver = ListingResolver(directory=directory, profile_lookup=profile)
    assert await resolver.is_us_listing("ABC.US") is True
    assert await resolver.is_us_listing("XYZ.SG") is False  # in the directory as a German suffix
    assert await resolver.is_us_listing("XYZ.QA") is False  # unknown to the directory, listed in Stuttgart

    # A failed lookup leaves the symbol unconfirmed: never emitted as US.
    async def broken(symbol: str):
        raise RuntimeError("profile down")

    assert await ListingResolver(directory=directory, profile_lookup=broken).is_us_listing("ABC.US") is False


# --------------------------------------------------------------------------- #
# Parameter validation and defaults
# --------------------------------------------------------------------------- #


def test_earnings_defaults_and_parameter_errors() -> None:
    today = date(2026, 11, 28)
    assert resolve_earnings_window(None, None, today=today) == (today, today)
    assert resolve_earnings_window(None, date(2026, 11, 20), today=today) == (date(2026, 11, 20), date(2026, 11, 20))
    assert resolve_earnings_window(date(2026, 11, 20), None, today=today) == (date(2026, 11, 20), date(2026, 11, 20))
    assert resolve_earnings_window(date(2026, 11, 1), date(2026, 11, 3), today=today) == (
        date(2026, 11, 1),
        date(2026, 11, 3),
    )
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.earnings-calendar", market="jp")
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.earnings-calendar", start_date="2026-11-05", end_date="2026-11-01")
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.earnings-calendar", limit=0)
    with pytest.raises(ParameterValidationError):
        api.fetch("equity.earnings-calendar", sort_by="name")


# --------------------------------------------------------------------------- #
# US route
# --------------------------------------------------------------------------- #


async def test_us_earnings_filters_by_listing_venue_keeps_adr_and_maps_class_shares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 11, 20)
    cv = FakeCV(
        {
            day: [
                fmp_row("AAPL", day),
                fmp_row("GRG.L", day),  # LSE
                fmp_row("0700.HK", day),  # HKSE
                fmp_row("BABA", day),  # NYSE-listed ADR
                fmp_row("BRK-B", day),  # US class share in FMP notation
                fmp_row("BRK.NE", day),  # Canadian listing of the same company
                fmp_row("9PR.SG", day),
            ]
        }
    )
    use(monkeypatch, cv)

    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    rows = result.to_dicts()
    assert [(r["symbol"], r["market"], r["source"]) for r in rows] == [
        ("AAPL", "us", "convexvalue"),
        ("BABA", "us", "convexvalue"),
        ("BRK.B", "us", "convexvalue"),
    ]
    assert rows[0]["eps_estimated"] == 1.5 and rows[0]["eps_actual"] is None and rows[0]["revenue_estimated"] == 1000


async def test_us_earnings_repeated_page_ends_the_chain_with_a_gap_not_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer's probe: earnings page 1 repeats page 0 (the target is on page 2). A repeat is a verified end for
    the non-paginating macro endpoint, but for earnings it hides data: the chain stops and the dates are reported."""
    day = date(2026, 11, 20)

    class Repeating(FakeCV):
        async def fetch_earnings_calendar_page(self, *, start, end, page):
            self.calls.append((start, end, page))
            if page == 0:
                return [fmp_row(f"S{i:03d}", day) for i in range(4000)]
            if page == 1:
                return [fmp_row(f"S{i:03d}", day) for i in range(4000)]  # identical repeat
            return [fmp_row("AMZN", day)]

    cv = Repeating({day: []})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="AMZN",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == []  # AMZN was behind the repeat: not fetched, and said so
    assert result.metadata["coverage"][0]["status"] == "partial"
    assert any("repeat" in g["message"] or "identical" in g["message"] for g in result.metadata["coverage"][0]["gaps"])


async def test_us_earnings_malformed_report_date_drops_that_row_only(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)
    rows = [
        fmp_row("AAPL", day),
        fmp_row("BAD1", day, report_date="2026-13-45"),
        fmp_row("BAD2", day, report_date=None),
    ]
    cv = FakeCV({day: [*rows]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["AAPL"]  # never a QUERY_ERROR for one bad row
    gaps = result.metadata["coverage"][0]["gaps"]
    assert len(gaps) == 1 and "2 row(s)" in gaps[0]["message"] and gaps[0]["scope"].endswith("malformed rows")


async def test_us_earnings_profile_lookups_run_once_per_distinct_code_and_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 12-day window carries thousands of separated codes but only the ones the directory cannot
    settle need ``profile.exchange`` — each looked up once, concurrently (bounded), never serially."""
    day = date(2026, 11, 20)

    class Concurrent(FakeCV):
        def __init__(self, *a, **k) -> None:
            super().__init__(*a, **k)
            self.in_flight = 0
            self.max_in_flight = 0

        async def fetch_profile(self, symbol: str):
            self.profile_calls.append(symbol)
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                await asyncio.sleep(0.01)
                return {"exchange": "NYSE"} if symbol.startswith("BRK") else {"exchange": "STU"}
            finally:
                self.in_flight -= 1

    rows = [
        fmp_row("BRK-B", day),
        fmp_row("BRK-B", day),
        fmp_row("AAPL", day),
        fmp_row("GRG.L", day),
        fmp_row("000001.SZ", day),
    ]
    rows += [fmp_row(f"XYZ.{c}", day) for c in "ABCDEFGHIJKLMNOP"]  # 16 unknown dotted codes
    cv = Concurrent({day: rows})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert sorted(r.symbol for r in result.records) == ["AAPL", "BRK.B"]  # the duplicate BRK-B row folds in _dedupe
    lookups = sorted(cv.profile_calls)
    assert len(lookups) == 17 and len(set(lookups)) == 17  # BRK-B once + the 16 unknown codes; AAPL/GRG.L/.SZ never
    assert cv.max_in_flight > 1  # they overlapped
    assert cv.max_in_flight <= 6  # and stayed within the bound


async def test_us_earnings_class_share_whose_profile_points_abroad_is_excluded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer's probe: ``BRK-B`` is confirmed at runtime; a profile that names a foreign venue excludes it."""
    day = date(2026, 11, 20)

    class Abroad(FakeCV):
        async def fetch_profile(self, symbol: str):
            self.profile_calls.append(symbol)
            return {"exchange": "STU"}

    cv = Abroad({day: [fmp_row("BRK-B", day), fmp_row("AAPL", day)]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["AAPL"]
    assert cv.profile_calls == ["BRK-B"]  # the venue was asked, once


async def test_us_earnings_non_numeric_cell_is_null_and_keeps_the_query_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviewer's probe: one ``epsActual="N/A"`` on page 1 turned the whole command into a QueryError and lost
    page 0's AMZN. A non-numeric cell reads as missing (plan: optional fields are null)."""
    day = date(2026, 11, 20)

    class NaCell(FakeCV):
        async def fetch_earnings_calendar_page(self, *, start, end, page):
            self.calls.append((start, end, page))
            if page == 0:
                return [fmp_row("AMZN", day, eps_actual=1.95)]
            if page == 1:
                return [fmp_row("ODD", day, eps_actual="N/A", revenue_actual="N/A", eps_estimated="")]
            return []

    cv = NaCell({day: []})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    by_symbol = {r.symbol: r for r in result.records}
    assert by_symbol["AMZN"].eps_actual == 1.95
    assert (
        by_symbol["ODD"].eps_actual is None
        and by_symbol["ODD"].revenue_actual is None
        and by_symbol["ODD"].eps_estimated is None
    )
    assert result.metadata == {"page": result.metadata["page"]}  # only the paging block


def test_cv_rows_that_are_all_non_objects_are_a_failed_page() -> None:
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows, ConvexValuePayloadError, _rows

    with pytest.raises(ConvexValuePayloadError, match="non-object"):
        _rows([42], "economic-calendar")
    assert _rows([], "economic-calendar") == []  # a valid empty page
    # A mixed page keeps its valid rows and raises carrying them, so the driver reports the bad ones
    # (``date`` is an identifying field of the calendar, so the dictionary is a valid row).
    with pytest.raises(ConvexValueMixedRows) as excinfo:
        _rows([{"date": "2026-01-15", "event": "CPI"}, 5], "economic-calendar")
    assert excinfo.value.rows == [{"date": "2026-01-15", "event": "CPI"}] and excinfo.value.bad == 1


async def test_us_earnings_upstream_dotted_class_spelling_selects_and_outputs_the_shared_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 11, 20)
    cv = FakeCV(
        {day: [fmp_row("BRK.B", day), fmp_row("AAPL", day)]}
    )  # upstream spells the class share like the library
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="BRK.B",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.report_date) for r in result.records] == [("BRK.B", day)]  # venue confirmed, then selected
    assert cv.profile_calls == ["BRK.B"]


async def test_us_earnings_row_without_a_code_is_never_a_us_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)
    cv = FakeCV({day: [fmp_row("", day), fmp_row("AAPL", day)]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["AAPL"]


class OffsetPagedFutu(FutunnSource):
    """Futu earnings with the live offset cursor (``YYYYMMDD-<offset>``, 20 rows a page, ``total`` declared).

    The window is given as ``{day: [itemData, ...]}``; ``fail_offsets`` names offsets whose page raises."""

    def __init__(
        self, by_day: dict[date, list[dict]], *, fail_offsets: set[int] | None = None, truncate_total: int | None = None
    ) -> None:
        super().__init__(SourceConfig(name="futunn", enabled=True))
        self.by_day = by_day
        self.fail_offsets = fail_offsets or set()
        self.truncate_total = truncate_total
        self.offsets: list[int | None] = []
        self.windows: list[tuple[str, str]] = []

    def _flat(self, start: str, end: str) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        for day, items in sorted(self.by_day.items()):
            label = day.strftime("%Y/%m/%d")
            if start <= label <= end:
                out.extend((label, item) for item in items)
        return out

    async def calendar_page(self, params, seq_mark):
        p = dict(params)
        self.windows.append((p["startTime"], p["endTime"]))
        rows = self._flat(p["startTime"], p["endTime"])
        total = len(rows) if self.truncate_total is None else min(self.truncate_total, len(rows))
        offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
        self.offsets.append(offset)
        if offset in self.fail_offsets:
            raise SourceHttpError("HTTP 503", status_code=503)
        page = rows[offset : offset + 20]
        day = p["startTime"].replace("/", "")
        more = offset + 20 < total
        groups: dict[str, list[dict]] = {}
        for label, item in page:  # several rows share a date: group them like the live payload does
            groups.setdefault(label, []).append({"itemType": 1001, "itemData": item})
        return {
            "list": groups,
            "seqMark": f"{day}-{offset + 20}",
            "hasMore": 1 if more else 0,
            "total": str(total),
        }


def _cn_items(day: date, n: int, *, prefix: str = "60") -> list[dict]:
    return [{"stockCode": f"{prefix}{i:04d}", "stockMarket": "SZ", "stockName": f"Co {i}"} for i in range(n)]


async def test_futu_offset_cursor_pages_are_read_concurrently_and_completely(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live endpoint fixes 20 rows a page and uses ``YYYYMMDD-<offset>`` cursors: after page 0 the
    remaining offsets are known and read in parallel. 1183 rows are two pages of the API (cap 1000)."""
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 1183)})
    use(monkeypatch, futu)
    first = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(first.records) == 1000 and first.metadata["page"] == {
        "offset": 0,
        "limit": 1000,
        "returned": 1000,
        "total": 1183,
        "has_more": True,
    }
    second = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
        offset=1000,
    )
    assert len(second.records) == 183 and second.metadata["page"]["has_more"] is False
    symbols = [r.symbol for r in [*first.records, *second.records]]
    assert len(set(symbols)) == 1183  # the two pages tile the window exactly once
    # page 0 first, then every 20-row offset up to total, each requested exactly once per API page
    # Both API pages read the whole day (offsets 20..1180): the request budget, not the row count, bounds a segment.
    assert futu.offsets[0] == 0 and max(o for o in futu.offsets if o is not None) == 1180
    assert sorted(set(futu.offsets)) == sorted(set(range(0, 1183, 20)) | {1180})


async def test_futu_offset_page_failure_keeps_the_other_pages_and_reports_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 600)}, fail_offsets={40, 200})
    use(monkeypatch, futu)
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(result.records) == 600 - 40  # two failed pages of 20 rows: the other 560 rows survive
    coverage = result.metadata["coverage"][0]
    assert coverage["status"] == "partial"
    assert any(g["scope"].endswith("/page 2") for g in coverage["gaps"])  # offset 40 is the 2nd page after page 0
    assert [e["message"] for e in result.metadata["source_errors"]] == ["HTTP 503"]
    # A failed page means rows are missing: the total is unknown and one more page is possible.
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True


async def test_futu_window_over_a_week_is_read_in_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live: the earnings endpoint silently truncates a window longer than about a week (whole October
    answered total=29). The window is split into <=7-day segments, each paged on its own."""
    days = [date(2026, 10, 1) + timedelta(days=i) for i in range(31)]
    by_day = {d: _cn_items(d, 5, prefix=f"{d.day:02d}") for d in days}
    futu = OffsetPagedFutu(by_day)
    use(monkeypatch, futu)
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date="2026-10-01",
        end_date="2026-10-31",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(result.records) == 31 * 5
    assert result.metadata == {"page": {"offset": 0, "limit": 1000, "returned": 155, "total": 155, "has_more": False}}
    # one request per segment (<=7 days each), every segment's page 0
    first_pages = [w for w, off in zip(futu.windows, futu.offsets, strict=True) if off == 0]
    assert len(first_pages) == 5 and all(first_pages[0][0] == "2026/10/01" for _ in [0])
    assert futu.windows[0] == ("2026/10/01", "2026/10/07") and futu.windows[7 * 0 + 0][1] == "2026/10/07"


async def test_futu_earnings_row_without_a_code_is_dropped_with_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: a row without ``stockCode`` used to fail the required ``symbol`` field and lose the whole page."""
    day = date(2026, 11, 20)
    futu = FakeFutu(
        [
            {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent"},
            {"stockCode": "", "stockMarket": "HK", "stockName": "no code"},
            {"stockCode": "00005", "stockMarket": "HK", "stockName": "HSBC"},
        ]
    )
    use(monkeypatch, futu)
    result = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["00005.HK", "00700.HK"]  # same report date: symbol ascending
    gaps = result.metadata["coverage"][0]["gaps"]
    assert len(gaps) == 1 and "1 malformed item(s)" in gaps[0]["message"]


async def test_futu_earnings_mixed_page_labels_rows_by_their_own_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: an HK query can answer SZ rows; each row carries its own venue, and the other market's rows
    are left to that market's query instead of being output as HK."""
    day = date(2026, 11, 20)
    futu = FakeFutu(
        [
            {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent"},
            {"stockCode": "000001", "stockMarket": "SZ", "stockName": "PAOC"},
        ]
    )
    use(monkeypatch, futu)
    hk = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.market) for r in hk.records] == [("00700.HK", "hk")]
    cn = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.market) for r in cn.records] == [("000001.XSHE", "cn")]


async def test_futu_earnings_unconfirmed_listing_is_dropped_and_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: a row whose ``stockMarket`` is missing or unrecognised must never be labelled with the requested
    market; it is dropped and counted."""
    day = date(2026, 11, 20)
    futu = FakeFutu(
        [
            {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent"},
            {"stockCode": "AAPL", "stockMarket": "US", "stockName": "Apple"},
            {"stockCode": "00005", "stockName": "no venue"},
        ]
    )
    use(monkeypatch, futu)
    result = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.market) for r in result.records] == [("00700.HK", "hk")]
    gaps = result.metadata["coverage"][0]["gaps"]
    assert len(gaps) == 1 and "2 malformed item(s)" in gaps[0]["message"]


async def test_finnhub_object_url_does_not_fail_the_command() -> None:
    """F12: an object in a text cell reads as missing (empty url), never a validation crash."""
    from openbb_finance.sources.finnhub import _normalize_news

    row = _normalize_news({"datetime": 1764220800, "headline": {"x": 1}, "url": {"y": 2}, "source": ["wire"]})
    assert row["title"] == "" and row["url"] == "" and row["publisher"] is None


async def test_futu_earnings_adapter_method_filters_other_venues_and_suffixes_by_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4: the adapter's own ``fetch_earnings_calendar`` applies the same venue rule as the routed fetcher, and
    the mainland suffix follows the upstream ``stockMarket`` (SH -> XSHG, SZ -> XSHE), not the code prefix."""
    from datetime import date as date_type

    from openbb_finance.sources.futunn import _normalize_earnings

    same_code_sh = _normalize_earnings(
        {"itemData": {"stockCode": "000001", "stockMarket": "SH", "stockName": "a"}}, market="cn"
    )
    same_code_sz = _normalize_earnings(
        {"itemData": {"stockCode": "000001", "stockMarket": "SZ", "stockName": "b"}}, market="cn"
    )
    assert (same_code_sh["symbol"], same_code_sz["symbol"]) == ("000001.XSHG", "000001.XSHE")

    day = date_type(2026, 11, 20)
    futu = FakeFutu(
        [
            {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent"},
            {"stockCode": "AAPL", "stockMarket": "US", "stockName": "Apple"},
        ]
    )
    rows = await futu.fetch_earnings_calendar(day, day, market="hk")
    assert [(r["symbol"], r["market"]) for r in rows] == [("00700.HK", "hk")]


async def test_us_earnings_symbol_selection_does_not_look_up_unrelated_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    """F5: a 429 on an unrelated code's profile must not stop the source and hide the requested one."""
    day = date(2026, 11, 20)

    class Unrelated429(FakeCV):
        async def fetch_profile(self, symbol: str):
            self.profile_calls.append(symbol)
            raise SourceHttpError(f"HTTP 429 for {symbol}", status_code=429)

    cv = Unrelated429({day: [fmp_row("OTHER-X", day), fmp_row("BRK-B", day)]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="BRK.B",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert cv.profile_calls == ["BRK-B"]  # the unrelated code was never asked
    assert [r.symbol for r in result.records] == []  # the requested code's own lookup failed, and said so
    assert any("profile/BRK-B" == g["scope"] for g in result.metadata["coverage"][0]["gaps"])


async def test_earnings_default_page_reads_only_the_date_segments_it_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forced paging: a page of ``limit`` rows (default 200) only needs the first date segments in sort
    order; the remaining segments are never requested and the skipped ranges are reported."""
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(28)]  # 4 segments of 7 days
    cv = FakeCV({d: [fmp_row(f"S{i:03d}", d) for i in range(100)] for d in days})  # 700 rows / segment
    use(monkeypatch, cv)
    result = api.fetch("equity.earnings-calendar", market="us", start_date="2026-06-01", end_date="2026-06-28")
    assert len(result.records) == 200  # the default page
    page = result.metadata["page"]
    assert page == {"offset": 0, "limit": 200, "returned": 200, "total": None, "has_more": True}
    segments_hit = {(c[0], c[1]) for c in cv.calls}
    assert segments_hit == {(date(2026, 6, 1), date(2026, 6, 7))}  # 700 rows from the first segment cover it
    skipped = [g["scope"] for g in result.metadata["coverage"][0]["gaps"] if "paging" in g["message"]]
    assert skipped == ["2026-06-08..2026-06-28"]  # one closed interval, never one gap per segment
    # desc reads the newest segment first and the window is the newest 200 rows
    cv.calls.clear()
    result = api.fetch(
        "equity.earnings-calendar", market="us", start_date="2026-06-01", end_date="2026-06-28", sort_dir="desc"
    )
    assert {(c[0], c[1]) for c in cv.calls} == {(date(2026, 6, 22), date(2026, 6, 28))}
    assert max(r.report_date for r in result.records) == date(2026, 6, 28)


async def test_earnings_offset_pages_through_without_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)
    cv = FakeCV({day: [fmp_row(f"S{i:03d}", day) for i in range(450)]})
    use(monkeypatch, cv)
    seen: list[str] = []
    offset = 0
    while True:
        result = api.fetch(
            "equity.earnings-calendar",
            market="us",
            start_date=day.isoformat(),
            end_date=day.isoformat(),
            limit=200,
            offset=offset,
        )
        seen.extend(r.symbol for r in result.records)
        if not result.metadata["page"]["has_more"]:
            break
        offset += 200
    assert len(seen) == 450 and len(set(seen)) == 450  # every row exactly once across the pages


async def test_earnings_limit_is_forced_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """``limit`` cannot be lifted: omitted -> default, None -> default, above the cap -> parameter error."""
    day = date(2026, 11, 20)
    cv = FakeCV({day: [fmp_row("AAPL", day)]})
    use(monkeypatch, cv)
    assert (
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat()
        ).metadata["page"]["limit"]
        == 200
    )
    assert (
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), limit=None
        ).metadata["page"]["limit"]
        == 200
    )
    with pytest.raises(ParameterValidationError):
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), limit=1001
        )
    with pytest.raises(ParameterValidationError):
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), limit=True
        )
    with pytest.raises(ParameterValidationError):
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), offset=-1
        )
    with pytest.raises(ParameterValidationError):
        api.fetch(
            "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), offset=True
        )


async def test_us_earnings_short_non_empty_page_is_followed_to_the_empty_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """FMP has no fixed page size: 145 rows on page 0 is not the end when page 1 holds the target."""
    day = date(2026, 11, 20)

    class Paged(FakeCV):
        async def fetch_earnings_calendar_page(self, *, start, end, page):
            self.calls.append((start, end, page))
            if page == 0:
                return [fmp_row(f"S{i:03d}", day) for i in range(145)]
            if page == 1:
                return [fmp_row("AMZN", day, eps_estimated=1.97)]
            return []

    cv = Paged({day: []})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="AMZN",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.eps_estimated, r.eps_consensus) for r in result.records] == [("AMZN", 1.97, 1.97)]
    assert [p for _s, _e, p in cv.calls] == [0, 1, 2]  # only the empty page ends the chain


async def test_us_earnings_foreign_suffix_wins_over_class_letter_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)

    class Prague(FakeCV):
        async def fetch_available_exchanges(self):
            self.directory_calls += 1
            return [*EXCHANGES, {"exchange": "PRA", "countryCode": "CZ", "symbolSuffix": ".PR"}]

    cv = Prague({day: [fmp_row("XYZ.PR", day), fmp_row("BRK-B", day), fmp_row("BRK-A", day)]})
    use(monkeypatch, cv)
    rows = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    ).to_dicts()
    assert sorted(r["symbol"] for r in rows) == ["BRK.A", "BRK.B"]  # .PR is Prague, not a US class letter
    assert sorted(cv.profile_calls) == ["BRK-A", "BRK-B"]  # class shares confirm their venue; XYZ.PR never asks


async def test_us_earnings_directory_failure_is_visible_and_unambiguous_rows_still_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 11, 20)

    class NoDirectory(FakeCV):
        async def fetch_available_exchanges(self):
            self.directory_calls += 1
            raise RuntimeError("directory down")

    cv = NoDirectory({day: [fmp_row("AAPL", day), fmp_row("XYZ.ABC", day)]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["AAPL"]  # bare = US; the unknown dotted code stays unconfirmed
    gaps = [(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]]
    # The directory failure, and the code it left unconfirmed (a dropped row is visible, never silent).
    assert gaps[0] == ("available-exchanges", "directory down")
    assert gaps[1][0] == "profile/XYZ.ABC" and "could not be confirmed" in gaps[1][1]
    assert result.metadata["page"]["total"] is None  # rows are missing: the count is unknown


async def test_us_earnings_symbol_filter_uses_the_class_share_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 5, 2)
    use(monkeypatch, FakeCV({day: [fmp_row("BRK-B", day), fmp_row("BRK-A", day), fmp_row("AAPL", day)]}))

    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="BRK.B",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(r.symbol, r.report_date) for r in result.records] == [("BRK.B", day)]


async def test_us_earnings_plan_sample_returns_amzn_on_feb_5_across_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    feb, apr = date(2026, 2, 5), date(2026, 4, 29)
    cv = FakeCV(
        {
            feb: [fmp_row("AMZN", feb, eps_estimated=1.97, eps_actual=1.95)],
            apr: [fmp_row("AMZN", apr, eps_estimated=1.63, eps_actual=2.78)],
        }
    )
    use(monkeypatch, cv)

    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date="2026-02-01",
        end_date="2026-05-31",
        symbol="AMZN",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [(str(r.report_date), r.eps_estimated, r.eps_actual) for r in result.records] == [
        ("2026-02-05", 1.97, 1.95),
        ("2026-04-29", 1.63, 2.78),
    ]
    # 2026-02-01..2026-05-31 is read in <=7-day segments, each from page 0.
    segments = {(s, e) for s, e, p in cv.calls if p == 0}
    assert max((e - s).days for s, e in segments) + 1 <= 7
    assert len(segments) == 18  # 120 days / 7-day segments, all pages of each segment read
    assert all(p <= 1 for _s, _e, p in cv.calls)  # page 0 + the empty page 1 of each segment


async def test_us_earnings_sorting_is_stable_and_limit_applies_after_sorting(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)
    cv = FakeCV({day: [fmp_row(s, day) for s in ("ZZZ", "AAPL", "MSFT", "BRK-B", "BABA")]})
    use(monkeypatch, cv)

    result = api.fetch(
        "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), limit=3
    )
    assert [r.symbol for r in result.records] == ["AAPL", "BABA", "MSFT"]  # bare tickers before dotted class shares
    # ``sort_dir`` applies to the primary key (report date); within one day the standard symbol order stays ascending.
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        sort_dir="desc",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["AAPL", "BABA", "MSFT", "ZZZ", "BRK.B"]


async def test_earnings_sort_dir_orders_report_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    days = [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
    use(monkeypatch, FakeCV({d: [fmp_row("X", d)] for d in days}))
    asc = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date="2026-06-01",
        end_date="2026-06-03",
        limit=MAX_EARNINGS_LIMIT,
    )
    desc = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date="2026-06-01",
        end_date="2026-06-03",
        limit=MAX_EARNINGS_LIMIT,
        sort_dir="desc",
    )
    assert [r.report_date for r in asc.records] == days
    assert [r.report_date for r in desc.records] == days[::-1]


async def test_us_earnings_segment_failure_is_pinned_to_report_dates_and_rest_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start, end = date(2026, 6, 1), date(2026, 6, 21)
    failing = (date(2026, 6, 8), date(2026, 6, 14))
    cv = FakeCV({start: [fmp_row("A", start)], end: [fmp_row("Z", end)]}, fail_segment=failing, status=503)
    use(monkeypatch, cv)

    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["A", "Z"]
    coverage = result.metadata["coverage"][0]
    assert coverage["status"] == "partial"
    assert [(g["scope"], g["message"]) for g in coverage["gaps"]] == [("2026-06-08..2026-06-14/page 0", "HTTP 503")]
    assert [e["source"] for e in result.metadata["source_errors"]] == ["convexvalue"]
    # Every segment was requested: the 503 stopped nothing (only auth/rate-limit statuses do).
    assert {s for s, _e, p in cv.calls if p == 0} == {date(2026, 6, 1), date(2026, 6, 8), date(2026, 6, 15)}


async def test_us_earnings_single_source_zero_success_is_query_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down(FakeCV):
        async def fetch_earnings_calendar_page(self, **kwargs):
            raise SourceHttpError("HTTP 429", status_code=429)

    use(monkeypatch, Down({}))
    with pytest.raises(QueryError) as excinfo:
        api.fetch("equity.earnings-calendar", market="us")
    assert excinfo.value.detail.source == "convexvalue"


async def test_us_earnings_fatal_status_stops_the_remaining_segments_and_the_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start, end = date(2026, 6, 1), date(2026, 6, 21)
    cv = FakeCV({start: [fmp_row("A", start)]}, fail_segment=(date(2026, 6, 8), date(2026, 6, 14)), status=429)
    use(monkeypatch, cv)

    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["A"]
    gaps = [g["scope"] for g in result.metadata["coverage"][0]["gaps"]]
    # The 429 stops the source: the remaining segment AND the exchange directory are skipped, visibly.
    assert gaps == ["2026-06-08..2026-06-14/page 0", "2026-06-15..2026-06-21", "available-exchanges"]
    assert cv.directory_calls == 0
    assert len([c for c in cv.calls if c[2] == 0]) == 2  # segment 1 + the failing request only


# --------------------------------------------------------------------------- #
# HK / CN route
# --------------------------------------------------------------------------- #


def futu_item(code: str, market: str, name: str = "Co", pub_type: int = 1) -> dict:
    return {
        "timestamp": "1795104000",
        "stockCode": code,
        "stockMarket": market,
        "stockName": name,
        "pubType": pub_type,
        "changeRatio": "+1.00%",
        "changePrice": "1",
        "title": f"{name} 發佈財報",
        "stockId": f"{market}{code}",
    }


async def test_hk_earnings_use_group_report_date_keep_leading_zeros_and_raw_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    futu = FakeFutu([futu_item("09863", "HK", "零跑汽車", 0), futu_item("00345", "HK", "VITASOY", 1)])
    use(monkeypatch, futu)

    result = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date="2026-11-20",
        end_date="2026-11-20",
        limit=MAX_EARNINGS_LIMIT,
    )
    rows = result.to_dicts()
    assert [(r["symbol"], r["report_date"], r["name"], r["pub_type"], r["change_ratio"]) for r in rows] == [
        ("00345.HK", "2026-11-20", "VITASOY", 1, "+1.00%"),
        ("09863.HK", "2026-11-20", "零跑汽車", 0, "+1.00%"),
    ]
    assert futu.pages == 1
    assert all(r["eps_estimated"] is None and r["market"] == "hk" for r in rows)


async def test_cn_earnings_map_a_share_codes_and_filter_by_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    futu = FakeFutu([futu_item("600519", "SH", "貴州茅台"), futu_item("000001", "SZ", "平安銀行")])
    use(monkeypatch, futu)

    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date="2026-11-20",
        end_date="2026-11-20",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert sorted(r.symbol for r in result.records) == ["000001.XSHE", "600519.XSHG"]
    only = api.fetch(
        "equity.earnings-calendar", market="cn", start_date="2026-11-20", end_date="2026-11-20", symbol="000001"
    )
    assert [r.symbol for r in only.records] == ["000001.XSHE"]
    assert futu.pages == 2  # one request per query (all + symbol filter); marketList=4 for CN


async def test_futu_earnings_page_failure_after_progress_keeps_rows_and_reports_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    futu = FakeFutu([futu_item("00001", "HK")], fail_pages={1}, repeat_pages=True)
    use(monkeypatch, futu)

    result = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date="2026-11-20",
        end_date="2026-11-20",
        limit=MAX_EARNINGS_LIMIT,
    )
    assert [r.symbol for r in result.records] == ["00001.HK"]  # the page read before the failure is kept
    coverage = result.metadata["coverage"][0]
    assert coverage["status"] == "partial" and coverage["gaps"][0]["scope"] == "2026-11-20/page 1"


async def test_futu_earnings_zero_success_is_query_error(monkeypatch: pytest.MonkeyPatch) -> None:
    futu = FakeFutu([], fail_pages={0})
    use(monkeypatch, futu)
    with pytest.raises(QueryError) as excinfo:
        api.fetch("equity.earnings-calendar", market="hk", start_date="2026-11-20", end_date="2026-11-20")
    assert excinfo.value.detail.source == "futunn"


async def test_earnings_default_limit_and_none(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 11, 20)
    use(monkeypatch, FakeCV({day: [fmp_row(f"S{i:03d}", day) for i in range(250)]}))
    assert (
        len(
            api.fetch(
                "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat()
            ).records
        )
        == 200
    )
    assert (
        len(
            api.fetch(
                "equity.earnings-calendar",
                market="us",
                start_date=day.isoformat(),
                end_date=day.isoformat(),
                limit=MAX_EARNINGS_LIMIT,
            ).records
        )
        == 250
    )
    assert (
        len(
            api.fetch(
                "equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat(), limit=500
            ).records
        )
        == 250
    )


def test_transform_query_rejects_invalid_sort_field() -> None:
    with pytest.raises(ValueError):
        FinanceEarningsCalendarFetcher.transform_query({"sort_by": "name"})


# --------------------------------------------------------------------------- #
# Reviewer probes (round 10): the page budget counts only rows that can enter the result
# --------------------------------------------------------------------------- #


async def test_budget_counts_rows_after_the_symbol_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: a first segment holding only rows the ``symbol`` filter discards must not satisfy the
    budget — the next segment is still read and the requested symbol is found on both pages."""
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 10), date(2026, 6, 20)
    cv = FakeCV({d1: [fmp_row("OTHER", d1)], d2: [fmp_row("AAPL", d2)], d3: [fmp_row("AAPL", d3)]})
    use(monkeypatch, cv)
    first = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=d1.isoformat(),
        end_date=d3.isoformat(),
        symbol="AAPL",
        limit=1,
    )
    second = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=d1.isoformat(),
        end_date=d3.isoformat(),
        symbol="AAPL",
        limit=1,
        offset=1,
    )
    # page 0 needs 1 AAPL row -> segments d1 (OTHER, discarded) and d2 are read; d3 is skipped as paging.
    # page 1 needs 2 -> d3 is read too. The two pages tile AAPL's two report dates exactly once.
    assert [r.report_date for r in first.records] == [d2] and first.metadata["page"]["has_more"] is True
    assert [r.report_date for r in second.records] == [d3] and second.metadata["page"]["has_more"] is False
    # Both 7-day segments were requested for page 0 (d1's rows are discarded by the filter, so they
    # never satisfy the budget) and the third only for page 1.
    assert len({(c[0], c[1]) for c in cv.calls if c[2] == 0}) >= 2
    # HK/CN path: the symbol filter runs before the budget as well
    day = date(2026, 10, 30)
    items = [{"stockCode": f"{i:05d}", "stockMarket": "HK", "stockName": "Co"} for i in range(60)]
    futu = OffsetPagedFutu({day: items})
    use(monkeypatch, futu)
    page = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        symbol="00059.HK",
        limit=1,
    )
    assert [r.symbol for r in page.records] == ["00059.HK"] and page.metadata["page"] == {
        "offset": 0,
        "limit": 1,
        "returned": 1,
        "total": 1,
        "has_more": False,
    }


async def test_futu_segment_is_never_cut_by_row_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: the upstream order inside a segment is not the final sort key (report date, then
    symbol), so two consecutive ``offset`` pages must tile the sorted result — a smaller code on a
    later upstream page belongs to page 1, never to both pages."""
    day = date(2026, 10, 30)
    # upstream page 0 holds 00120..00139, page 1 holds 00000..00019: sorted, the 20 smallest codes are on page 1
    codes = [*range(120, 140), *range(0, 20), *range(40, 60)]
    items = [{"stockCode": f"{i:05d}", "stockMarket": "HK", "stockName": "Co"} for i in codes]
    futu = OffsetPagedFutu({day: items})
    use(monkeypatch, futu)
    first = api.fetch(
        "equity.earnings-calendar", market="hk", start_date=day.isoformat(), end_date=day.isoformat(), limit=20
    )
    second = api.fetch(
        "equity.earnings-calendar",
        market="hk",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=20,
        offset=20,
    )
    symbols = [r.symbol for r in [*first.records, *second.records]]
    assert len(symbols) == len(set(symbols)) == 40 and symbols == sorted(symbols)
    assert first.metadata["page"]["total"] == 60 and second.metadata["page"]["has_more"] is True


async def test_futu_rate_limit_stops_dispatch_keeps_pages_and_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: a 429 on one offset page stops the dispatch of the remaining offsets of the segment, the
    pages already read are kept, the error is reported in ``coverage`` and ``source_errors``, and
    the source is stopped for the remaining segments."""
    d1, d2 = date(2026, 10, 30), date(2026, 11, 10)
    futu = OffsetPagedFutu({d1: _cn_items(d1, 400), d2: _cn_items(d2, 40)}, fail_offsets=set())
    original = futu.calendar_page

    requested: list[int] = []

    async def limited(params, seq_mark):
        offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
        requested.append(offset)
        if offset == 40:
            raise SourceHttpError("HTTP 429", status_code=429)
        return await original(params, seq_mark)

    futu.calendar_page = limited  # type: ignore[method-assign]
    use(monkeypatch, futu)
    result = api.fetch("equity.earnings-calendar", market="cn", start_date=d1.isoformat(), end_date=d2.isoformat())
    # Dispatch stops at the rate limit: the offsets in flight with it (at most FUTUNN_PAGE_CONCURRENCY)
    # finish, nothing beyond is requested, and the second date segment is never started.
    assert 40 in requested and max(requested) < 40 + 20 * 6, requested
    assert all(int(w[0].replace("/", "")) < 20261104 for w in futu.windows), futu.windows
    assert len(result.records) >= 20  # pages read before the limit are kept
    coverage = result.metadata["coverage"][0]
    # The failed page is named with its 429; the remaining segment is reported once (the budget was
    # already satisfied by the pages read), and the rate limit itself is public in source_errors.
    assert [(g["scope"], g["message"]) for g in coverage["gaps"]] == [
        ("2026-10-30..2026-11-05/page 2", "HTTP 429"),
        ("2026-11-06..2026-11-10", "skipped: paging (not needed for this page; 1 segment(s))"),
    ]
    assert any(e["message"] == "HTTP 429" for e in result.metadata["source_errors"])


async def test_futu_request_budget_bounds_a_segment_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4/F8: the per-invocation request budget stops a chain before its end; the rows read are
    kept and the page reports ``has_more`` with the budget gap named."""
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 20 * 30)})  # 30 offset pages
    use(monkeypatch, futu)
    from openbb_finance.models import earnings_calendar as ec

    original = ec.RowBudget

    class Small(original):
        def __init__(self, need: int | None) -> None:
            super().__init__(need=need)
            self.requests = 10  # ten upstream pages for the whole invocation

    monkeypatch.setattr(ec, "RowBudget", Small)
    result = api.fetch(
        "equity.earnings-calendar", market="cn", start_date=day.isoformat(), end_date=day.isoformat(), limit=1000
    )
    offsets = [o for o in futu.offsets if o is not None]
    assert len(offsets) <= 10, offsets
    assert len(result.records) >= 20 * 5  # the pages read before the budget was spent are kept
    assert result.metadata["page"]["has_more"] is True
    gaps = [g["scope"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("2026-10-30" in g for g in gaps)


# --------------------------------------------------------------------------- #
# Reviewer probes (round 11)
# --------------------------------------------------------------------------- #


async def test_budget_counts_only_rows_that_survive_the_venue_filter_and_dedupe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: a first segment holding only a foreign listing (or a duplicate of a row already counted)
    must not satisfy the budget; the requested US symbol on the next segment is still reached."""
    d1, d2 = date(2026, 6, 1), date(2026, 6, 10)
    cv = FakeCV({d1: [fmp_row("0700.HK", d1)], d2: [fmp_row("AAPL", d2)]})
    use(monkeypatch, cv)
    first = api.fetch(
        "equity.earnings-calendar", market="us", start_date=d1.isoformat(), end_date=d2.isoformat(), limit=1
    )
    assert [(r.symbol, r.report_date) for r in first.records] == [("AAPL", d2)]
    # A repeated row (same source + date + symbol) is one result row: it must not fill a 2-row page.
    cv2 = FakeCV({d1: [fmp_row("AAPL", d1), fmp_row("AAPL", d1)], d2: [fmp_row("MSFT", d2)]})
    use(monkeypatch, cv2)
    page = api.fetch(
        "equity.earnings-calendar", market="us", start_date=d1.isoformat(), end_date=d2.isoformat(), limit=2
    )
    assert [(r.symbol, r.report_date) for r in page.records] == [("AAPL", d1), ("MSFT", d2)]


async def test_rate_limit_behind_a_benign_failure_still_stops_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: a 429 on one offset must stop the source even when an earlier offset already failed with a
    500: the offset-ordered first error alone would report the benign one and keep paging."""
    d1, d2 = date(2026, 10, 30), date(2026, 11, 10)
    futu = OffsetPagedFutu({d1: _cn_items(d1, 400), d2: _cn_items(d2, 40)})
    original = futu.calendar_page
    requested: list[int] = []

    async def mixed(params, seq_mark):
        offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
        requested.append(offset)
        if offset == 20:
            raise SourceHttpError("HTTP 503", status_code=503)  # benign: a bounded hiccup
        if offset == 40:
            raise SourceHttpError("HTTP 429", status_code=429)  # fatal: must stop the source
        return await original(params, seq_mark)

    futu.calendar_page = mixed  # type: ignore[method-assign]
    use(monkeypatch, futu)
    result = api.fetch("equity.earnings-calendar", market="cn", start_date=d1.isoformat(), end_date=d2.isoformat())
    assert max(requested) < 40 + 20 * 6, requested  # dispatch stopped at the 429
    windows = [w[0] for w in futu.windows]
    assert all("2026110" > w for w in windows), windows  # the second segment was never requested
    messages = [e["message"] for e in result.metadata["source_errors"]]
    assert "HTTP 429" in messages  # the fatal reason is public, never masked by the 500


async def test_futu_first_page_malformed_items_are_reported_on_the_offset_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4: a bad entry on the first page is counted on both cursor paths (it used to vanish when the
    offset cursor took over)."""
    day = date(2026, 10, 30)
    items = [{"stockCode": "00001", "stockMarket": "HK", "stockName": "Co"}, None, 7]
    items += [{"stockCode": f"{i:05d}", "stockMarket": "HK", "stockName": "Co"} for i in range(2, 60)]
    futu = OffsetPagedFutu({day: items})
    use(monkeypatch, futu)
    result = api.fetch("equity.earnings-calendar", market="hk", start_date=day.isoformat(), end_date=day.isoformat())
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("malformed" in message for message in gaps)


async def test_paging_stop_is_one_closed_interval_not_one_gap_per_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F10: a 100-year window with a one-row page skips thousands of segments; the skip is reported as
    one interval so the response does not grow with the span."""
    cv = FakeCV({date(2026, 10, 30): [fmp_row("A", date(2026, 10, 30))]})
    use(monkeypatch, cv)
    result = api.fetch("equity.earnings-calendar", market="us", start_date="2000-01-01", end_date="2099-12-31", limit=1)
    gaps = result.metadata["coverage"][0]["gaps"]
    paging = [g for g in gaps if "skipped: paging" in g["message"]]
    assert len(paging) == 1 and ".." in paging[0]["scope"]
    assert len(result.metadata["source_errors"]) < 20  # bounded, never one error per skipped segment
    json_bytes = len(str(result.metadata["source_errors"]))
    assert json_bytes < 20_000, json_bytes


async def test_has_more_is_false_when_no_valid_next_page_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """F11: rows past ``MAX_EARNINGS_LIMIT`` sit beyond every page the validator accepts, so
    ``has_more`` must not point at a request that would be rejected."""
    day = date(2026, 10, 30)
    cv = FakeCV({day: [fmp_row(f"S{i:04d}", day) for i in range(MAX_EARNINGS_LIMIT + 10)]})
    use(monkeypatch, cv)
    last = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=1,
        offset=MAX_EARNINGS_LIMIT,
    )
    assert last.metadata["page"]["total"] > MAX_EARNINGS_LIMIT
    assert last.metadata["page"]["has_more"] is False  # the next page's offset would be refused


# --------------------------------------------------------------------------- #
# Reviewer probes (round 12)
# --------------------------------------------------------------------------- #


async def test_no_request_is_dispatched_once_the_budget_is_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: a spent budget dispatches nothing — a Futu chain is not even started, and a failed page
    costs a request too (the recovery path must not exceed its bound)."""
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 20 * 40)}, fail_offsets={20})
    use(monkeypatch, futu)
    from openbb_finance.models import earnings_calendar as ec

    original = ec.RowBudget

    class Spent(original):
        def __init__(self, need: int | None) -> None:
            super().__init__(need=need)
            self.requests = 2

    monkeypatch.setattr(ec, "RowBudget", Spent)
    result = api.fetch(
        "equity.earnings-calendar", market="cn", start_date=day.isoformat(), end_date=day.isoformat(), limit=1000
    )
    requested = [o for o in futu.offsets if o is not None]
    assert len(requested) <= 3, requested  # page 0 + at most the pages the remaining budget allows
    assert result.metadata["page"]["has_more"] is True and result.metadata["page"]["total"] is None
    # the failed page is reported and the rows read before it survive
    assert len(result.records) >= 20
    assert result.metadata.get("coverage") or result.metadata.get("source_errors")


async def test_venue_lookups_skipped_by_the_budget_are_a_visible_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: a separated code whose venue lookup the budget skipped must not vanish silently: it is a
    coverage gap and the total becomes unknown."""
    day = date(2026, 11, 20)
    cv = FakeCV({day: [fmp_row("ZZZ.XYZ", day)]})
    use(monkeypatch, cv)
    from openbb_finance.models import earnings_calendar as ec

    original = ec.RowBudget

    class Spent(original):
        def __init__(self, need: int | None) -> None:
            super().__init__(need=need)
            self.requests = 1  # the first page uses it up; the directory lookup is skipped

    monkeypatch.setattr(ec, "RowBudget", Spent)

    class Charging(FakeCV):
        """A real adapter reserves one request per HTTP dispatch; the fake must do the same."""

        async def fetch_earnings_calendar_page(self, *, start, end, page=0):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_earnings_calendar_page(start=start, end=end, page=page)

        async def fetch_available_exchanges(self):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_available_exchanges()

        async def fetch_profile(self, symbol):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_profile(symbol)

    charging = Charging({day: [fmp_row("ZZZ.XYZ", day)]})
    use(monkeypatch, charging)
    result = api.fetch("equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat())
    assert result.records == []
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("budget" in message or "could not be confirmed" in message for message in gaps), gaps
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True


async def test_descending_skip_interval_uses_min_start_and_max_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: desc reads the newest segment first, so the skipped ranges arrive in reverse: the closed
    interval must span min(start)..max(end), never last.start..first.end."""
    cv = FakeCV({date(2026, 6, 22): [fmp_row("A", date(2026, 6, 22))]})
    use(monkeypatch, cv)
    result = api.fetch(
        "equity.earnings-calendar",
        market="us",
        start_date="2026-06-01",
        end_date="2026-06-28",
        sort_dir="desc",
        limit=1,
    )
    paging = [g["scope"] for g in result.metadata["coverage"][0]["gaps"] if "skipped: paging" in g["message"]]
    assert paging == ["2026-06-01..2026-06-21"], paging
    assert paging[0].split("..")[0] < paging[0].split("..")[1]  # never a backwards interval


def test_truncated_page_never_points_at_a_rejected_offset() -> None:
    """F4: a truncated read reports ``total=None`` and one more page only while its offset is still
    inside the validator's bound — never a continuation the command would refuse."""
    from openbb_finance.models._transforms import page_metadata

    reachable = page_metadata(10, 0, 10, offset=0, limit=10, max_offset=1000, truncated=True)
    assert reachable["total"] is None and reachable["has_more"] is True
    at_bound = page_metadata(10, 0, 1, offset=1000, limit=1, max_offset=1000, truncated=True)
    assert at_bound["total"] is None and at_bound["has_more"] is False  # offset 1001 would be refused
    complete = page_metadata(10, 8, 10, offset=8, limit=2, max_offset=1000)
    assert complete == {"offset": 8, "limit": 2, "returned": 2, "total": 10, "has_more": False}


# --------------------------------------------------------------------------- #
# Reviewer probes (round 14): one charge per dispatch, a stop visible to every task
# --------------------------------------------------------------------------- #


async def test_budget_of_n_allows_exactly_n_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: the charge reserves the request it is about to make (charging and refusing in one step
    would waste the last unit), so a budget of 3 issues exactly 3 upstream requests."""
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 20 * 30)})
    use(monkeypatch, futu)
    from openbb_finance.models import earnings_calendar as ec
    from openbb_finance.models._paging import RowBudget

    class Three(RowBudget):
        def __init__(self, need: int | None) -> None:
            super().__init__(need=need)
            self.requests = 3

    monkeypatch.setattr(ec, "RowBudget", Three)
    api.fetch("equity.earnings-calendar", market="cn", start_date=day.isoformat(), end_date=day.isoformat(), limit=1000)
    requested = [o for o in futu.offsets if o is not None]
    assert len(requested) == 3, requested  # exactly the budget, no lost unit


async def test_a_rate_limit_stops_a_sibling_retry_already_in_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: the stop flag is shared by reference across the tasks of one command — a 429 from one
    lookup must reach a retry that is already waiting out its backoff in another task."""
    day = date(2026, 11, 20)
    from openbb_finance.models._paging import is_stopped, stop_active
    from openbb_finance.sources.base import SourceHttpError

    class Shared(FakeCV):
        def __init__(self, *a, **k) -> None:
            super().__init__(*a, **k)
            self.after_stop: list[str] = []

        async def fetch_profile(self, symbol: str):
            import asyncio as _asyncio

            self.profile_calls.append(symbol)
            if symbol.startswith("LIMIT"):
                stop_active()  # a 429: every task of this command must see it
                raise SourceHttpError("HTTP 429", status_code=429)
            await _asyncio.sleep(0.01)  # a retry "waiting out its backoff"
            if is_stopped():
                self.after_stop.append(symbol)
                raise SourceHttpError("not dispatched after the stop", status_code=503)
            return {"exchange": "NYSE"}

    # SLOW is looked up first so it is already waiting out its backoff when LIMIT answers 429.
    cv = Shared({day: [fmp_row("SLOW.XYZ", day), fmp_row("LIMIT.XYZ", day)]})
    use(monkeypatch, cv)
    result = api.fetch("equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat())
    # The slow lookup saw the stop (and did not dispatch); the rate limit is public.
    assert "SLOW.XYZ" in cv.after_stop
    assert any("429" in e["message"] for e in result.metadata.get("source_errors", []))
    assert result.metadata["page"]["total"] is None  # unconfirmed codes: rows are missing


async def test_a_bare_code_survives_a_spent_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: a bare code needs no request (FMP prints US symbols bare), so a spent budget must not
    hide it while it reports the separated codes it could not confirm."""
    day = date(2026, 11, 20)
    from openbb_finance.models._paging import RowBudget

    class Charging(FakeCV):
        async def fetch_earnings_calendar_page(self, *, start, end, page=0):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_earnings_calendar_page(start=start, end=end, page=page)

        async def fetch_available_exchanges(self):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_available_exchanges()

    cv = Charging({day: [fmp_row("AAPL", day), fmp_row("ZZZ.XYZ", day)]})
    use(monkeypatch, cv)
    from openbb_finance.models import earnings_calendar as ec

    class One(RowBudget):
        def __init__(self, need: int | None) -> None:
            super().__init__(need=need)
            self.requests = 1  # the first page uses it up

    monkeypatch.setattr(ec, "RowBudget", One)
    result = api.fetch("equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat())
    assert [r.symbol for r in result.records] == ["AAPL"]  # no request needed: never dropped
    gaps = [g["scope"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any(scope.startswith("profile/ZZZ.XYZ") for scope in gaps)
    assert result.metadata["page"]["total"] is None


async def test_a_real_transport_rate_limit_stops_a_sibling_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: the fatal catch path itself marks the shared stop, so a *real* `_post` 429 stops a
    sibling lookup that is already waiting — no fake is allowed to set the flag for us."""
    import asyncio as _asyncio

    import httpx
    from openbb_finance.models._paging import is_stopped
    from openbb_finance.sources import convexvalue as cv

    day = date(2026, 11, 20)
    dispatched: list[str] = []
    monkeypatch.setenv("CV_API_KEY", "test-fixture-key")  # the real ``_post`` needs a key; nothing leaves the socket

    class RealCV(FakeCV):
        """The real ConvexValue transport (``_post``) with a mocked socket."""

        async def fetch_profile(self, symbol: str):
            self.profile_calls.append(symbol)
            if not symbol.startswith("LIMIT"):
                await _asyncio.sleep(0.01)  # already waiting out its backoff when the 429 lands
            return await cv.fetch_fmp("profile", symbol=symbol)

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        dispatched.append(body)
        if "LIMIT" in body:
            return httpx.Response(429, text="rate limited")
        if is_stopped():
            return httpx.Response(503, text="must not be dispatched")
        return httpx.Response(200, json={"exchange": "NYSE"})

    transport = httpx.MockTransport(handler)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    real = RealCV({day: [fmp_row("SLOW.XYZ", day), fmp_row("LIMIT.XYZ", day)]})
    use(monkeypatch, real)
    result = api.fetch("equity.earnings-calendar", market="us", start_date=day.isoformat(), end_date=day.isoformat())
    assert sum("LIMIT" in body for body in dispatched) == 1  # a 429 is never retried
    # The slow lookup was still in its backoff when the 429 landed, so it never reached the socket at
    # all: the stop flag set by the fatal catch was visible to its task.
    assert sum("SLOW" in body for body in dispatched) == 0, dispatched
    assert any("429" in e["message"] for e in result.metadata.get("source_errors", []))


async def test_parallel_offset_repeat_is_a_gap_not_a_complete_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: the concurrent offset path must verify progress, not just count requests. An upstream that
    answers every offset with the first page's rows leaves the day unproven, never complete."""
    day = date(2026, 10, 30)
    items = _cn_items(day, 45)

    class Repeats(FutunnSource):
        """Declares 45 rows but answers every offset page with the first 20 again, still hasMore=true."""

        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
            page = items[0:20]
            return {
                "list": {day.strftime("%Y/%m/%d"): [{"itemType": 1001, "itemData": r} for r in page]},
                "seqMark": f"{day.strftime('%Y%m%d')}-{offset + 20}",  # the cursor names the NEXT offset
                "hasMore": 1,
                "total": str(len(items)),
            }

    use(monkeypatch, Repeats())
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len({r.symbol for r in result.records}) == 20  # the rows read are kept
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("repeated" in message or "still reports more" in message for message in gaps), gaps
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True


async def test_a_fatal_page_outranks_the_page_progress_diagnosis(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: when one offset answers 429 and another has an end-marker problem, the fatal answer must
    win so the caller stops the source instead of paging the next date segment. The two pages are
    released together (a barrier), so both outcomes are in hand before the diagnosis."""
    d1, d2 = date(2026, 10, 30), date(2026, 11, 10)
    # 45 rows: offsets 20 and 40 are both real pages of the declared total, so offset 40 is the last.
    futu = OffsetPagedFutu({d1: _cn_items(d1, 45), d2: _cn_items(d2, 40)})
    original = futu.calendar_page
    starts: list[str] = []
    arrivals: list[int] = []
    all_in = asyncio.Event()

    async def mixed(params, seq_mark):
        offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
        starts.append(str(dict(params)["startTime"]))
        if not seq_mark:
            return await original(params, seq_mark)
        arrivals.append(offset)
        if len(arrivals) >= 2:
            all_in.set()
        await asyncio.wait_for(all_in.wait(), timeout=5)  # both offsets are in flight together
        if offset == 20:
            raise SourceHttpError("HTTP 429", status_code=429)
        data = await original(params, seq_mark)
        return {**data, "hasMore": 1} if offset == 40 else data  # an end marker that disagrees

    futu.calendar_page = mixed  # type: ignore[method-assign]
    use(monkeypatch, futu)
    result = api.fetch("equity.earnings-calendar", market="cn", start_date=d1.isoformat(), end_date=d2.isoformat())
    assert {20, 40} <= set(arrivals)  # both page outcomes were produced before the verdict
    assert any("429" in e["message"] for e in result.metadata["source_errors"])
    # The source stopped: the second date segment (2026-11-06..2026-11-10) was never requested.
    assert "2026/11/06" not in starts, starts


async def test_a_float_total_equal_to_the_rows_read_is_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: the tail is proven by the declared total, not by the absence of rows after it."""
    day = date(2026, 10, 30)
    futu = OffsetPagedFutu({day: _cn_items(day, 40)})
    use(monkeypatch, futu)
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(result.records) == 40
    assert result.metadata["page"]["total"] == 40 and result.metadata["page"]["has_more"] is False
    assert "coverage" not in result.metadata


async def test_a_short_offset_page_is_a_hole_even_with_an_overflowing_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: each offset owes ``min(page size, total - offset)`` rows of the declared total. A short
    middle page is a hole even when the last page overflows past the total (the cumulative count
    then looks complete)."""
    day = date(2026, 10, 30)
    items = _cn_items(day, 45)

    class ShortMiddle(FutunnSource):
        """Offset 20 returns 10 of its 20 owed rows; offset 40 returns 20 (5 owed + 15 overflow)."""

        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            offset = 0 if not seq_mark else int(seq_mark.split("-")[1])
            # The last page overflows past the declared total with next-day rows, like the live endpoint.
            overflow = [{"stockCode": f"99{i:04d}", "stockMarket": "SZ", "stockName": "Next day"} for i in range(15)]
            page = items[0:20] if offset == 0 else (items[20:30] if offset == 20 else items[40:45] + overflow)
            return {
                "list": {day.strftime("%Y/%m/%d"): [{"itemType": 1001, "itemData": r} for r in page]},
                "seqMark": f"{day.strftime('%Y%m%d')}-{offset + 20}",  # the cursor names the NEXT offset
                "hasMore": 1 if offset < 40 else 0,
                "total": str(len(items)),
            }

    use(monkeypatch, ShortMiddle())
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("fewer rows than its offset owes" in message for message in gaps), gaps
    assert any("page 1 " in message for message in gaps)  # the short page is the one named
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
    # The overflow rows of the last page never reach the answer.
    assert all(not r.symbol.startswith("99") for r in result.records)


async def test_a_first_page_whose_end_flag_contradicts_its_total_is_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: ``hasMore=false`` on a page that cannot hold the declared total is a contradiction, not an end."""
    day = date(2026, 10, 30)

    class Contradiction(FutunnSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            page = _cn_items(day, 20)
            return {
                "list": {day.strftime("%Y/%m/%d"): [{"itemType": 1001, "itemData": r} for r in page]},
                "seqMark": f"{day.strftime('%Y%m%d')}-20",
                "hasMore": 0,
                "total": "45",  # more rows than this page can hold, yet the chain claims the end
            }

    use(monkeypatch, Contradiction())
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(result.records) == 20  # the rows read are kept
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("ends the chain but declares 45 rows" in message for message in gaps), gaps
    assert result.metadata["page"]["total"] is None


async def test_a_cursor_that_skips_offsets_is_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1: the first page's cursor must continue exactly where that page ended. A cursor that jumps
    over offsets leaves rows the following pages can never reach, so the range is unproven."""
    day = date(2026, 10, 30)
    items = _cn_items(day, 45)

    class Skipping(FutunnSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            return {
                "list": {day.strftime("%Y/%m/%d"): [{"itemType": 1001, "itemData": r} for r in items[0:20]]},
                "seqMark": f"{day.strftime('%Y%m%d')}-40",  # skips offset 20
                "hasMore": 1,
                "total": str(len(items)),
            }

    use(monkeypatch, Skipping())
    result = api.fetch(
        "equity.earnings-calendar",
        market="cn",
        start_date=day.isoformat(),
        end_date=day.isoformat(),
        limit=MAX_EARNINGS_LIMIT,
    )
    assert len(result.records) == 20  # the first page's rows are kept
    gaps = [g["message"] for g in result.metadata["coverage"][0]["gaps"]]
    assert any("cursor skips to offset 40" in message for message in gaps), gaps
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
