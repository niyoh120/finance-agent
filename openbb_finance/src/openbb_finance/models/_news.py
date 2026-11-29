"""Shared execution of the two news commands.

Both ``news.company`` and ``news.world`` follow the same shape:

1. resolve the UTC-day window (``_windows.resolve_news_window``);
2. ask every routed source for its **whole rows**, in the fixed precedence
   order finnhub -> convexvalue -> futunn;
3. merge as a whole-row union (``_merge.dedupe_rows``): same UTC day + same
   full title, or same effective URL, is one article and the first source's
   row survives;
4. sort newest first; ``limit`` is applied afterwards in ``transform_data``.

Per-source outcomes go to the collector exactly like every other routed
command (skipped before request = nothing, valid empty = empty, failed =
``source_errors``). A source whose FMP pages partly fail keeps the rows it
fetched and reports the uncovered dates both on the collector and through the
``coverage`` metadata.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone
from typing import Any

from openbb_finance.collector import SourceCollector
from openbb_finance.models._coverage import SourceCoverage, is_fatal
from openbb_finance.models._merge import dedupe_rows, news_day_title_key, news_url_key
from openbb_finance.models._paging import NewsBudget, RequestBudgetSpent, read_newspages
from openbb_finance.models._windows import FMP_NEWS_MAX_PAGE, date_range_key
from openbb_finance.redact import categorize
from openbb_finance.sources.base import SourceSkippedError

logger = logging.getLogger(__name__)

#: Fixed precedence of the news sources: the first one wins a duplicate group.
NEWS_PRECEDENCE = ("finnhub", "convexvalue", "futunn")

FetchRows = Callable[[Any], Awaitable[list[dict[str, Any]]]]


async def union_news(
    sources: list[Any],
    fetch: FetchRows,
    *,
    collector: SourceCollector | None,
    coverage: dict[str, SourceCoverage] | None = None,
    dedupe: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    budget: Any = None,
) -> list[dict[str, Any]]:
    """Collect whole rows from *sources*, de-duplicate and sort newest first.

    ``fetch(source)`` returns the source's rows and records its own per-page
    outcomes on ``coverage[source.name]`` when it pages. ``dedupe`` defaults to
    the company-news identity: the same UTC publication day **and** the same
    full title (a URL is not an identity there — one link can carry different
    articles). World news passes ``dedupe_by_url`` instead.
    """
    rows: list[dict[str, Any]] = []
    for source in sources:
        try:
            rows.extend(await _collect(source, fetch, collector, coverage))
        except RequestBudgetSpent:
            # ``_collect`` already wrote the gap for this source; here only the read state changes.
            if budget is not None:
                budget.interrupted = True
    merged = (dedupe or dedupe_company_news)(rows)
    merged.sort(key=newest_first)
    return merged


def dedupe_company_news(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Company news: the identity is the UTC day + the full title (the plan's rule).

    The URL is deliberately *not* an alternate key here: two different
    articles can be syndicated under one redirect URL, and a provider may
    rewrite URLs, so only the title proves "the same article". URLs identify
    articles in world news, where titles are translated per source.
    """
    return dedupe_rows(rows, precedence=list(NEWS_PRECEDENCE), strong_key=news_day_title_key)


def dedupe_by_url(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """World news: the effective URL alone identifies an article (titles are translated per source)."""
    return dedupe_rows(
        rows,
        precedence=list(NEWS_PRECEDENCE),
        strong_key=lambda row: None,
        alternate_keys=lambda row: news_url_key(row),
    )


def newest_first(row: dict[str, Any]) -> tuple[Any, ...]:
    """Newer publication instant first; ties go to the higher-precedence source."""
    source = str(row.get("source"))
    rank = NEWS_PRECEDENCE.index(source) if source in NEWS_PRECEDENCE else len(NEWS_PRECEDENCE)
    return (-_instant(row.get("date")), rank)


def _instant(moment: Any) -> float:
    if isinstance(moment, datetime):
        aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        return aware.timestamp()
    return float("inf")


async def _collect(
    source: Any,
    fetch: FetchRows,
    collector: SourceCollector | None,
    coverage: dict[str, SourceCoverage] | None,
) -> list[dict[str, Any]]:
    try:
        rows = await fetch(source)
    except SourceSkippedError:
        return []  # no request was made: nothing recorded
    except RequestBudgetSpent as exc:
        # A refused dispatch is a *coverage* fact, not just a log line: the caller's page is missing
        # everything this source would have contributed, with the scope that was never read.
        logger.warning("news source refused by the request budget source=%s", source.name)
        if collector is not None:
            collector.record_error(source.name, exc)
        if coverage is not None:
            coverage.setdefault(source.name, SourceCoverage(source.name)).gap(f"{source.name}/request", exc)
        raise
    except Exception as exc:  # noqa: BLE001
        # Same contract as ``aggregator.aggregate_records``: a failed source is
        # logged (source + redacted category) and recorded on the collector, and
        # the other sources still contribute.
        logger.warning("news source failed source=%s category=%s", source.name, categorize(exc))
        if collector is not None:
            collector.record_error(source.name, exc)
        return []
    _record(collector, coverage.get(source.name) if coverage else None, source.name, len(rows))
    return rows


def _record(collector: SourceCollector | None, coverage: SourceCoverage | None, name: str, rows: int) -> None:
    """One collector entry per outcome: empty / success / failed (+ one gap entry per gap)."""
    if collector is None:
        return
    if coverage is not None and coverage.answered == 0 and coverage.gaps:
        collector.record_error(name, RuntimeError(coverage.gaps[0].message))
        return
    (collector.record_success if rows else collector.record_empty)(name)
    for gap in coverage.gaps if coverage else []:
        collector.record_error(name, RuntimeError(gap.message))


# --------------------------------------------------------------------------- #
# Per-source fetchers
# --------------------------------------------------------------------------- #


async def fetch_finnhub(
    source: Any, *, symbol: str | None, start: date | None, end: date | None, world: bool
) -> list[dict[str, Any]]:
    """Finnhub ``company-news`` (dated window) or ``/news?category=general`` (snapshot; unfiltered when no date).

    The snapshot is taken whole (its own page size bounds it): the caller filters, sorts and de-duplicates
    before cutting ``[offset, offset + limit)``, so a raw ``offset + limit`` slice here would mis-page."""
    if world:
        # ``_meta.match`` is a news.company concept; world news rows carry no match label.
        return _dated(await source.fetch_world_news(None, start_date=start, end_date=end))
    rows = await source.fetch_news(symbol, None, start_date=start, end_date=end)
    return [_tag(row, "symbol") for row in _dated(rows)]


async def fetch_futu_news(
    source: Any,
    *,
    symbol: str | None,
    start: date | None,
    end: date | None,
    world: bool,
    coverage: SourceCoverage | None = None,
) -> list[dict[str, Any]]:
    """Futu keyword search / flash list: a current snapshot filtered on the UTC day.

    The snapshot is taken whole (the adapter's page cap bounds it): the caller filters, sorts and
    de-duplicates before cutting ``[offset, offset + limit)``.

    Keyword hits carry ``_meta.match=keyword``: Futu's search does not tag
    articles, so ``symbols`` holds only what the provider attached (if anything).
    """
    if world:
        # ``_meta.match`` is a news.company concept; world news rows carry no match label.
        rows = await source.fetch_world_news(None, start_date=start, end_date=end)
    else:
        rows = await source.fetch_news(symbol, None, keyword=futu_keyword(symbol), start_date=start, end_date=end)
    if coverage is not None:
        coverage.ok(len(rows))  # the page answered; its rows are data (reported before any gap below)
        dropped = int(getattr(rows, "dropped", 0) or 0)  # this request's own count
        if dropped:
            coverage.gap("malformed rows", RuntimeError(f"{dropped} non-article entries were dropped"))
    return rows if world else [_tag(row, "keyword") for row in _dated(rows)]


def _dated(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A row without a publication instant cannot be placed on a UTC day: it is dropped here too,
    whatever the adapter did (defence in depth for the plan's "news is filtered on the UTC day")."""
    return [row for row in rows if row.get("date") is not None]


def futu_keyword(symbol: str | None) -> str | None:
    """HK / CN codes are searched by their plain digits (``00700``); other symbols upper-cased."""
    from openbb_finance.sources.futunn import _to_futunn_news_keyword

    return _to_futunn_news_keyword(symbol) or None


def _tag(row: dict[str, Any], match: str) -> dict[str, Any]:
    """Attach the plan's row-level ``_meta.match`` (kept alongside ``_meta.duplicates``)."""
    meta = dict(row.get("_meta") or {})
    meta["match"] = match
    row["_meta"] = meta
    return row


async def fetch_fmp_news(
    source: Any,
    *,
    symbol: str | None,
    start: date,
    end: date,
    world: bool,
    coverage: SourceCoverage,
    snapshot: bool = False,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """FMP ``news/stock`` / ``news/stock-latest`` / ``news/general-latest`` with narrowing recovery.

    ``max_rows`` (``offset + limit`` of the caller's page) stops the chain once that many usable rows
    are in hand. The commands pass it **only when exactly one source is routed** to the command: a
    multi-source union re-sorts a collapsed duplicate onto the higher-priority row's instant, so
    "the newest k of this source" is not "the rows this source contributes to the merged page".

    FMP buckets by America/New_York dates, so every window is requested with
    the New-York dates covering the UTC days and filtered on the UTC instant.
    ``news/stock`` needs both ``from`` and ``to`` (a lone ``to`` returns
    nothing), hence the explicit lower bound.

    ``snapshot=True`` (no date given on a latest feed — the plan's "the
    provider's latest page"): the latest page is read as is and every record
    on it is kept. The live feeds hold mostly the *previous* UTC day on their
    first page (183 of 250 stock, 248 of 250 general on 2026-11-27), so a
    "today only" filter would turn the default into an empty answer.
    """
    from openbb_finance.models._windows import ny_bounds_covering_utc_days, within_days
    from openbb_finance.sources.us_listings import to_fmp_symbol

    latest = symbol is None
    # FMP spells US class shares with a dash (``BRK-B``); ``symbols=BRK.B`` answers 0 rows (live, 2026-11-27).
    fmp_symbol = to_fmp_symbol(symbol) if symbol else None

    async def fetch_page(w_start: date | None, w_end: date | None, page: int) -> list[dict[str, Any]]:
        # A dated query asks for the New-York dates covering the UTC window; the undated snapshot asks
        # for the feed's true latest page, which the upstream would otherwise cut to "today" (F16).
        ny_from, ny_to = ny_bounds_covering_utc_days(w_start, w_end) if w_start and w_end else (None, None)
        if world:
            return await source.fetch_world_news_page(start=ny_from, end=ny_to, page=page)
        return await source.fetch_news_page(fmp_symbol, start=ny_from, end=ny_to, page=page, latest=latest)

    if snapshot:
        try:
            batch = await fetch_page(None, None, 0)
        except Exception as exc:  # noqa: BLE001 — recorded, classified by the caller
            if is_fatal(exc):
                coverage.stop(exc, f"{date_range_key(start, end)}/page 0")
            else:
                coverage.gap(f"{date_range_key(start, end)}/page 0", exc)
            return []
        coverage.ok(len(batch))
        rows = [row for row in batch if row.get("date") is not None]
        return rows if world else [_tag(row, "market_feed") for row in rows]

    budget = NewsBudget(max_rows=max_rows, identity=news_url_key if world else news_day_title_key)
    rows = await read_newspages(
        fetch_page,
        start=start,
        end=end,
        coverage=coverage,
        max_pages=FMP_NEWS_MAX_PAGE,
        budget=budget,
    )
    if budget.capped or budget.interrupted:
        # A cap, a request budget, or a stopped source cut the chain: rows exist upstream beyond it.
        coverage.truncated = True
    if budget.uncovered:
        # The page cap or the narrowing budget left dates unread: the rows in hand are a prefix, so the
        # merged total is unknown (a fully recovered window leaves ``uncovered`` empty).
        coverage.truncated = True
    kept = [row for row in rows if row.get("date") is not None and within_days(row["date"], start, end)]
    if world:
        return kept
    return [_tag(row, "market_feed" if latest else "symbol") for row in kept]


def coverage_metadata(coverages: dict[str, SourceCoverage]) -> dict[str, Any]:
    """``coverage`` entries of sources with gaps; empty when every source answered completely."""
    partial = [c.as_dict() for c in coverages.values() if c.gaps]
    return {"coverage": partial} if partial else {}


__all__ = [
    "NEWS_PRECEDENCE",
    "coverage_metadata",
    "dedupe_by_url",
    "dedupe_company_news",
    "fetch_finnhub",
    "fetch_fmp_news",
    "fetch_futu_news",
    "futu_keyword",
    "newest_first",
    "union_news",
]
