"""Registry data source for ConvexValue (news, economic calendar, earnings calendar).

:mod:`openbb_finance.sources.convexvalue` keeps the bare request helpers the
Dashboard calls. This module adds the registry contract on top: single-request
adapters (one page) that the paging drivers in :mod:`openbb_finance.models._paging`
loop, plus the row normalizers. ``ConvexValueHttpError`` carries the HTTP
status so a 401/402/429 stops every further request of this source.
"""

from __future__ import annotations

import os
from datetime import date, timezone
from datetime import datetime as _datetime
from typing import Any

from openbb_finance.sources import convexvalue as _cv

#: Page sizes (``models._windows`` is the source of truth; re-exported for adapters).
FMP_NEWS_PAGE_SIZE = 250

_FMP_TIMEZONE = timezone.utc


class ConvexValueSource:
    """FMP through the ConvexValue proxy."""

    name = "convexvalue"

    def __init__(self, config: Any) -> None:
        self.api_key = (getattr(config, "api_key", None) or "").strip() or None
        self.enabled = bool(getattr(config, "enabled", True)) and bool(_api_key_available(self.api_key))

    def supports(self, market: Any, data_type: str, **kwargs: Any) -> bool:  # noqa: ARG002
        return data_type in {"news", "calendar", "earnings"}

    # -- news: one page ---------------------------------------------------

    async def fetch_news_page(
        self,
        symbols: str | None,
        *,
        start: date,
        end: date,
        page: int,
        latest: bool = False,
        feed: str = "stock",
    ) -> list[dict[str, Any]]:
        """One page of an FMP symbol news feed: ``news/<feed>`` (dated, ``symbols``) or ``news/<feed>-latest``.

        ``feed`` is ``stock`` (default) or ``press-releases``. FMP buckets
        articles by **America/New_York** dates, so the caller passes New-York
        dates that cover the UTC window and filters rows on the UTC instant
        afterwards (``normalize_fmp_news`` converts).
        """
        if latest:
            return await self.fetch_latest_page(f"news/{feed}-latest", start, end, page)
        endpoint = f"news/{feed}"
        payload = await _cv.fetch_fmp(
            endpoint,
            **{"symbols": symbols, "from": _iso(start), "to": _iso(end), "page": page, "limit": FMP_NEWS_PAGE_SIZE},
        )
        return _rows(payload, endpoint, transform=normalize_fmp_news)

    async def fetch_world_news_page(
        self, *, start: date | None, end: date | None, page: int, feed: str = "general"
    ) -> list[dict[str, Any]]:
        """One page of a world feed: ``news/<feed>-latest`` (``general`` / ``forex`` / ``crypto``).

        ``forex`` and ``crypto`` accept an optional ``symbols`` (the command passes it as the query symbol).
        """
        return await self.fetch_latest_page(f"news/{feed}-latest", start, end, page)

    async def fetch_world_feed_page(
        self, *, feed: str, symbols: str | None, start: date | None, end: date | None, page: int
    ) -> list[dict[str, Any]]:
        """One page of a forex / crypto feed.

        With ``symbols`` (a pair such as ``EURUSD`` / ``BTCUSD``): ``news/<feed>`` (the dated symbol feed,
        ``symbols`` + ``from``/``to``). Without: ``news/<feed>-latest`` (the whole market's latest page).
        """
        if not symbols:
            return await self.fetch_latest_page(f"news/{feed}-latest", start, end, page)
        if start is None or end is None:
            raise ValueError(f"news/{feed} with symbols needs both from and to dates")
        endpoint = f"news/{feed}"
        payload = await _cv.fetch_fmp(
            endpoint,
            **{"symbols": symbols, "from": _iso(start), "to": _iso(end), "page": page, "limit": FMP_NEWS_PAGE_SIZE},
        )
        return _rows(payload, endpoint, transform=normalize_fmp_news)

    async def fetch_fmp_articles_page(self, *, page: int) -> list[dict[str, Any]]:
        """One page of ``fmp-articles`` (FMP's own editorial articles; undated, newest first)."""
        payload = await _cv.fetch_fmp("fmp-articles", page=page, limit=FMP_NEWS_PAGE_SIZE)
        return _rows(payload, "fmp-articles", transform=normalize_fmp_article)

    async def fetch_latest_page(
        self, endpoint: str, start: date | None, end: date | None, page: int
    ) -> list[dict[str, Any]]:
        """One page of a ``*-latest`` feed.

        With New-York ``from``/``to`` (a dated query) the feed answers only
        that window. With **no** dates it answers its true latest page — and
        the window filters it *before* paging: live, on 2026-11-28,
        ``general-latest?from=2026-11-27&to=2026-11-28`` returned 61 rows
        while the undated page held 250, 189 of them absent from the dated
        answer. So the undated snapshot sends no bounds at all.
        """
        body: dict[str, Any] = {"page": page, "limit": FMP_NEWS_PAGE_SIZE}
        if start is not None and end is not None:
            body.update({"from": _iso(start), "to": _iso(end)})
        payload = await _cv.fetch_fmp(endpoint, **body)
        return _rows(payload, endpoint, transform=normalize_fmp_news)

    # -- economic calendar: one segment page ------------------------------

    async def fetch_economic_calendar_page(
        self, *, start: date, end: date, page: int, country: str | None = None
    ) -> list[dict[str, Any]]:
        """One page of FMP ``economic-calendar`` for a date segment (dates are UTC)."""
        payload = await _cv.fetch_fmp(
            "economic-calendar",
            **{"from": _iso(start), "to": _iso(end), "page": page, "country": country},
        )
        return _rows(payload, "economic-calendar", transform=normalize_fmp_economic_event)

    # -- earnings calendar: one segment page ------------------------------

    async def fetch_earnings_calendar_page(self, *, start: date, end: date, page: int) -> list[dict[str, Any]]:
        payload = await _cv.fetch_fmp("earnings-calendar", **{"from": _iso(start), "to": _iso(end), "page": page})
        return _rows(payload, "earnings-calendar", transform=normalize_fmp_earnings)

    # -- reference catalogues ---------------------------------------------

    async def fetch_available_exchanges(self) -> list[dict[str, Any]]:
        """FMP ``available-exchanges``: ``countryCode`` + ``symbolSuffix`` per exchange."""
        payload = await _cv.fetch_fmp("available-exchanges")
        return _rows(payload, "available-exchanges")

    async def fetch_profile(self, symbol: str) -> dict[str, Any] | None:
        payload = await _cv.fetch_fmp("profile", symbol=symbol)
        rows = _rows(payload, "profile")
        return rows[0] if rows else None  # a mixed page keeps its valid row

    # -- search and directories ------------------------------------------------

    async def fetch_equity_search(self, query: str, is_symbol: bool | None = None) -> list[dict[str, Any]]:
        """FMP ``search-symbol`` (``is_symbol``) or ``search-name``; the upstream caps a page at 500 rows.

        An empty query is skipped (returns ``[]`` without a request): the search endpoints answer the
        whole directory for a blank keyword, which the plain search mode must never pull.
        """
        text = (query or "").strip()
        if not text:
            return []
        endpoint = "search-symbol" if is_symbol else "search-name"
        payload = await _cv.fetch_fmp(endpoint, query=text, limit=SEARCH_PAGE_SIZE)
        return _rows(payload, endpoint, transform=_search_row)

    async def fetch_directory(self, kind: str) -> list[dict[str, Any]]:
        """The whole ``stock-list`` / ``etf-list`` snapshot.

        The endpoints ignore ``limit`` and answer tens of thousands of rows.
        """
        endpoint = "stock-list" if kind == "stock" else "etf-list"
        payload = await _cv.fetch_fmp(endpoint)
        return _rows(payload, endpoint, transform=_directory_row)

    async def fetch_index_list(self) -> list[dict[str, Any]]:
        """FMP ``index-list`` (429 rows live): ``symbol`` / ``name`` / ``exchange`` / ``currency``."""
        payload = await _cv.fetch_fmp("index-list")
        return _rows(payload, "index-list")


def _iso(day: date) -> str:
    return day.isoformat()


class ConvexValuePayloadError(_cv.ConvexValueError):
    """The endpoint answered 200 with something other than the documented JSON array."""


class ConvexValueMixedRows(ConvexValuePayloadError):
    """A page mixed valid rows with malformed ones: the valid rows are kept, the bad ones are a reported gap.

    ``rows`` are the valid rows in their upstream order; ``bad`` counts the malformed entries.
    """

    def __init__(self, endpoint: str, rows: list[dict[str, Any]], bad: int) -> None:
        super().__init__(f"FMP endpoint {endpoint} returned {bad} malformed row(s) among {len(rows) + bad}")
        self.rows = rows
        self.bad = bad


def _rows(payload: Any, endpoint: str, transform: Any = None) -> list[dict[str, Any]]:
    """FMP stable endpoints answer with a JSON array; any other shape is a failed request.

    An error object (``{"Error Message": ...}``) or a string must never be
    mistaken for an empty page: that would silently report "nothing here". A
    page mixing valid and malformed rows raises :class:`ConvexValueMixedRows`
    carrying its valid rows — already passed through *transform*, so the rows
    the driver keeps are exactly the rows a clean page would have produced.
    *endpoint* names the CV path (for the identifying-field check and the messages).
    """
    from openbb_finance.models._fmp import payload_rows

    return payload_rows(payload, endpoint, strict=True, transform=transform)


#: ``search-symbol`` / ``search-name`` cap one page at 500 rows (live, 2026-11-30); beyond it the total is unknown.
SEARCH_PAGE_SIZE = 500


def _search_row(row: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": row.get("symbol"), "name": row.get("name") or row.get("companyName"), "source": "convexvalue"}


def _directory_row(row: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": row.get("symbol"), "name": row.get("name") or row.get("companyName"), "source": "convexvalue"}


def _api_key_available(config_key: str | None) -> bool:
    """The live env var wins (``convexvalue._get_api_key`` precedence)."""
    return bool((os.environ.get("CV_API_KEY") or "").strip() or config_key)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _number(value: Any) -> float | int | str | None:
    """Keep numbers as given (``0`` is data); null, empty and non-numeric strings (``N/A``) mean missing.

    A string that is not a number would fail the result model's validation and
    turn one bad cell into a whole-command failure, so it is read as "missing"
    here (the plan: optional fields are null when absent).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text) if any(c in text for c in ".eE") else int(text)
    except ValueError:
        return None


def normalize_fmp_news(row: dict[str, Any]) -> dict[str, Any]:
    """FMP article -> news row.

    ``publishedDate`` carries an explicit offset on some feeds and none on
    others: an offset is honoured, an offset-free print is America/New_York
    (DST included). An unparseable print yields ``date=None``, which the
    fetcher drops (a row that cannot be placed on a UTC day cannot be
    filtered honestly).
    """
    from openbb_finance.models._windows import new_york_naive_as_utc

    moment = new_york_naive_as_utc(str(row.get("publishedDate") or ""))
    return {
        "date": moment,
        "title": str(row.get("title") or ""),
        "author": _text(row.get("publisher")),
        "excerpt": _text(row.get("text")),
        "body": None,
        "images": _text(row.get("image")),
        "url": _text(row.get("url")) or "",
        "symbols": _text(row.get("symbol")),
        "source": "convexvalue",
        "publisher": _text(row.get("publisher")),
    }


def normalize_fmp_article(row: dict[str, Any]) -> dict[str, Any]:
    """``fmp-articles`` row -> news row (``date/link/content/author/image/site`` -> the standard names).

    The article feed prints ``date`` without an offset (live: ``2026-11-27 17:00:37``); the plan fixes the
    convention for this stream: an offset-free stamp is America/New_York (disclosed in the command notes).
    ``content`` is the article body (HTML); ``tickers`` is ``NASDAQ:TSLA``-style and is kept as ``symbols``.
    """
    from openbb_finance.models._windows import new_york_naive_as_utc

    moment = new_york_naive_as_utc(str(row.get("date") or ""))
    tickers = _text(row.get("tickers"))
    if tickers:
        tickers = ",".join(part.split(":")[-1] for part in tickers.split(","))
    return {
        "date": moment,
        "title": str(row.get("title") or ""),
        "author": _text(row.get("author")),
        "excerpt": None,
        "body": _text(row.get("content")),
        "images": _text(row.get("image")),
        "url": _text(row.get("link")) or "",
        "symbols": tickers,
        "source": "convexvalue",
        "publisher": _text(row.get("site")),
    }


def normalize_fmp_economic_event(row: dict[str, Any]) -> dict[str, Any]:
    """FMP calendar row -> calendar row.

    ``date`` is printed in UTC by the endpoint (FMP FAQ: "The Time Zone for
    the Economic Calendar events is UTC"). Speeches and holidays carry null
    values and are kept, as are pending releases (``actual`` null).

    A **date-only** print keeps day granularity (a ``date``, not midnight): it
    is a day-long event (holiday, rate banner), so it must never minute-match a
    real event that happens to be published at 00:00 UTC.
    """
    raw_date = str(row.get("date") or "").strip()
    parsed = parse_utc(raw_date)
    moment: _datetime | date | None = parsed
    if parsed is not None and len(raw_date) == 10:  # "YYYY-MM-DD": no time of day supplied
        moment = parsed.date()
    return {
        "date": moment,
        "country": _text(row.get("country")),
        "category": None,
        "event": _text(row.get("event")),
        "importance": _text(row.get("impact")),
        "source": "convexvalue",
        "currency": _text(row.get("currency")),
        "unit": _text(row.get("unit")),
        "consensus": _number(row.get("estimate")),
        "previous": _number(row.get("previous")),
        "revised": None,
        "actual": _number(row.get("actual")),
    }


def normalize_fmp_earnings(row: dict[str, Any]) -> dict[str, Any]:
    """FMP earnings row -> library row. ``eps_consensus`` mirrors ``eps_estimated`` (standard-model name)."""
    estimated = _number(row.get("epsEstimated"))
    return {
        "report_date": str(row.get("date") or "")[:10] or None,
        "symbol": _text(row.get("symbol")),
        "eps_actual": _number(row.get("epsActual")),
        "eps_estimated": estimated,
        "eps_consensus": estimated,
        "eps_previous": None,  # the stable FMP calendar dropped the previous-period EPS
        "revenue_actual": _number(row.get("revenueActual")),
        "revenue_estimated": _number(row.get("revenueEstimated")),
        "last_updated": str(row.get("lastUpdated") or "")[:10] or None,
        "source": "convexvalue",
    }


def parse_utc(text: str) -> _datetime | None:
    """``YYYY-MM-DD[ HH:MM[:SS]]`` printed in UTC -> aware UTC datetime."""
    from openbb_finance.models._windows import parse_naive_datetime

    parsed = parse_naive_datetime(text)
    return parsed.replace(tzinfo=_FMP_TIMEZONE) if parsed else None
