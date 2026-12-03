"""SEC filing instants: ``acceptedDate`` (acceptance) and ``filingDate`` (filing day).

The FMP SEC endpoints print ``acceptedDate`` as ``YYYY-MM-DD HH:MM:SS`` with
**no offset**. The SEC accepts filings in Eastern Time, but the plan fixes a
single, documented convention for this library: an offset-free timestamp is
read as **UTC** (the command description says so), and an explicit offset is
honoured. ``filingDate`` prints ``YYYY-MM-DD 00:00:00`` and is a calendar day.

The public fields keep **date** precision for compatibility with the standard
model (``accepted_date`` / ``filing_date`` are ``date``), and ``accepted_at``
carries the full upstream instant (``None`` for a date-only row). Date-window
filtering and the early stop of the filings chain run on the UTC **day** of
the acceptance instant, so a filing accepted late on day D that was *filed*
on D+1 is still found by ``to_date=D``.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from openbb_finance.models._windows import parse_naive_datetime

UTC = timezone.utc
_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_instant(text: object) -> datetime | None:
    """``YYYY-MM-DD[ HH:MM[:SS]][±HH:MM|Z]`` -> aware UTC datetime; date-only -> ``None``.

    An explicit offset is honoured; an offset-free stamp is UTC by convention.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if _DATE_ONLY.fullmatch(raw):
        return None  # a date-only stamp has no instant: ``accepted_at`` stays null, the day is kept
    normalized = raw.replace("Z", "+00:00").replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        parsed = parse_naive_datetime(raw)
        if parsed is None:
            return None
        return parsed.replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_day(text: object) -> date | None:
    """``YYYY-MM-DD[ HH:MM:SS]`` -> ``date`` (the printed calendar day), ``None`` when absent/unparseable."""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def normalize_sec_row(row: dict) -> dict:
    """Add the acceptance instant and both days to a raw SEC row (in place) and return it.

    ``accepted_at`` keeps the full instant; ``accepted_day`` is its UTC day (the
    window filter and sort key); ``filing_day`` is the filing calendar day.
    """
    if "accepted_day" in row and "accepted_at" in row:
        return row  # already normalized (a row handed to two consumers must not be converted twice)
    accepted_at = parse_instant(row.get("acceptedDate"))
    row["accepted_at"] = accepted_at
    day = accepted_at.date() if accepted_at is not None else parse_day(row.get("acceptedDate"))
    row["accepted_day"] = day
    # The public ``accepted_date`` (aliased to ``acceptedDate``) is the UTC day of the instant, or the
    # printed date for a date-only row — never the raw offset-bearing string.
    row["acceptedDate"] = day.isoformat() if day is not None else None
    row["filing_day"] = parse_day(row.get("filingDate"))
    return row


__all__ = ["parse_day", "parse_instant", "normalize_sec_row"]
