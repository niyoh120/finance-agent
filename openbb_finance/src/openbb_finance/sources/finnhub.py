"""Finnhub news data source.

Two endpoints, both keyed by the Finnhub API token:

- ``/company-news?symbol=&from=&to=`` — articles Finnhub tagged with the
  security (``related``), filterable by date (inclusive, UTC days);
- ``/news?category=general`` — the latest ~100 general headlines; a current
  snapshot with no history (the caller filters it on the UTC day).

``datetime`` is epoch seconds decoded as UTC.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from openbb_finance.config import SourceConfig
from openbb_finance.sources.base import DataType, Market, SourceError, SourceHttpError, SourceSkippedError

_DEFAULT_COMPANY_NEWS_DAYS = 7
UTC = timezone.utc


class FinnhubSource:
    name = "finnhub"

    def __init__(self, config: SourceConfig) -> None:
        self.api_key = config.api_key
        # Finnhub requires an API key; skip the source when none is configured.
        self.enabled = config.enabled and bool(self.api_key)
        self.base_url = (config.base_url or "https://finnhub.io/api/v1").rstrip("/")

    def supports(self, market: Market, data_type: DataType, **kwargs: Any) -> bool:
        del kwargs
        return data_type == "news" and market in {"us", "global"}

    # -- company news -----------------------------------------------------

    async def fetch_news(
        self,
        query: str | None,
        limit: int | None,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Company news for ``query`` in the closed ``[start_date, end_date]`` window.

        Defaults to the week ending today (UTC). ``limit=None`` keeps every record.
        """
        if not query:
            return []
        end = end_date or datetime.now(UTC).date()
        start = start_date or end - timedelta(days=_DEFAULT_COMPANY_NEWS_DAYS - 1)
        records = await self._get(
            "/company-news",
            {
                "symbol": query.strip().upper(),
                "from": start.isoformat(),
                "to": end.isoformat(),
            },
        )
        records = _require_list(records)
        news = [_normalize_news(item) for item in records if isinstance(item, dict)]
        # A row without an instant can never be placed in a window: drop it here, always.
        news = [item for item in news if item["date"] is not None]
        news = [item for item in news if start <= item["date"].astimezone(UTC).date() <= end]
        return news[:limit] if limit is not None else news

    # -- world news -------------------------------------------------------

    async def fetch_world_news(
        self,
        limit: int | None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Latest general headlines (a snapshot); the caller's window is applied on the UTC day."""
        records = await self._get("/news", {"category": "general"})
        records = _require_list(records)
        news = [_normalize_news(item) for item in records if isinstance(item, dict)]
        news = [item for item in news if item["date"] is not None]  # never a row without an instant
        if start_date or end_date:
            news = [
                item
                for item in news
                if (start_date is None or item["date"].astimezone(UTC).date() >= start_date)
                and (end_date is None or item["date"].astimezone(UTC).date() <= end_date)
            ]
        return news[:limit] if limit is not None else news

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        if not self.api_key:
            raise SourceSkippedError("Finnhub API key is required")
        from openbb_finance.models._paging import charge_active, is_stopped

        if is_stopped():
            raise SourceError("Finnhub: source stopped, not dispatched")
        charge_active()  # one HTTP dispatch, one request
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(
                    f"{self.base_url}{path}",
                    params={**params, "token": self.api_key},
                )
        except httpx.HTTPError as exc:
            raise SourceError(f"Finnhub request failed: {type(exc).__name__}") from exc
        if response.is_error:
            raise SourceHttpError(f"Finnhub request failed: {response.status_code}", status_code=response.status_code)
        return response.json()


def _require_list(payload: object) -> list[dict[str, Any]]:
    """A Finnhub news answer must be a list; an error object is a failed request, never an empty page."""
    if not isinstance(payload, list):
        raise SourceError(f"unexpected Finnhub news payload: {type(payload).__name__}")
    return payload  # type: ignore[return-value]


def _text(value: Any) -> str | None:
    """A text cell; an object/array in that position is malformed and reads as missing."""
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return None
    text = str(value).strip()
    return text or None


def _normalize_news(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": _parse_datetime(item.get("datetime")),
        "title": _text(item.get("headline")) or "",
        "author": _text(item.get("source")),
        "excerpt": _text(item.get("summary")),
        "body": None,
        "images": _text(item.get("image")),
        "url": _text(item.get("url")) or "",
        "symbols": _text(item.get("related")),
        "source": "finnhub",
        "publisher": _text(item.get("source")),
    }


def _parse_datetime(value: Any) -> datetime | None:
    """Finnhub ``datetime`` is epoch seconds (UTC). A missing or unparseable instant is ``None``:
    an article whose publication time is unknown cannot be placed on a day, so it is dropped
    by the fetcher instead of being stamped "now" and shown as the latest news."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _from_timestamp(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.isdigit():
            return _from_timestamp(int(text))
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _from_timestamp(value: int | float) -> datetime | None:
    """Epoch seconds -> UTC; an out-of-range value is ``None`` (the fetcher drops the row).

    Stamping "now" on a value the platform cannot represent would surface a
    broken record as the newest news.
    """
    try:
        return datetime.fromtimestamp(value, tz=UTC)
    except (OSError, OverflowError, ValueError):
        return None
