"""Intraday partial-bar marker for historical price commands.

When the exchange is in session and the newest bar is today's, that bar may
be a partial-session snapshot (cumulative volume, unfinished OHLCV). The
marker rides in ``Result.metadata`` (``last_bar_partial=True`` plus the
market) so the CLI envelope and library callers see the same caveat.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from openbb_finance.sources.symbols import infer_market_from_symbol

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_NEW_YORK = ZoneInfo("America/New_York")


def now_utc() -> datetime:
    """Current time (module-level so tests can freeze the clock)."""
    return datetime.now(timezone.utc)


_LAST_BAR_WARNING = "market is currently open; the last bar may be a partial-session snapshot, OHLCV not final"


def is_market_open(market: str, now: datetime | None = None) -> bool:
    """Best-effort check whether *market* (cn/hk/us) is in its regular session.

    Holidays and early-close days are ignored: an early-close session still
    has partial data, and on a holiday the source returns no same-day row at
    all, so neither case produces a false positive for the warning.
    """
    # Weekend is checked in the exchange-local timezone, because the US
    # session spans past Beijing midnight.
    if market == "us":
        current = now.astimezone(_NEW_YORK) if now else now_utc().astimezone(_NEW_YORK)
        if current.weekday() >= 5:
            return False
        minutes = current.hour * 60 + current.minute
        return 9 * 60 + 30 <= minutes < 16 * 60

    current = now.astimezone(_SHANGHAI) if now else now_utc().astimezone(_SHANGHAI)
    if current.weekday() >= 5:
        return False

    def _in(start_h: int, start_m: int, end_h: int, end_m: int) -> bool:
        minutes = current.hour * 60 + current.minute
        return start_h * 60 + start_m <= minutes < end_h * 60 + end_m

    if market == "cn":
        return _in(9, 30, 11, 30) or _in(13, 0, 15, 0)
    if market == "hk":
        return _in(9, 30, 12, 0) or _in(13, 0, 16, 0)
    return False


def last_bar_is_partial(symbol: str, last_date: Any, *, now: datetime | None = None) -> str | None:
    """Return the market code when the newest bar is a today's in-session bar, else ``None``."""
    market = infer_market_from_symbol(symbol)
    if not is_market_open(market, now):
        return None
    # Compare against the exchange-local calendar date: a US daily bar is
    # dated by the US trading day, which is one Beijing day behind during the
    # cross-midnight session.
    now_tz = _NEW_YORK if market == "us" else _SHANGHAI
    today = (now.astimezone(now_tz) if now else now_utc().astimezone(now_tz)).date()
    if str(last_date)[:10] != today.isoformat():
        return None
    return market


def partial_bar_metadata(symbol: str | None, records: list[Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Metadata fragment for historical commands: ``last_bar_partial`` when applicable."""
    if not symbol or not records:
        return {}
    last = records[-1]
    last_date = last.get("date") if isinstance(last, dict) else getattr(last, "date", None)
    market = last_bar_is_partial(symbol, last_date, now=now)
    if market is None:
        return {}
    return {"last_bar_partial": True, "last_bar_market": market, "last_bar_warning": _LAST_BAR_WARNING}


def with_partial_bar_metadata(meta: dict[str, Any], symbol: str | None, records: list[Any]) -> dict[str, Any]:
    """Return *meta* extended with the partial-bar marker (historical Fetchers call this in ``transform_data``).

    The Fetcher is the source of truth for its own result metadata; nothing
    downstream inspects command names to decide which results get the marker.
    """
    meta.update(partial_bar_metadata(symbol, records))
    return meta
