"""Futunn (富途) public web API data source.

Endpoints (verified 2026-11-27 against ``news.futunn.com``):

- ``/api/financial-calendar/list?tabs=4`` — economic data. ``startTime`` /
  ``endTime`` are ``YYYY/MM/DD`` UTC calendar dates (the grouping follows the
  UTC day: a 16:00Z release is listed under its UTC date). ``nation[]`` and
  ``star[]`` are **repeated array keys**; omitting them selects every region
  / every importance. ``clientLang=1`` returns Traditional Chinese titles and
  region labels, ``clientLang=2`` English. Pages are followed with the
  ``seqMark`` cursor (replaced, never accumulated) until ``hasMore == 0``.
- ``/api/financial-calendar/list?tabs=1`` — earnings by listing market
  (``marketList``: 2 = HK, 4 = CN A-shares). Grouped by the **report date in
  the listing market's time zone** (an HK 00:00 HKT release is the previous
  UTC evening), 20 rows per page, same cursor.
- ``ai-news-search.futunn.com/news_search`` — keyword news search (latest
  snapshot, page size <= 50).
- ``news-site-api/main/get-flash-list`` — Chinese flash news (latest page).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from html import unescape
from itertools import islice
from typing import Any

import httpx

from openbb_finance.config import SourceConfig
from openbb_finance.models._coverage import is_fatal
from openbb_finance.models._paging import charge_active, is_stopped
from openbb_finance.sources.base import DataType, Market, SourceError, SourceHttpError
from openbb_finance.sources.symbols import cn_plain_symbol, to_openbb_symbol

UTC = timezone.utc
_CALENDAR_URL = "https://news.futunn.com/api/financial-calendar/list"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://news.futunn.com/"}

#: ``tabs`` of the financial-calendar endpoint.
TABS_EARNINGS = "1"
TABS_ECONOMIC = "4"
#: ``marketList`` of the earnings calendar by listing market.
EARNINGS_MARKET_LIST: dict[str, str] = {"hk": "2", "cn": "4"}
#: ``nation`` codes of the economic calendar (verified per code against the live
#: endpoint on 2026-11-27 for 2026-11-20..27): 0 = other (EU, New Zealand, India,
#: Spain, Switzerland, Russia, Italy...), 1 = China incl. HK/TW, 2 = Germany,
#: 3 = UK, 4 = France, 5 = US, 6 = Canada, 7 = Japan, 8 = Singapore, 9 = Australia,
#: 10 = (no data seen), 11 = South Korea.
NATION_BY_REGION: dict[str, str] = {
    "US": "5",
    "CN": "1",
    "HK": "1",
    "TW": "1",
    "GB": "3",
    "DE": "2",
    "FR": "4",
    "JP": "7",
    "KR": "11",
    "CA": "6",
    "AU": "9",
    "SG": "8",
    # nation=0 is the "other" group: the live endpoint answered it with EU, New Zealand,
    # India, Spain, Switzerland, Russia and Italy for 2026-11-20..27, so every one of those
    # needs its own mapping — an unmapped country would fall back to the combined answer,
    # which is exactly the request that omits it.
    "EU": "0",
    "NZ": "0",
    "IN": "0",
    "ES": "0",
    "CH": "0",
    "RU": "0",
    "IT": "0",
}
#: Futu ``stockMarket`` -> library market label (the venue the row really belongs to).
MARKET_BY_LISTING: dict[str, str] = {"HK": "hk", "SH": "cn", "SZ": "cn"}
#: Every region code the endpoint exposes; the union covers "all regions".
ALL_NATION_CODES: tuple[str, ...] = tuple(str(code) for code in range(12))
#: Importance stars 1..5 (a scalar ``star=0`` returns nothing, so the array is explicit).
ALL_STAR_LEVELS: tuple[str, ...] = ("1", "2", "3", "4", "5")
#: Futu prints Traditional Chinese region names under ``clientLang=1``.
_FUTU_REGION_LABELS: dict[str, str] = {
    "美國": "US",
    "美国": "US",
    "中國": "CN",
    "中国": "CN",
    "中國香港": "HK",
    "中国香港": "HK",
    "香港": "HK",
    "中國臺灣": "TW",
    "中国台湾": "TW",
    "臺灣": "TW",
    "台湾": "TW",
    "英國": "GB",
    "英国": "GB",
    "德國": "DE",
    "德国": "DE",
    "法國": "FR",
    "法国": "FR",
    "日本": "JP",
    "南韓": "KR",
    "韩国": "KR",
    "韓國": "KR",  # live label under clientLang=1 for nation=11
    "加拿大": "CA",
    "澳大利亞": "AU",
    "澳大利亚": "AU",
    "澳洲": "AU",
    "紐西蘭": "NZ",
    "新西兰": "NZ",
    "新西蘭": "NZ",  # live label under clientLang=1 for nation=0
    "印度": "IN",
    "印尼": "ID",
    "新加坡": "SG",
    "歐盟": "EU",
    "欧盟": "EU",
    "EU": "EU",
    "西班牙": "ES",
    "瑞士": "CH",
    "俄羅斯": "RU",
    "俄罗斯": "RU",
    "意大利": "IT",
    "義大利": "IT",
}

#: Largest number of pages pulled from a Futunn ``seqMark`` cursor chain (pages are 20 rows).
FUTUNN_MAX_PAGES = 400
#: The calendar endpoint answers a fixed page size and no parameter changes it (verified 2026-11-28:
#: ``pageSize`` / ``size`` / ``limit`` are ignored). ``seqMark`` is ``YYYYMMDD-<offset>`` where the offset
#: counts rows from the window's start, so after the first page the remaining offsets are known and the
#: pages can be requested concurrently: a 1,183-row CN day is 60 pages, 72 s sequentially, ~6 s at 6 wide.
FUTUNN_PAGE_SIZE = 20
FUTUNN_PAGE_CONCURRENCY = 6
_SEQ_MARK_RE = re.compile(r"^(\d{8})-(\d+)$")

_CALENDAR_GROUP_DATE_KEY = "_calendar_group_date"
#: Largest page size each futunn news endpoint accepts (verified 2026-10-27 against the live API):
#: news_search rejects ``size > 50`` with an HTTP-200 business error (``code=1``,
#: "size不能超过50"), get-flash-list accepts at least 200. ``limit=None`` requests
#: the maximum page and keeps every record.
_COMPANY_NEWS_MAX_PAGE_SIZE = 50
_WORLD_NEWS_MAX_PAGE_SIZE = 200
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class FutuPageResult:
    """Outcome of one ``seqMark`` chain: the records read, how many pages answered, and why it ended."""

    records: list[dict[str, Any]]
    pages_ok: int
    complete: bool
    failed_page: int | None
    error: SourceError | None
    #: Entries that were not event objects (``null``, scalars). They are dropped, but counted so the
    #: caller can report them; a page of nothing else is a failed page instead.
    malformed: int = 0
    #: True when the request budget stopped the chain before its end (more rows exist upstream).
    capped: bool = False
    #: Upstream requests actually dispatched (successful **and** failed: a retry/refusal costs too).
    attempts: int = 0


class FutunnSource:
    name = "futunn"

    def __init__(self, config: SourceConfig) -> None:
        self.enabled = config.enabled

    def supports(self, market: Market, data_type: DataType, **kwargs: Any) -> bool:
        del market, kwargs
        return data_type in {"calendar", "news", "earnings"}

    # -- calendar transport (shared by tabs=1 / tabs=4) --------------------

    async def calendar_page(self, params: list[tuple[str, str]], seq_mark: str | None) -> dict[str, Any]:
        """One page of the financial calendar (``data`` dict: list / seqMark / hasMore / total)."""
        if seq_mark:
            params.append(("seqMark", seq_mark))
        if is_stopped():
            raise SourceError("Futunn calendar: source stopped, not dispatched")
        charge_active()  # one HTTP dispatch, one request
        try:
            async with httpx.AsyncClient(timeout=30.0, headers=_HEADERS) as client:
                response = await client.get(_CALENDAR_URL, params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Futunn calendar request failed: {type(exc).__name__}") from exc
        if response.is_error:
            raise SourceHttpError(
                f"Futunn calendar request failed: {response.status_code}", status_code=response.status_code
            )
        payload = _json_or_error(response, "Futunn calendar")
        if not isinstance(payload, dict) or payload.get("code") not in (None, 0):
            code = payload.get("code") if isinstance(payload, dict) else None
            raise SourceError(f"Futunn calendar returned business error code={code}")
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    # -- economic calendar -------------------------------------------------

    async def fetch_economic_calendar(
        self, start_date: date, end_date: date, *, region: str | None = None
    ) -> list[dict[str, Any]]:
        """Economic data (``tabs=4``) for the UTC closed window; ``region`` is an ISO code (US/CN/...).

        Raises when the chain could not reach its last page (callers that need
        the partial rows use :meth:`calendar_records` directly).
        """
        params = self.economic_calendar_params(start_date, end_date, region=region)
        result = await self.calendar_records(params)
        if result.error is not None:
            raise result.error
        rows: list[dict[str, Any]] = []
        for item in result.records:
            try:
                rows.append(_normalize_economic(item))
            except Exception:  # noqa: BLE001 — one malformed item never costs the page its other events
                continue
        return rows

    @staticmethod
    def economic_calendar_params(
        start_date: date,
        end_date: date,
        *,
        region: str | None = None,
        nation_codes: tuple[str, ...] | list[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Repeated array keys ``nation[]`` / ``star[]``; both window ends are always sent.

        ``nation_codes`` (explicit codes) wins over ``region`` (a region name
        mapped through :data:`NATION_BY_REGION`); neither means every code.
        """
        params: list[tuple[str, str]] = [
            ("tabs", TABS_ECONOMIC),
            ("startTime", _futu_date(start_date)),
            ("endTime", _futu_date(end_date)),
            ("clientLang", "1"),
            ("timeZone", "UTC"),
        ]
        nation = NATION_BY_REGION.get((region or "").upper())
        codes: tuple[str, ...] | list[str] = nation_codes or ((nation,) if nation else ALL_NATION_CODES)
        for code in codes:
            params.append(("nation[]", code))
        for star in ALL_STAR_LEVELS:
            params.append(("star[]", star))
        return params

    # -- earnings calendar ------------------------------------------------

    async def fetch_earnings_calendar(
        self, start_date: date, end_date: date, *, market: str, max_pages: int = FUTUNN_MAX_PAGES
    ) -> list[dict[str, Any]]:
        """Earnings (``tabs=1``) by listing market; dates are the report dates as Futu groups them."""
        result = await self.earnings_records(start_date, end_date, market=market, max_pages=max_pages)
        if result.error is not None:
            raise result.error
        rows: list[dict[str, Any]] = []
        for item in result.records:
            try:
                rows.append(_normalize_earnings(item, market=market))
            except Exception:  # noqa: BLE001 — one malformed item never costs the page its other rows
                continue
        # Same rule as the routed fetcher: only rows whose own listing is confirmed for this market.
        return [
            row
            for row in rows
            if row["symbol"] and MARKET_BY_LISTING.get(str(row.get("listing_market") or "")) == market
        ]

    def earnings_params(self, start_date: date, end_date: date, *, market: str) -> list[tuple[str, str]]:
        market_list = EARNINGS_MARKET_LIST.get(market)
        if market_list is None:
            raise ValueError(
                f"futunn earnings calendar supports markets {sorted(EARNINGS_MARKET_LIST)}, got {market!r}"
            )
        return [
            ("tabs", TABS_EARNINGS),
            ("startTime", _futu_date(start_date)),
            ("endTime", _futu_date(end_date)),
            ("rangeType", "1"),
            ("nation", ""),
            ("star", ""),
            ("clientLang", "1"),
            ("marketList", market_list),
            ("ipoMarketList", ""),
            ("timeZone", "UTC"),
        ]

    async def earnings_records(
        self,
        start_date: date,
        end_date: date,
        *,
        market: str,
        max_pages: int = FUTUNN_MAX_PAGES,
        max_requests: int | None = None,
    ) -> "FutuPageResult":
        return await self.calendar_records(
            self.earnings_params(start_date, end_date, market=market), max_pages=max_pages, max_requests=max_requests
        )

    async def calendar_records(
        self,
        params: list[tuple[str, str]],
        *,
        max_pages: int = FUTUNN_MAX_PAGES,
        max_requests: int | None = None,
    ) -> "FutuPageResult":
        """Read every page of the calendar window and return the records plus the chain's outcome.

        Page 0 is read first. When its ``seqMark`` is an offset cursor (``YYYYMMDD-<offset>``) and
        ``total`` says more pages follow, the remaining offsets are known, so they are requested
        concurrently (``FUTUNN_PAGE_CONCURRENCY`` at a time): the endpoint fixes the page size at
        20 and a single CN earnings day can hold 60+ pages. Otherwise the cursor is followed page
        by page as before.

        Records read are always returned. ``complete`` is True only when every page up to ``total``
        was read; a failed page keeps its siblings and is reported through ``failed_page`` /
        ``error`` (first failure) so the caller records a coverage gap instead of losing the rest.
        Exact repeats are dropped; a same-id revision is kept as its own record.

        ``max_requests`` bounds the pages this chain may request (the caller's per-invocation
        budget). When it stops the chain the rows read are kept, ``complete`` is False and
        ``capped`` is True. The upstream order inside a segment is not the caller's final sort
        order, so a segment is never cut by row count: a page of 20 rows still reads the whole
        segment, otherwise smaller codes on a later page would move between ``offset`` pages.
        A fatal failure (401/402/429) stops the dispatch of further pages: the pages already
        read are kept and the error is reported (``error`` / ``failed_page``), never cleared.
        """
        seen_ids: set[str] = set()  # event id + whole content: a revision is a new record
        records: list[dict[str, Any]] = []
        malformed = 0

        def absorb(page_records: list[dict[str, Any]]) -> int:
            """Absorb one page's records (the extractor already clipped them to the page's raw range)."""
            fresh = 0
            for item in page_records:
                key = _event_identity(item)
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                records.append(item)
                fresh += 1
            return fresh

        if max_requests is not None and max_requests <= 0:
            # No budget left: dispatch nothing (an unrequested page is a visible truncation).
            return FutuPageResult(records, 0, False, None, None, malformed, capped=True, attempts=0)
        try:
            data = await self.calendar_page(list(params), None)
        except Exception as exc:  # noqa: BLE001 — classified by the caller via status
            return FutuPageResult(records, 0, False, 0, exc, malformed, attempts=1)
        if not isinstance(data, dict):
            return FutuPageResult(
                records,
                0,
                False,
                0,
                SourceError("Futunn calendar returned an unexpected payload"),
                malformed,
                attempts=1,
            )
        first_total = _page_total(data)
        first_cap = min(FUTUNN_PAGE_SIZE, first_total) if first_total is not None else None
        try:
            page_records, malformed, first_positions = _extract_calendar_page(data, raw_cap=first_cap)
        except SourceError as exc:
            return FutuPageResult(records, 0, False, 0, exc, malformed, attempts=1)
        # The declared total counts raw entries: a malformed one still occupies its slot, and a broken
        # date group is not a slot at all (``positions_read`` is the honest measure).
        first_short = first_cap is not None and first_positions < first_cap
        absorb(page_records)
        has_more = _page_has_more(data)
        if has_more is None:
            error = SourceError("Futunn calendar page has no usable hasMore flag: the end of the chain is unconfirmed")
            return FutuPageResult(records, 1, False, 0, error, malformed, attempts=1)
        if first_short:
            # The first page delivered fewer rows than it declared while claiming more pages: the
            # offsets after it cannot cover the gap, so the range is unproven.
            error = SourceError("Futunn calendar first page has fewer rows than its declared total")
            return FutuPageResult(records, 1, False, 0, error, malformed, attempts=1)
        if not has_more:
            # ``hasMore=false`` on a page that cannot hold the declared total is a contradiction.
            if first_total is not None and first_total > FUTUNN_PAGE_SIZE:
                error = SourceError(f"Futunn calendar first page ends the chain but declares {first_total} rows")
                return FutuPageResult(records, 1, False, 0, error, malformed, attempts=1)
            return FutuPageResult(records, 1, True, None, None, malformed, attempts=1)

        total = _page_total(data)
        cursor_match = _SEQ_MARK_RE.match(str(data.get("seqMark") or ""))
        if total is not None and cursor_match and total > FUTUNN_PAGE_SIZE:
            first_next = cursor_match.group(2)
            expected_next = str(min(FUTUNN_PAGE_SIZE, total))
            if first_next.lstrip("0") != expected_next.lstrip("0") and first_next != expected_next:
                # The cursor jumps over offsets the first page did not cover: the gap can never be
                # filled by the pages that follow, so the range is unproven.
                error = SourceError(
                    f"Futunn calendar cursor skips to offset {first_next} but the first page covers "
                    f"0..{expected_next} of {total}"
                )
                return FutuPageResult(records, 1, False, 0, error, malformed, attempts=1)
        if total is not None and cursor_match and total > FUTUNN_PAGE_SIZE:
            # The pages the request budget allows, in offset order; a page limit never cuts rows
            # out of a segment (see the docstring), only the budget does — and then visibly.
            budget_pages = max_pages if max_requests is None else min(max_pages, max_requests)
            result = await self._parallel_pages(
                params,
                cursor_match.group(1),
                int(cursor_match.group(2)),
                total,
                budget_pages,
                records,
                absorb,
                malformed_first=malformed,
            )
            # Not every offset was requested: the chain stopped short of its end (integer math only:
            # the upstream ``total`` is never expanded into a list).
            first = int(cursor_match.group(2))
            all_pages = 1 + (total - first + FUTUNN_PAGE_SIZE - 1) // FUTUNN_PAGE_SIZE
            return replace(result, capped=budget_pages < all_pages)
        return await self._sequential_pages(
            params,
            str(data.get("seqMark") or ""),
            max_pages,
            records,
            absorb,
            malformed,
            max_requests=max_requests,
        )

    async def _parallel_pages(
        self,
        params: list[tuple[str, str]],
        cursor_day: str,
        first_offset: int,
        total: int,
        max_pages: int,
        records: list[dict[str, Any]],
        absorb: Callable[[list[dict[str, Any]]], int],
        malformed_first: int = 0,
    ) -> "FutuPageResult":
        """Fetch offsets ``first_offset .. total`` concurrently; every page keeps its own outcome."""
        # Lazy: ``total`` comes from the upstream payload (a bad value must not allocate a list of
        # millions of offsets); only the pages the budget allows are enumerated.
        wanted_pages = max(0, (total - first_offset + FUTUNN_PAGE_SIZE - 1) // FUTUNN_PAGE_SIZE)
        offsets = list(islice(range(first_offset, total, FUTUNN_PAGE_SIZE), max(0, max_pages - 1)))
        all_pages = 1 + wanted_pages
        semaphore = asyncio.Semaphore(FUTUNN_PAGE_CONCURRENCY)
        outcomes: dict[int, tuple[list[dict[str, Any]] | None, BaseException | None, int, bool | None, int]] = {}
        fatal = asyncio.Event()

        async def one(offset: int) -> None:
            async with semaphore:
                if fatal.is_set():
                    return  # a sibling was rate-limited / refused: do not dispatch this page
                try:
                    data = await self.calendar_page(list(params), f"{cursor_day}-{offset}")
                    # Each offset owns ``min(page size, total - offset)`` raw positions of the window.
                    page_records, page_malformed, page_positions = _extract_calendar_page(
                        data, raw_cap=min(FUTUNN_PAGE_SIZE, max(0, total - offset))
                    )
                    outcomes[offset] = (page_records, None, page_malformed, _page_has_more(data), page_positions)
                except Exception as exc:  # noqa: BLE001 — this page failed; its siblings are unaffected
                    outcomes[offset] = (None, exc, 0, None, 0)
                    if is_fatal(exc):
                        fatal.set()  # stop dispatching: the remaining offsets would be refused too

        await asyncio.gather(*(one(offset) for offset in offsets))

        malformed_total = malformed_first  # the first page is parsed by the caller: count its bad entries too
        first_error: BaseException | None = None
        failed_page: int | None = None
        fatal_error: BaseException | None = None
        fatal_page: int | None = None
        pages_ok = 1
        stalled: int | None = None  # a page that added nothing (a repeat: the offsets were wrong)
        still_more: int | None = None  # an end marker that disagrees with the enumeration
        short_tail: int | None = None  # an empty page before the declared ``total`` was reached
        for index, offset in enumerate(offsets, start=1):
            page_records, error, page_malformed, more, positions = outcomes.get(offset, (None, None, 0, None, 0))
            malformed_total += page_malformed
            if error is not None:
                if first_error is None:
                    first_error, failed_page = error, index
                # A rate limit / refusal behind an earlier benign failure still has to stop the
                # source: it is kept apart from the offset-ordered first error, never masked by it.
                if fatal_error is None and is_fatal(error):
                    fatal_error, fatal_page = error, index
                continue
            if page_records is None:
                continue  # never dispatched after a fatal sibling: counted below as not read
            expected = min(FUTUNN_PAGE_SIZE, max(0, total - offset))
            fresh = absorb(page_records)  # the extractor already clipped it to its own raw positions
            pages_ok += 1
            if page_records and fresh == 0 and stalled is None:
                stalled = index  # this offset answered only rows already read: the enumeration stalled
            if positions < expected and short_tail is None:
                # This offset owes ``expected`` rows of the declared total; a shorter page (empty or
                # partial) leaves a hole the following offsets cannot fill.
                short_tail = index
            if more is not None and not more and index < len(offsets) and still_more is None:
                still_more = index  # ``hasMore`` false before the last enumerated offset: the total lied
            if more and index == len(offsets) and still_more is None:
                still_more = index  # the last enumerated page says the chain continues past it
            if more is None and index == len(offsets) and still_more is None:
                still_more = index  # no end marker on the last page: the end of the chain is unconfirmed
        dispatched = 1 + sum(1 for offset in offsets if offset in outcomes)  # failures cost a request too
        if fatal_error is not None:
            # A rate limit / refusal outranks a page-progress diagnosis: the caller must stop the source.
            return FutuPageResult(
                records, pages_ok, False, fatal_page, fatal_error, malformed_total, attempts=dispatched
            )
        if first_error is not None:
            return FutuPageResult(
                records, pages_ok, False, failed_page, first_error, malformed_total, attempts=dispatched
            )
        if stalled is not None or still_more is not None or short_tail is not None:
            # The offsets did not tile the chain: a repeat proves the upstream answered a page already
            # read, and a final "hasMore" proves rows follow the last enumerated offset. Either way the
            # range cannot be reported as complete; the rows read are kept and the gap is named.
            # The page and the reason must come from the same diagnosis: pick the earliest page that
            # has one, then describe that one (mixing a page number with another page's cause misleads).
            diagnoses: list[tuple[int, str]] = []
            if stalled is not None:
                diagnoses.append((stalled, "repeated rows already read: the offset chain stalled"))
            if short_tail is not None:
                diagnoses.append((short_tail, "has fewer rows than its offset owes of the declared total"))
            if still_more is not None:
                diagnoses.append((still_more, "disagrees with the declared total: the end is unconfirmed"))
            page_index, cause = min(diagnoses, key=lambda item: item[0])
            reason = f"page {page_index} {cause}"
            return FutuPageResult(
                records,
                pages_ok,
                False,
                page_index,
                SourceError(f"Futunn calendar {reason}"),
                malformed_total,
                attempts=dispatched,
            )
        # ``complete`` only when the whole chain was requested and read; a page cap (the caller's
        # request budget) that stopped it short is reported through ``capped``.
        return FutuPageResult(
            records, pages_ok, 1 + len(offsets) >= all_pages, None, None, malformed_total, attempts=dispatched
        )

    async def _sequential_pages(
        self,
        params: list[tuple[str, str]],
        next_cursor: str,
        max_pages: int,
        records: list[dict[str, Any]],
        absorb: Callable[[list[dict[str, Any]]], int],
        malformed: int,
        *,
        max_requests: int | None = None,
    ) -> "FutuPageResult":
        """Cursor chain for responses without an offset cursor: follow ``seqMark`` until ``hasMore`` ends."""
        seen_cursors: set[str] = {next_cursor}
        limit_pages = max_pages if max_requests is None else min(max_pages, max_requests)
        dispatched = 1  # the caller's first page
        for page in range(1, limit_pages):
            dispatched += 1
            try:
                data = await self.calendar_page(list(params), next_cursor)
            except Exception as exc:  # noqa: BLE001 — classified by the caller via status
                return FutuPageResult(records, page, False, page, exc, malformed, attempts=dispatched)
            if not isinstance(data, dict):
                error = SourceError("Futunn calendar returned an unexpected payload")
                return FutuPageResult(records, page, False, page, error, malformed, attempts=dispatched)
            try:
                page_records, page_malformed, _positions = _extract_calendar_page(data)
            except SourceError as exc:
                return FutuPageResult(records, page, False, page, exc, malformed, attempts=dispatched)
            malformed += page_malformed
            before = len(records)
            absorb(page_records)
            has_more = _page_has_more(data)
            if has_more is None:
                error = SourceError(
                    "Futunn calendar page has no usable hasMore flag: the end of the chain is unconfirmed"
                )
                return FutuPageResult(records, page + 1, False, page, error, malformed, attempts=dispatched)
            if not has_more:
                return FutuPageResult(records, page + 1, True, None, None, malformed, attempts=dispatched)
            if page_records and len(records) == before:
                error = SourceError("Futunn calendar repeated a page under a new cursor")
                return FutuPageResult(records, page + 1, False, page, error, malformed, attempts=dispatched)
            next_cursor = str(data.get("seqMark") or "")
            if not next_cursor or next_cursor in seen_cursors:
                error = SourceError("Futunn calendar cursor stalled before the last page")
                return FutuPageResult(records, page + 1, False, page, error, malformed, attempts=dispatched)
            seen_cursors.add(next_cursor)
        error = SourceError(f"Futunn calendar exceeded {limit_pages} pages before the last page")
        return FutuPageResult(
            records, limit_pages, False, limit_pages, error, malformed, capped=True, attempts=dispatched
        )

    # -- news --------------------------------------------------------------

    async def fetch_news(
        self,
        query: str | None,
        limit: int | None,
        *,
        keyword: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Keyword news search (a current snapshot, filtered on the UTC day of a window).

        ``limit=None`` fetches the maximum page. ``keyword`` overrides the
        derived search term (the caller passes plain digits for HK/CN codes).
        """
        page_size = min(limit, _COMPANY_NEWS_MAX_PAGE_SIZE) if limit is not None else _COMPANY_NEWS_MAX_PAGE_SIZE
        search = keyword if keyword is not None else _to_futunn_news_keyword(query)
        params = {"keyword": search, "size": page_size, "sort_type": 2}
        if is_stopped():
            raise SourceError("Futunn news: source stopped, not dispatched")
        charge_active()  # one HTTP dispatch, one request
        try:
            async with httpx.AsyncClient(timeout=30.0, headers=_HEADERS) as client:
                response = await client.get("https://ai-news-search.futunn.com/news_search", params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Futunn news request failed: {type(exc).__name__}") from exc
        if response.is_error:
            raise SourceHttpError(
                f"Futunn news request failed: {response.status_code}", status_code=response.status_code
            )
        payload = _json_or_error(response, "Futunn news search")
        if isinstance(payload, dict) and payload.get("code") not in (None, 0):
            # HTTP 200 business error (e.g. invalid size): a failed request, never a valid empty response.
            raise SourceError(f"Futunn news search returned business error code={payload.get('code')}")
        records = _news_records_of(payload, "Futunn news search")
        news = _normalize_news_entries(records, query=query)
        news = _filter_news_window(news, start_date, end_date)
        return _limit_news(news, limit)

    async def fetch_world_news(
        self,
        limit: int | None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Chinese flash news (the latest page); the caller's window is applied on the UTC day."""
        page_size = min(limit, _WORLD_NEWS_MAX_PAGE_SIZE) if limit is not None else _WORLD_NEWS_MAX_PAGE_SIZE
        params = {"pageSize": page_size}
        if is_stopped():
            raise SourceError("Futunn flash list: source stopped, not dispatched")
        charge_active()  # one HTTP dispatch, one request
        try:
            async with httpx.AsyncClient(timeout=30.0, headers=_HEADERS) as client:
                response = await client.get("https://news.futunn.com/news-site-api/main/get-flash-list", params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Futunn world news request failed: {type(exc).__name__}") from exc
        if response.is_error:
            raise SourceHttpError(
                f"Futunn world news request failed: {response.status_code}", status_code=response.status_code
            )
        payload = _json_or_error(response, "Futunn flash list")
        if isinstance(payload, dict) and payload.get("code") not in (None, 0):
            raise SourceError(f"Futunn flash list returned business error code={payload.get('code')}")
        records = _flash_news_records_of(payload)
        news = _normalize_news_entries(records)
        news = _filter_news_window(news, start_date, end_date)
        return _limit_news(news, limit)


def _filter_news_window(
    news: list[dict[str, Any]], start_date: date | None, end_date: date | None
) -> list[dict[str, Any]]:
    """Keep rows whose UTC publication day lies in the closed window (either bound optional).

    The request's dropped-entry count (``NewsRows.dropped``) travels with the rows.
    """
    dropped = getattr(news, "dropped", 0)
    if not (start_date or end_date):
        return NewsRows(list(news), dropped)
    return NewsRows([item for item in news if _in_news_window(item, start_date, end_date)], dropped)


def _limit_news(news: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    return NewsRows(list(news[:limit]) if limit is not None else list(news), getattr(news, "dropped", 0))


def _in_news_window(item: dict[str, Any], start_date: date | None, end_date: date | None) -> bool:
    if item.get("date") is None:
        return False
    day = item["date"].astimezone(UTC).date()
    return (start_date is None or day >= start_date) and (end_date is None or day <= end_date)


def _futu_date(day: date) -> str:
    return day.strftime("%Y/%m/%d")


_CONTAINERS = (dict, list, tuple, set)


def _optional_value(*values: Any) -> Any:
    """First meaningful scalar value (None, exact "" and non-scalars skipped), else None.

    Missing and empty-string are both expressions of "no value" for optional
    calendar response fields, while falsy non-empty values such as
    ``star=0`` / ``consensus=0`` are real data and must survive. An object or
    array in a cell is malformed: treating it as missing keeps one broken cell
    from failing the whole result model (the plan: optional fields are null).
    """
    for value in values:
        if value is None or isinstance(value, _CONTAINERS):
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _text_value(*values: Any) -> str | None:
    """First meaningful scalar as text (``None`` when every candidate is missing)."""
    value = _optional_value(*values)
    return None if value is None else str(value).strip() or None


def _event_identity(item: dict[str, Any]) -> str:
    """Identity of one upstream calendar item: its event id **and** its whole content.

    Pages can repeat an event exactly (drop the copy) or repeat its id with a
    revised value (``actual`` 0 -> 1: keep both so the calendar merge can show
    the revision instead of losing it to the first value).
    """
    import json

    payload = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return f"{_event_id(item)}#{payload}"


def _event_id(item: dict[str, Any]) -> str:
    """Stable identity of a calendar item (``articleId`` / ``stockId``+timestamp / content hash).

    ``itemData`` may be ``null`` for a broken entry: the identity then falls back to the
    wrapper, and normalisation drops the item later — the chain itself never breaks on it.
    """
    wrapper = item if isinstance(item, dict) else {}
    data = wrapper.get("itemData")
    if not isinstance(data, dict):
        data = wrapper
    for key in ("articleId", "newsUniqueId"):
        if data.get(key):
            return str(data[key])
    identity = (data.get("stockMarket"), data.get("stockCode"), data.get("timestamp"), data.get("title"))
    if any(part for part in identity):
        return "|".join(str(part) for part in identity)
    return "|".join(str(wrapper.get(key)) for key in sorted(wrapper))


def futu_region_code(label: Any) -> str | None:
    """ISO code for Futu's region label (Traditional Chinese under ``clientLang=1``, English otherwise)."""
    from openbb_finance.models._merge import normalize_region

    text = str(label or "").strip()
    if not text:
        return None
    if text in _FUTU_REGION_LABELS:
        return _FUTU_REGION_LABELS[text]
    return normalize_region(text) or None


def _normalize_economic(item: dict[str, Any]) -> dict[str, Any]:
    data = item.get("itemData", item)
    # The event instant is the epoch ``timestamp`` (grouped by Futu under its UTC
    # date); the group key is a calendar label and would lose the time of day.
    # The event instant is the epoch ``timestamp``; a group key alone is a date
    # (kept as a date so it never takes part in minute matching).
    instant = _parse_calendar_datetime(data.get("timestamp") or data.get("time"))
    moment: datetime | date | None = instant or _parse_calendar_date(item.get(_CALENDAR_GROUP_DATE_KEY))
    star = _optional_value(data.get("star"), data.get("importance"))
    region = futu_region_code(_text_value(data.get("country"), data.get("region")))
    return {
        "date": moment,
        "country": region,
        "category": _text_value(data.get("itemName")),
        "event": _text_value(data.get("title"), data.get("event"), data.get("name")),
        "importance": str(star) if star is not None else None,
        "source": "futunn",
        "currency": _text_value(data.get("currency")),
        "unit": _text_value(data.get("unit")),
        # _optional_value skips only None and "" so a real consensus=0 wins.
        "consensus": _optional_value(data.get("consensus"), data.get("forecast")),
        "previous": _optional_value(data.get("previous")),
        "revised": None,
        "actual": _optional_value(data.get("actual")),
        "event_id": _event_id(item),
    }


def _normalize_earnings(item: dict[str, Any], *, market: str) -> dict[str, Any]:
    data = item.get("itemData", item)
    group_date = item.get(_CALENDAR_GROUP_DATE_KEY)
    report_date = _parse_calendar_date(group_date or data.get("date") or data.get("timestamp"))
    code = _text_value(data.get("stockCode")) or ""
    listing = (_text_value(data.get("stockMarket")) or "").upper() or None
    # The page can mix venues (an HK query answered SZ rows): the row's market comes from its own
    # upstream listing, and the caller filters on it, so a code never carries the wrong suffix/market.
    listing_market = MARKET_BY_LISTING.get(listing or "")
    return {
        "report_date": report_date,
        "symbol": _listing_symbol(code, listing),
        "name": _text_value(data.get("stockName")),
        "pub_type": _optional_value(data.get("pubType")),
        "change_ratio": _optional_value(data.get("changeRatio")),
        "change_price": _optional_value(data.get("changePrice")),
        "eps_actual": None,
        "eps_estimated": None,
        "revenue_actual": None,
        "revenue_estimated": None,
        "last_updated": None,
        "source": "futunn",
        "market": listing_market or market,
        "listing_market": listing,
        "event_id": _event_id(item),
    }


#: Library suffix of each mainland venue (the upstream names the exchange, so no code-prefix guess).
CN_SUFFIX_BY_LISTING: dict[str, str] = {"SH": "XSHG", "SZ": "XSHE"}


def _listing_symbol(code: str, listing: str | None) -> str | None:
    """Library symbol with the listing suffix and leading zeros kept (``00700.HK``, ``000001.XSHE``).

    The suffix comes from the upstream ``stockMarket`` (``SH`` -> ``.XSHG``, ``SZ`` -> ``.XSHE``):
    inferring it from the code prefix would collapse two different listings of one code.
    """
    if not code:
        return None
    if listing == "HK":
        return f"{code}.HK"
    suffix = CN_SUFFIX_BY_LISTING.get(listing or "")
    if suffix:
        return f"{code}.{suffix}"
    return code


def _page_has_more(data: dict[str, Any]) -> bool | None:
    """The page's ``hasMore`` flag: ``True``/``False``, or ``None`` when it cannot be trusted.

    Only the spellings the endpoint has been seen to use count: a JSON boolean
    and the integers ``0``/``1`` (also as strings). ``null``, ``""`` or any
    other value leaves the end of the chain **unconfirmed**, so the caller
    reports it instead of silently truncating.
    """
    raw = data.get("hasMore")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return raw == 1
    if isinstance(raw, str) and raw.strip() in ("0", "1"):
        return raw.strip() == "1"
    return None


def _extract_calendar_records(data: Any) -> list[dict[str, Any]]:
    """Flatten ``data.list`` (``{group_date: [items]}`` or a flat list), dropping non-object entries."""
    return _extract_calendar_page(data)[0]


def _json_or_error(response: "httpx.Response", what: str) -> Any:
    """The JSON body; an empty or non-JSON body is a failed request (seen live under rate limiting).

    A 200 with an empty/HTML body is how the endpoint sheds load: it must surface as that page's
    failure (``SourceError``) so the chain keeps its other pages, never as a JSON error that
    takes the whole command down.
    """
    try:
        return response.json()
    except ValueError as exc:
        body = (response.text or "")[:60].replace("\n", " ")
        raise SourceError(f"{what} returned a non-JSON body ({len(response.text or '')} bytes: {body!r})") from exc


def _page_total(data: dict[str, Any]) -> int | None:
    """The window's row count as the first page declares it (``total``), else ``None``.

    A negative or non-integer value is not a count: it is discarded here so it can never become a
    slice bound (``rows[:-1]`` would silently drop the page's last valid row).
    """
    raw = data.get("total")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _is_event_wrapper(item: Any) -> bool:
    """A calendar entry is an object whose ``itemData`` (when present) is itself an object."""
    if not isinstance(item, dict):
        return False
    return "itemData" not in item or isinstance(item["itemData"], dict)


def _extract_calendar_page(data: Any, raw_cap: int | None = None) -> tuple[list[dict[str, Any]], int, int]:
    """``(records, malformed_count, positions_read)`` of a calendar page.

    A structure that is neither documented shape raises, so the page counts as
    failed instead of "legitimately empty" (``{"list": {"2026-11-20": 42}}`` hid
    a whole day behind an empty result otherwise). Entries inside a valid page
    that are not objects (``null``, scalars) are dropped and **counted**, so the
    caller reports them while the page's valid events survive.

    ``raw_cap`` clips the page to the raw positions its offset covers *before* validation: a
    malformed entry still occupies its slot in the declared total, so dropping it first would
    shift the boundary and pull a next-day row into the answer (or blame an overflow row as lost).
    ``positions_read`` counts the raw slots consumed — a broken date group is a dropped entry, not a
    read position, so the caller's short-page check never mistakes it for a delivered row.
    """
    if not isinstance(data, dict):
        raise SourceError("Futunn calendar page is not an object")
    if "list" not in data:
        raise SourceError("Futunn calendar page has no 'list' (a missing list is a failed page, not an empty one)")
    records = data["list"]
    remaining = [raw_cap] if raw_cap is not None else None  # the raw positions still owed
    consumed = [0]  # raw positions actually read (a broken container is not one of them)

    def take(items: list[Any]) -> list[Any]:
        if remaining is None:
            consumed[0] += len(items)  # no cap: every entry of the page is within range
            return items
        if remaining[0] <= 0:
            return []
        head = items[: remaining[0]]
        remaining[0] -= len(head)
        consumed[0] += len(head)
        return head

    if isinstance(records, dict):
        out: list[dict[str, Any]] = []
        malformed = 0
        for group_date, items in records.items():
            if remaining is not None and remaining[0] <= 0:
                break  # the page's raw positions are exhausted: the rest is next-day overflow
            if not isinstance(items, list):
                # One broken group must not cost the page's other dates their valid events. It is a
                # dropped *entry*, never a read position: counting it as one would let it stand in for
                # a row that was never delivered (hiding a short page).
                malformed += 1
                continue
            for item in take(items):
                if _is_event_wrapper(item):
                    out.append({**item, _CALENDAR_GROUP_DATE_KEY: group_date})
                else:
                    malformed += 1  # a non-object, or a wrapper whose itemData is null/a scalar: no event
        if malformed and not out:
            raise SourceError("Futunn calendar page holds no event objects")
        return out, malformed, consumed[0]
    if isinstance(records, list):
        clipped = take(records)
        kept = [item for item in clipped if _is_event_wrapper(item)]
        if clipped and not kept:
            raise SourceError("Futunn calendar page holds no event objects")
        return kept, len(clipped) - len(kept), consumed[0]
    raise SourceError(f"Futunn calendar 'list' has an unexpected shape: {type(records).__name__}")


class NewsRows(list):
    """Normalised news rows of one request, carrying how many non-article entries that request dropped."""

    def __init__(self, rows: list[dict[str, Any]], dropped: int = 0) -> None:
        super().__init__(rows)
        self.dropped = dropped


def _news_records_of(payload: Any, what: str) -> list[Any]:
    """The record list of a news-search payload.

    Shapes the endpoint has used: ``data: [...]`` (current) and a top-level ``list: [...]``
    (the repository's original adapter read it), plus a no-hit answer of ``code=0`` with no
    record container at all. A container that is present but not a list, or an object without
    any known record key, is an unsupported shape: a failed request, never an empty page.
    """
    if not isinstance(payload, dict):
        raise SourceError(f"{what} returned an unexpected payload ({type(payload).__name__})")
    if "data" in payload:
        container: Any = payload["data"]
    elif "list" in payload:
        container = payload["list"]
    else:
        return []  # the no-hit shape: code=0 without any record container
    if container is None and "data" in payload:
        return []  # data: null is the documented empty answer
    if isinstance(container, list):
        return container
    raise SourceError(f"{what} returned {type(container).__name__} instead of a record list")


def _flash_news_records_of(payload: Any) -> list[Any]:
    """The record list of a flash-list payload (``data.news`` / ``data.data.news`` / ``data.list`` / ``data``)."""
    what = "Futunn flash list"
    if not isinstance(payload, dict):
        raise SourceError(f"{what} returned an unexpected payload ({type(payload).__name__})")
    data = payload.get("data", payload)
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        raise SourceError(f"{what} returned {type(data).__name__} instead of a record list")
    nested = data.get("data")
    container = nested.get("news") if isinstance(nested, dict) else data.get("news", data.get("list"))
    if container is None:
        # No record key at all (an empty object included): the page told us nothing about where
        # its records are, so it is reported rather than shown as "no news".
        raise SourceError(f"{what} has no record list under the keys it answered with ({sorted(data)[:4]})")
    if not isinstance(container, list):
        raise SourceError(f"{what} returned {type(container).__name__} instead of a record list")
    return container


def _normalize_news_entries(records: list[Any], *, query: str | None = None) -> NewsRows:
    """Normalise the object entries; count the rest; a row without a publication instant is dropped too.

    Both counts belong to *this* request (returned with its rows, never kept on the adapter), and a
    ``date=None`` row never reaches the merge — undated, it would sort first and could spend the
    caller's ``limit`` on nothing.
    """
    rows: list[dict[str, Any]] = []
    dropped = 0
    for item in records:
        if not isinstance(item, dict):
            dropped += 1
            continue
        row = _normalize_news(item, query=query)
        if row.get("date") is None:
            dropped += 1
            continue
        rows.append(row)
    return NewsRows(rows, dropped)


def _parse_calendar_datetime(value: Any) -> datetime | None:
    """Event instant: epoch seconds decoded as UTC (Futu groups by the UTC day)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), tzinfo=UTC)
    text = str(value)
    if text.isdigit():
        timestamp = int(text)
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        return datetime.fromtimestamp(timestamp, tz=UTC)
    try:
        parsed = datetime.fromisoformat(text.replace("/", "-").replace("Z", "+00:00"))
    except ValueError:
        return None
    # A naive calendar label means UTC here (Futu groups by the UTC day), so it
    # is attached to UTC directly instead of going through the host time zone.
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _parse_calendar_date(value: Any) -> date | None:
    """Report date as Futu groups it (``YYYY/MM/DD``), independent of the epoch instant."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    if text.isdigit():
        return _parse_calendar_datetime(text).date()  # type: ignore[union-attr]
    try:
        return datetime.fromisoformat(text.replace("/", "-").replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _normalize_news(item: dict[str, Any], query: str | None = None) -> dict[str, Any]:
    """Futu news row. ``symbols`` carries only tags the provider attached (never the query code)."""
    del query  # the query code is a search term, not a provider tag
    date_value = item.get("date") or item.get("time") or item.get("publish_time")
    parsed = _parse_news_datetime(date_value)
    symbols = item.get("symbols") or item.get("relatedStocks") or item.get("quote") or []
    return {
        "date": parsed,
        "title": _clean_text(_text_value(item.get("title"), item.get("news_title"), item.get("content")) or ""),
        "author": _text_value(item.get("author")),
        "excerpt": _text_value(item.get("summary"), item.get("excerpt")),
        "body": _text_value(item.get("content")),
        "url": _text_value(item.get("url"), item.get("link"), item.get("detailUrl")) or "",
        "symbols": _normalize_symbols(symbols),
        "source": "futunn",
        "publisher": _clean_text(_text_value(item.get("source"), item.get("media"), item.get("publisher")) or "")
        or None,
    }


def _parse_news_datetime(value: Any) -> datetime | None:
    """Publication instant as UTC; a missing or unparseable value is ``None`` (the fetcher drops it —
    an unknown time is never stamped "now" and surfaced as the latest news)."""
    if isinstance(value, datetime):
        return _to_utc(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.isdigit():
            timestamp = int(text)
            if timestamp > 10_000_000_000:
                timestamp //= 1000
            return datetime.fromtimestamp(timestamp, tz=UTC)
        # Normalise to UTC here: the window filter compares UTC days, and an offset print that cannot
        # exist in UTC (``9999-12-31T23:59:59-05:00``) must take the no-instant path now instead of
        # overflowing later and taking the page's other articles with it.
        return _to_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except (ValueError, OverflowError, OSError):
        return None


def _to_utc(moment: datetime) -> datetime:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


def _clean_text(value: str) -> str:
    return unescape(_HTML_TAG_RE.sub("", value)).strip()


def _normalize_symbols(value: Any) -> str | None:
    symbols: list[str] = []
    if isinstance(value, str):
        symbols = [_normalize_news_symbol(value)]
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                symbols.append(_normalize_news_symbol(item))
            elif isinstance(item, dict):
                symbol = item.get("symbol") or item.get("stockCode") or item.get("code") or item.get("name")
                if symbol:
                    symbols.append(_normalize_news_symbol(str(symbol)))
    return ",".join(dict.fromkeys(symbols)) or None


def _to_futunn_news_keyword(query: str | None) -> str:
    """HK / CN codes are searched by their plain digits (``00700``), keeping leading zeros."""
    if not query:
        return ""
    code, suffix = query.strip().upper().partition(".")[0], query.strip().upper().partition(".")[2]
    if suffix == "HK" and code.isdigit():
        return code
    return cn_plain_symbol(query) or query.strip().upper()


def _normalize_news_symbol(symbol: str) -> str:
    return to_openbb_symbol(symbol)
