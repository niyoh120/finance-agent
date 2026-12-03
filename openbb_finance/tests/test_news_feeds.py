"""``news.company(kind=press-releases)`` and ``news.world(category=forex|crypto|articles)``: the new CV-only feeds."""

from __future__ import annotations

from datetime import date, timedelta, timezone
from typing import Any

import openbb_finance.models._routed as routed
import pytest

from openbb_finance import QueryError, api

pytestmark = pytest.mark.anyio

DAY = date(2026, 11, 20)


class CV:
    name = "convexvalue"
    enabled = True

    def __init__(self, by_endpoint: dict[str, list[dict[str, Any]]]) -> None:
        self.by_endpoint = by_endpoint
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _fetch(self, endpoint: str, **params: Any) -> list[dict[str, Any]]:
        from openbb_finance.sources.convexvalue_source import normalize_fmp_article, normalize_fmp_news

        self.calls.append((endpoint, params))
        rows = self.by_endpoint.get(endpoint, [])
        page = int(params.get("page") or 0)
        if page:
            return []
        if endpoint == "fmp-articles":
            return [normalize_fmp_article(r) for r in rows]
        return [normalize_fmp_news(r) for r in rows]

    async def fetch_news_page(self, symbols, *, start, end, page, latest=False, feed="stock"):
        if latest:
            return await self._fetch(f"news/{feed}-latest", page=page)
        return await self._fetch(f"news/{feed}", symbols=symbols, start=start, end=end, page=page)

    async def fetch_world_news_page(self, *, start, end, page, feed="general"):
        return await self._fetch(f"news/{feed}-latest", page=page)

    async def fetch_world_feed_page(self, *, feed, symbols, start, end, page):
        # Mirrors the real source: a pair selects the dated ``news/<feed>`` feed, no pair the ``-latest`` one.
        if symbols:
            return await self._fetch(f"news/{feed}", symbols=symbols, start=start, end=end, page=page)
        return await self._fetch(f"news/{feed}-latest", page=page)

    async def fetch_fmp_articles_page(self, *, page):
        return await self._fetch("fmp-articles", page=page)


class Reg:
    def __init__(self, *sources: object) -> None:
        self.sources = {s.name: s for s in sources}  # type: ignore[attr-defined]

    def ordered_by_names(self, names: list[str]) -> list:
        return [self.sources[n] for n in names if n in self.sources]

    def get(self, name: str):
        return self.sources.get(name)


def use(monkeypatch: pytest.MonkeyPatch, *sources: object) -> None:
    monkeypatch.setattr(routed, "build_default_registry", lambda: Reg(*sources))


def _article(day: str, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "date": f"{day} 17:00:37",  # offset-free: America/New_York for this stream
        "title": title,
        "author": "Rayan Ahmad",
        "content": "<p>body</p>",
        "image": "https://img/x.jpg",
        "link": f"https://financialmodelingprep.com/market-news/{title.lower().replace(' ', '-')}",
        "site": "Financial Modeling Prep",
        "tickers": "NASDAQ:TSLA",
        **extra,
    }


def _news(published: str, title: str, symbol: str = "AAPL") -> dict[str, Any]:
    """``published`` is the full offset-free FMP stamp (read as America/New_York)."""
    return {
        "publishedDate": published,
        "title": title,
        "text": "excerpt",
        "image": "https://img/n.jpg",
        "url": f"https://x/{title.lower().replace(' ', '-')}",
        "publisher": "Business Wire",
        "site": "businesswire.com",
        "symbol": symbol,
    }


async def test_press_releases_kind_routes_to_cv_only_and_keeps_the_union_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = CV(
        {
            "news/press-releases": [
                _news("2026-11-20 14:00:00", "Jamf brings apps"),
                _news("2026-11-19 14:00:00", "Older PR"),
            ]
        }
    )
    finnhub = type("F", (), {"name": "finnhub", "enabled": True, "fetch_news": None})()
    use(monkeypatch, source, finnhub)
    result = api.fetch(
        "news.company", symbol="AAPL", kind="press-releases", start_date="2026-11-20", end_date="2026-11-20"
    )
    assert [r.title for r in result.records] == ["Jamf brings apps"]
    endpoint, params = source.calls[0]
    assert endpoint == "news/press-releases" and params["symbols"] == "AAPL"
    assert result.records[0].source == "convexvalue" and result.records[0].publisher == "Business Wire"
    # The market feed without a symbol reads press-releases-latest.
    source.calls.clear()
    api.fetch("news.company", kind="press-releases")
    assert source.calls[0][0] == "news/press-releases-latest"


async def test_forex_and_crypto_categories_pass_the_pair_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a pair the dated ``news/<feed>`` symbol feed is read; without one the ``-latest`` market feed."""
    source = CV(
        {
            "news/forex": [_news("2026-11-20 11:56:09", "US dollar gains ground", symbol="EURUSD")],
            "news/forex-latest": [_news("2026-11-20 11:00:00", "Dollar steady", symbol="EURUSD")],
            "news/crypto": [_news("2026-11-20 10:46:24", "Arthur Hayes says bitcoin", symbol="BTCUSD")],
        }
    )
    use(monkeypatch, source)
    result = api.fetch("news.world", category="forex", symbol="EURUSD", start_date="2026-11-20", end_date="2026-11-20")
    assert [r.title for r in result.records] == ["US dollar gains ground"]
    assert source.calls[0][0] == "news/forex" and source.calls[0][1]["symbols"] == "EURUSD"
    assert source.calls[0][1]["start"] is not None and source.calls[0][1]["end"] is not None  # NY bounds of the UTC day
    assert result.records[0].symbols == "EURUSD"
    source.calls.clear()
    result = api.fetch("news.world", category="crypto", symbol="BTCUSD", start_date="2026-11-20", end_date="2026-11-20")
    assert source.calls[0][0] == "news/crypto" and [r.symbols for r in result.records] == ["BTCUSD"]
    # The pair is optional: without it the market-wide latest feed is read.
    source.calls.clear()
    result = api.fetch("news.world", category="forex", start_date="2026-11-20", end_date="2026-11-20")
    assert source.calls[0][0] == "news/forex-latest" and "symbols" not in source.calls[0][1]
    assert [r.title for r in result.records] == ["Dollar steady"]


async def test_articles_category_reads_history_and_filters_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb_finance.models._windows import utc_today

    today = utc_today()
    d = lambda back: (today - timedelta(days=back)).isoformat()  # noqa: E731
    pages = {
        0: [_article(d(0), "Tesla shares climb"), _article(d(1), "Nvidia earnings")],
        1: [_article(d(6), "Apple event", tickers="NASDAQ:AAPL"), _article(d(7), "Microsoft cloud")],
        2: [_article(d(12), "Too old")],  # a whole page older than the window ends the chain
    }
    source = CV({})
    calls: list[int] = []

    async def fetch_fmp_articles_page(*, page: int):
        from openbb_finance.sources.convexvalue_source import normalize_fmp_article

        calls.append(page)
        return [normalize_fmp_article(r) for r in pages.get(page, [])]

    source.fetch_fmp_articles_page = fetch_fmp_articles_page  # type: ignore[method-assign]
    use(monkeypatch, source)
    result = api.fetch("news.world", category="articles", start_date=d(7), end_date=today)
    assert [r.title for r in result.records] == [
        "Tesla shares climb",
        "Nvidia earnings",
        "Apple event",
        "Microsoft cloud",
    ]
    assert calls == [0, 1, 2]  # the third page is wholly older: the chain stops there
    row = result.records[0]
    assert row.body == "<p>body</p>" and row.author == "Rayan Ahmad" and row.publisher == "Financial Modeling Prep"
    assert row.symbols == "TSLA" and row.url.startswith("https://financialmodelingprep.com/market-news/")
    # An offset-free stamp is America/New_York for this stream: 17:00:37 NY -> 22:00:37 UTC (EST) / 21:00:37 (EDT).
    assert row.date.isoformat().startswith(f"{today.isoformat()}T2") and row.date.tzinfo == timezone.utc
    assert result.metadata["page"]["total"] == 4
    # Without dates the provider's latest pages are read until offset + limit dated rows are in hand, then cut.
    calls.clear()
    result = api.fetch("news.world", category="articles", limit=3)
    assert (
        calls == [0, 1]
        and len(result.records) == 3
        and result.metadata["page"]["total"] is None  # the row cap cut the snapshot: the total is unknown
        and result.metadata["page"]["has_more"] is True
    )
    calls.clear()
    result = api.fetch("news.world", category="articles", limit=2)
    assert calls == [0] and len(result.records) == 2


async def test_cv_only_news_route_with_a_failed_first_page_is_a_query_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ConvexValue-only feed whose first page fails raises a redacted QueryError — never an empty success with
    ``total=0`` (review F15)."""
    from openbb_finance.sources.base import SourceHttpError

    class Failing(CV):
        async def _fetch(self, endpoint: str, **params: Any) -> list[dict[str, Any]]:
            raise SourceHttpError("ConvexValue fmp-articles returned HTTP 429", status_code=429)

    use(monkeypatch, Failing({}))
    with pytest.raises(QueryError):
        api.fetch("news.world", category="articles", limit=10)
    with pytest.raises(QueryError):
        api.fetch("news.company", symbol="AAPL", kind="press-releases")


async def test_articles_snapshot_repeat_is_a_stall_with_an_unknown_total(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repeated articles page is a stall: the rows read are kept, the total is unknown, the gap is reported."""
    from openbb_finance.models._windows import utc_today

    today = utc_today()
    page0 = [_article(today.isoformat(), f"A{i}") for i in range(2)]
    source = CV({})
    calls: list[int] = []

    async def fetch_fmp_articles_page(*, page: int):
        from openbb_finance.sources.convexvalue_source import normalize_fmp_article

        calls.append(page)
        return [normalize_fmp_article(r) for r in page0]  # every page identical: a stall

    source.fetch_fmp_articles_page = fetch_fmp_articles_page  # type: ignore[method-assign]
    use(monkeypatch, source)
    result = api.fetch("news.world", category="articles", limit=10)
    assert calls == [0, 1]  # page 1 repeated page 0: stopped
    assert [r.title for r in result.records] == ["A0", "A1"]
    # ``truncated`` keeps the repository's convention: the total is unknown and a retry may read further.
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
    assert result.metadata["coverage"][0]["status"] == "partial"
    assert "repeats" in result.metadata["coverage"][0]["gaps"][0]["message"]
