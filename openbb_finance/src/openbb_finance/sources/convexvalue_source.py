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
        self, symbols: str | None, *, start: date, end: date, page: int, latest: bool = False
    ) -> list[dict[str, Any]]:
        """One page of FMP ``news/stock`` (``symbols``) or ``news/stock-latest``.

        FMP buckets articles by **America/New_York** dates, so the caller
        passes New-York dates that cover the UTC window and filters rows on
        the UTC instant afterwards (``normalize_fmp_news`` converts).
        """
        if latest:
            return await self.fetch_latest_page("news/stock-latest", start, end, page)
        payload = await _cv.fetch_fmp(
            "news/stock",
            **{"symbols": symbols, "from": _iso(start), "to": _iso(end), "page": page, "limit": FMP_NEWS_PAGE_SIZE},
        )
        return [normalize_fmp_news(row) for row in _rows(payload)]

    async def fetch_world_news_page(self, *, start: date | None, end: date | None, page: int) -> list[dict[str, Any]]:
        return await self.fetch_latest_page("news/general-latest", start, end, page)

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
        return [normalize_fmp_news(row) for row in _rows(payload)]

    # -- economic calendar: one segment page ------------------------------

    async def fetch_economic_calendar_page(
        self, *, start: date, end: date, page: int, country: str | None = None
    ) -> list[dict[str, Any]]:
        """One page of FMP ``economic-calendar`` for a date segment (dates are UTC)."""
        payload = await _cv.fetch_fmp(
            "economic-calendar",
            **{"from": _iso(start), "to": _iso(end), "page": page, "country": country},
        )
        return [normalize_fmp_economic_event(row) for row in _rows(payload)]

    # -- earnings calendar: one segment page ------------------------------

    async def fetch_earnings_calendar_page(self, *, start: date, end: date, page: int) -> list[dict[str, Any]]:
        payload = await _cv.fetch_fmp("earnings-calendar", **{"from": _iso(start), "to": _iso(end), "page": page})
        return [normalize_fmp_earnings(row) for row in _rows(payload)]

    # -- reference catalogues ---------------------------------------------

    async def fetch_available_exchanges(self) -> list[dict[str, Any]]:
        """FMP ``available-exchanges``: ``countryCode`` + ``symbolSuffix`` per exchange."""
        payload = await _cv.fetch_fmp("available-exchanges")
        return _rows(payload)

    async def fetch_profile(self, symbol: str) -> dict[str, Any] | None:
        payload = await _cv.fetch_fmp("profile", symbol=symbol)
        rows = _rows(payload)
        return rows[0] if rows else None


def _iso(day: date) -> str:
    return day.isoformat()


class ConvexValuePayloadError(_cv.ConvexValueError):
    """The endpoint answered 200 with something other than the documented JSON array."""


def _rows(payload: Any) -> list[dict[str, Any]]:
    """FMP stable endpoints answer with a JSON array; any other shape is a failed request.

    An error object (``{"Error Message": ...}``) or a string must never be
    mistaken for an empty page: that would silently report "nothing here".
    """
    if isinstance(payload, list):
        rows = [row for row in payload if isinstance(row, dict)]
        if not rows and payload:  # e.g. [42]: a page of non-objects is not "nothing here"
            raise ConvexValuePayloadError(f"FMP endpoint returned {len(payload)} non-object row(s) instead of records")
        return rows
    raise ConvexValuePayloadError(
        f"FMP endpoint returned {type(payload).__name__} instead of a list: {str(payload)[:120]}"
    )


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
