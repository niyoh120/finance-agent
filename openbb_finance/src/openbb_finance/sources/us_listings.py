"""US listing identification for the FMP earnings calendar.

FMP's earnings calendar mixes every exchange it covers: bare US tickers next
to suffixed foreign listings (``GRG.L``, ``0700.HK``, ``BRKA.VI``) and US
class shares written ``BRK-B``. "Is this a US listing?" is answered by the
**listing venue**, by the company's domicile (``BABA`` is a NYSE-listed ADR
and stays):

1. ``available-exchanges`` gives ``countryCode`` / ``symbolSuffix`` per
   exchange. US venues (NYSE, NASDAQ, AMEX, OTC, ...) print the suffix
   ``N/A`` — US symbols are **bare**; foreign venues have a real suffix.
2. A bare symbol whose code carries a dot or a dash is a US class share in
   FMP's notation (``BRK-B``); the library spells it ``BRK.B``.
3. A dotted code without a listing suffix cannot be judged from the code
   alone (``BRK.B`` vs ``BRK-B`` vs a foreign suffix that happens to be a
   US-looking word). The catalogues below settle it: the exchange directory
   says whether the suffix belongs to a foreign venue; ``profile.exchange``
   of the same source names the real venue. Results of both lookups are
   cached per command.

The library's rule for callers: a US class share is written with a dot
(``BRK.B``); it is mapped to FMP's ``BRK-B`` for every request and every
output.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

#: US class-share notations. Library input/output is the dotted form.
CLASS_SHARE_OUTPUT_SEPARATOR = "."
CLASS_SHARE_FMP_SEPARATOR = "-"

#: Suffixes of FMP that denote a **class/preferred/warrant** share of a US company
#: rather than a foreign listing. Verified from live ``available-exchanges``
#: output (2026-11-27): every US venue prints ``symbolSuffix = "N/A"``, so any
#: real suffix belongs to a non-US venue unless it is one of these.
US_CLASS_SUFFIXES: frozenset[str] = frozenset({"A", "B", "C", "K", "P", "R", "S", "U", "W", "WS", "RST", "PR", "PFD"})
#: Concurrent ``profile.exchange`` lookups for the venue check (the FMP profile endpoint is per-symbol).
PROFILE_CONCURRENCY = 6


@dataclass
class ExchangeDirectory:
    """Exchange code -> (country code, symbol suffix) from ``available-exchanges``."""

    entries: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)

    def is_us_exchange(self, exchange: str | None) -> bool:
        if not exchange:
            return False
        entry = self.entries.get(exchange.upper())
        return bool(entry and (entry[0] or "").strip().upper() == "US")

    def knows(self, exchange: str | None) -> bool:
        """True when the directory settles this exchange's country.

        An entry with no ``countryCode`` says nothing about where it is (live
        ``available-exchanges`` sometimes omits it), so it never confirms an exclusion.
        """
        if not exchange:
            return False
        entry = self.entries.get(exchange.upper())
        return bool(entry and (entry[0] or "").strip())

    def foreign_suffixes(self) -> frozenset[str]:
        """Listing suffixes of non-US venues, without the leading dot (``L``, ``TO``, ``BO``)."""
        out: set[str] = set()
        for country, suffix in self.entries.values():
            if not country:
                continue  # no country: this suffix proves nothing about the venue
            if suffix and suffix not in ("N/A", "") and country.strip().upper() != "US":
                out.add(suffix.lstrip(".").upper())
        return frozenset(out)


EMPTY_DIRECTORY = ExchangeDirectory()


def to_fmp_symbol(symbol: str) -> str:
    """Library symbol -> FMP symbol (``BRK.B`` -> ``BRK-B``); everything else upper-cased."""
    value = symbol.strip().upper()
    if "." in value:
        code, _, suffix = value.partition(".")
        if suffix in US_CLASS_SUFFIXES:
            return f"{code}{CLASS_SHARE_FMP_SEPARATOR}{suffix}"
    return value


def to_library_symbol(fmp_symbol: str) -> str:
    """FMP symbol -> library symbol (``BRK-B`` -> ``BRK.B``; a dotted class spelling is kept); foreign suffixes stay."""
    value = fmp_symbol.strip().upper()
    code, sep, suffix = value.partition(CLASS_SHARE_FMP_SEPARATOR)
    if sep and suffix in US_CLASS_SUFFIXES:
        return f"{code}{CLASS_SHARE_OUTPUT_SEPARATOR}{suffix}"
    return value


def parse_exchange_directory(rows: list[dict[str, Any]]) -> ExchangeDirectory:
    entries: dict[str, tuple[str | None, str | None]] = {}
    for row in rows:
        exchange = str(row.get("exchange") or "").strip().upper()
        if not exchange:
            continue
        suffix = row.get("symbolSuffix")
        # One normalisation for every consumer: strip first, so " US " and "   " are not mistaken for
        # a real / absent country (``knows``, ``is_us_exchange`` and ``foreign_suffixes`` share it).
        country = str(row.get("countryCode") or "").strip().upper() or None
        entries[exchange] = (country, str(suffix).strip() if suffix else None)
    return ExchangeDirectory(entries=entries)


@dataclass
class ListingResolver:
    """Decides whether an FMP calendar symbol is a US listing.

    ``profile_lookup`` is an async callable ``symbol -> {exchange, ...}`` (or
    ``None``); results are memoized so one command issues each lookup once.
    Lookup failures are collected in ``errors`` (redacted by the caller) and
    leave the symbol unconfirmed: it is never emitted as US.
    """

    directory: ExchangeDirectory = field(default_factory=ExchangeDirectory)
    profile_lookup: Any = None
    _profiles: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    errors: list[BaseException] = field(default_factory=list)

    def classify(self, fmp_symbol: str) -> str:
        """``"us"`` / ``"foreign"`` / ``"unknown"`` from the symbol and the directory alone.

        FMP writes US symbols bare (``AAPL``), which is its own convention
        and needs no lookup. Everything with a separator needs one: a dotted
        code whose suffix a non-US venue owns (``.L``, ``.PR`` for Prague) is
        foreign by the directory; a US class-share spelling (``BRK-B``,
        ``BRK.A``) is *not* decided here — the plan requires the venue to be
        confirmed at runtime, since a class letter cannot be told from a
        foreign suffix by shape alone. Such codes are ``unknown`` and go
        through ``profile.exchange``.
        """
        value = fmp_symbol.strip().upper()
        if not value:
            return "unknown"  # no code: nothing to confirm, never emitted as US
        _code, dot, suffix = value.rpartition(".")
        if not dot and "-" not in value:
            return "us"
        if dot and suffix in self.directory.foreign_suffixes():
            return "foreign"
        return "unknown"

    async def verdicts(self, fmp_symbols: list[str]) -> list[str | None]:
        """``"us"`` / ``"foreign"`` / ``None`` (unconfirmed: the lookup failed or was skipped).

        ``is_us_listing_many`` folds "unconfirmed" into "not US"; a paged caller must be able to
        tell the two apart, because a dropped unconfirmed row is a missing record, not a filter.
        """
        await self.is_us_listing_many(fmp_symbols)  # fills ``_profiles`` (memoized, concurrent)
        out: list[str | None] = []
        for fmp_symbol in fmp_symbols:
            classified = self.classify(fmp_symbol)
            if classified != "unknown":
                out.append(classified)
                continue
            profile = self._profiles.get(fmp_symbol)
            if profile is None:
                out.append(None)  # no profile was obtained: never assert "not US" from that
                continue
            exchange = str(profile.get("exchange") or "")
            if self.directory.is_us_exchange(exchange):
                out.append("us")
            elif self.directory.knows(exchange):
                out.append("foreign")  # a known non-US venue is a definite exclusion
            else:
                out.append(None)  # an unknown venue label confirms neither: report it, never drop silently
        return out

    async def is_us_listing(self, fmp_symbol: str) -> bool:
        """US listing by venue: bare symbols by FMP's convention, every other symbol by ``profile.exchange``."""
        return (await self.is_us_listing_many([fmp_symbol]))[0]

    async def is_us_listing_many(self, fmp_symbols: list[str]) -> list[bool]:
        """Venue verdicts for many symbols, resolving the profile lookups concurrently.

        Symbols the directory already settles (bare US codes, foreign suffixes such as ``.SZ``)
        cost no request; the rest — class shares and unknown dotted codes — need one
        ``profile.exchange`` each. A 12-day FMP earnings window carries ~180 such codes, which
        is a minute of serial lookups and a few seconds at ``PROFILE_CONCURRENCY`` wide.
        """
        pending: list[str] = []
        for fmp_symbol in fmp_symbols:
            if (
                self.classify(fmp_symbol) == "unknown"
                and fmp_symbol not in self._profiles
                and fmp_symbol not in pending
            ):
                pending.append(fmp_symbol)
        if pending:
            semaphore = asyncio.Semaphore(PROFILE_CONCURRENCY)

            async def one(fmp_symbol: str) -> None:
                async with semaphore:
                    await self._profile(fmp_symbol)

            await asyncio.gather(*(one(symbol) for symbol in pending))
        verdicts: list[bool] = []
        for fmp_symbol in fmp_symbols:
            classified = self.classify(fmp_symbol)
            if classified != "unknown":
                verdicts.append(classified == "us")
                continue
            profile = self._profiles.get(fmp_symbol)
            verdicts.append(profile is not None and self.directory.is_us_exchange(str(profile.get("exchange") or "")))
        return verdicts

    async def _profile(self, fmp_symbol: str) -> dict[str, Any] | None:
        if fmp_symbol in self._profiles:
            return self._profiles[fmp_symbol]
        if self.profile_lookup is None:
            return None
        try:
            self._profiles[fmp_symbol] = await self.profile_lookup(fmp_symbol)
        except Exception as exc:  # noqa: BLE001 — a failed lookup leaves the symbol unconfirmed
            self._profiles[fmp_symbol] = None
            if exc not in self.errors:
                self.errors.append(exc)
        return self._profiles[fmp_symbol]


def standard_symbol_key(symbol: str) -> tuple[int, str]:
    """Stable sort key of a security code: bare tickers first, then dotted codes alphabetically."""
    value = symbol.upper()
    return (1 if "." in value or "-" in value else 0, value)


__all__ = [
    "EMPTY_DIRECTORY",
    "ExchangeDirectory",
    "ListingResolver",
    "US_CLASS_SUFFIXES",
    "parse_exchange_directory",
    "standard_symbol_key",
    "to_fmp_symbol",
    "to_library_symbol",
]
