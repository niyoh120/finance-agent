from datetime import date, datetime, timezone

import pytest
from openbb_finance.models.company_news import FinanceCompanyNewsFetcher
from openbb_finance.models.equity_quote import FinanceEquityQuoteFetcher
from openbb_finance.models.equity_search import FinanceEquitySearchFetcher
from openbb_finance.models.index_snapshots import FinanceIndexSnapshotsFetcher

pytestmark = pytest.mark.anyio


class FakeSource:
    def __init__(self, name):
        self.name = name
        self.enabled = True

    async def fetch_equity_search(self, query, is_symbol=None):
        if self.name == "tickflow":
            return [{"symbol": "600519.XSHG", "name": "贵州茅台", "source": self.name}]
        raise RuntimeError("source unavailable")

    async def fetch_index_snapshots(self, region, symbols=None):
        return [{"symbol": "000001.XSHG", "name": "上证指数", "source": self.name}]

    async def fetch_news(self, query, limit=None):
        return [{"date": "2026-06-28", "title": "News", "source": self.name}]

    async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
        return [{"date": "2026-06-28", "title": "World", "source": self.name}]


async def test_equity_search_routes_tdx_before_tickflow():
    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["schwab", "tdx", "tickflow", "eastmoney", "akshare", "convexvalue"]  # CV last
            return [FakeSource(name) for name in names[1:]]  # schwab unregistered in this fixture

    query = FinanceEquitySearchFetcher.transform_query({"query": "茅台"})
    result = await FinanceEquitySearchFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert result == [{"symbol": "600519.XSHG", "name": "贵州茅台", "source": "tickflow"}]


async def test_index_snapshots_falls_back_tickflow_then_eastmoney():
    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["tickflow", "eastmoney"]
            return [FakeSource(name) for name in names]

    query = FinanceIndexSnapshotsFetcher.transform_query({"region": "cn"})
    result = await FinanceIndexSnapshotsFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert result == [{"symbol": "000001.XSHG", "name": "上证指数", "source": "tickflow"}]


class _NewsSource:
    """News source with the adapter contract the Fetchers call (``start_date`` / ``end_date`` keywords)."""

    def __init__(self, name: str, rows: list[dict]) -> None:
        self.name = name
        self.enabled = True
        self._rows = rows

    async def fetch_news(self, query, limit=None, *, start_date=None, end_date=None, keyword=None):
        return list(self._rows)

    async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
        return list(self._rows)


async def test_us_company_news_unions_finnhub_and_fmp_whole_rows():
    """US news asks Finnhub and FMP; a same-day same-title article keeps Finnhub's whole row."""
    finnhub = _NewsSource(
        "finnhub",
        [
            {
                "date": datetime(2026, 6, 28, 10, 0, tzinfo=timezone.utc),
                "title": "News",
                "url": "https://finnhub/1",
                "source": "finnhub",
            }
        ],
    )

    class FakeCV:
        name = "convexvalue"
        enabled = True

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            # FMP is asked for the New-York dates covering the UTC window (2026-06-27..28 for UTC 06-28).
            assert symbols == "AAPL" and page == 0 and (start, end) == (date(2026, 6, 27), date(2026, 6, 28))
            return [
                {
                    "date": datetime(2026, 6, 28, 10, 0, tzinfo=timezone.utc),
                    "title": "News",
                    "url": "https://cv/1",
                    "source": "convexvalue",
                },
                {
                    "date": datetime(2026, 6, 28, 9, 0, tzinfo=timezone.utc),
                    "title": "FMP only",
                    "url": "https://cv/2",
                    "source": "convexvalue",
                },
            ]

    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["finnhub", "convexvalue"]
            return [finnhub, FakeCV()]

    query = FinanceCompanyNewsFetcher.transform_query(
        {"symbol": "AAPL", "start_date": "2026-06-28", "end_date": "2026-06-28"}
    )
    result = await FinanceCompanyNewsFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    by_title = {row["title"]: row for row in result}
    assert set(by_title) == {"News", "FMP only"}
    assert by_title["News"]["source"] == "finnhub" and by_title["News"]["url"] == "https://finnhub/1"
    assert by_title["News"]["_meta"]["duplicates"] == ["convexvalue"]
    assert {row["_meta"]["match"] for row in result} == {"symbol"}


async def test_hk_company_news_searches_futu_by_plain_digits_and_flags_keyword_match():
    futunn = _NewsSource(
        "futunn",
        [
            {
                "date": datetime(2026, 6, 28, 10, 0, tzinfo=timezone.utc),
                "title": "騰訊新聞",
                "url": "https://futu/1",
                "source": "futunn",
            }
        ],
    )
    seen: dict = {}
    original = futunn.fetch_news

    async def spy(query, limit=None, **kwargs):
        seen.update(kwargs)
        return await original(query, limit, **kwargs)

    futunn.fetch_news = spy

    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["futunn"]
            return [futunn]

    query = FinanceCompanyNewsFetcher.transform_query({"symbol": "00700.HK"})
    result = await FinanceCompanyNewsFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert seen["keyword"] == "00700"
    assert result[0]["_meta"]["match"] == "keyword"
    # Futu echoes the query code on every hit: it is not a provider tag.
    assert result[0].get("symbols") is None


async def test_world_news_dedupes_on_effective_url_across_three_sources():
    from openbb_finance.models.world_news import FinanceWorldNewsFetcher

    finnhub = _NewsSource(
        "finnhub",
        [
            {
                "date": datetime(2026, 6, 28, 12, 0, tzinfo=timezone.utc),
                "title": "World",
                "url": "https://world/1",
                "source": "finnhub",
            }
        ],
    )
    futunn = _NewsSource(
        "futunn",
        [
            {
                "date": datetime(2026, 6, 28, 12, 0, tzinfo=timezone.utc),
                "title": "路透：世界",
                "url": "https://www.reuters.com/w/?utm_source=x#f",
                "source": "futunn",
            }
        ],
    )

    class FakeCV:
        name = "convexvalue"
        enabled = True

        async def fetch_news_page(self, *args, **kwargs):  # noqa: ARG002
            raise AssertionError("world news must not use the stock endpoint")

        async def fetch_world_news_page(self, *, start, end, page):
            return [
                {
                    "date": datetime(2026, 6, 28, 12, 0, tzinfo=timezone.utc),
                    "title": "World",
                    "url": "https://reuters.com/w",
                    "source": "convexvalue",
                },
                {
                    "date": datetime(2026, 6, 28, 11, 0, tzinfo=timezone.utc),
                    "title": "FMP extra",
                    "url": "https://cv/only",
                    "source": "convexvalue",
                },
            ]

    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["finnhub", "convexvalue", "futunn"]
            return [finnhub, FakeCV(), futunn]

    query = FinanceWorldNewsFetcher.transform_query({"start_date": "2026-06-28", "end_date": "2026-06-28"})
    result = await FinanceWorldNewsFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    by_title = {row["title"]: row for row in result}
    # Same effective URL (www / tracking query / fragment ignored): convexvalue precedes futunn.
    assert set(by_title) == {"World", "FMP extra"}
    assert by_title["FMP extra"]["source"] == "convexvalue"
    # The Reuters article survived as the convexvalue row and absorbed futunn's copy of it.
    reuters = next(row for row in result if row["source"] == "convexvalue" and "reuters" in row["url"])
    assert reuters["_meta"]["duplicates"] == ["futunn"]


# --------------------------------------------------------------------------- #
# equity.quote 空报价回退：仅标识字段的记录视为源失败，继续下一源
# --------------------------------------------------------------------------- #


def _quote_source(name: str, record: dict) -> object:
    class _QuoteSource:
        def __init__(self, source_name: str):
            self.name = source_name
            self.enabled = True

        async def fetch_quote(self, symbol: str) -> dict:
            return record

    return _QuoteSource(name)


async def test_equity_quote_skips_identifier_only_record_and_falls_back():
    """tdx 返回仅 symbol+source 的空快照时，回退到下一源而非短路。"""

    class FakeRegistry:
        def ordered_by_names(self, names):
            assert names == ["schwab", "tdx", "tickflow"]
            return [
                _quote_source("schwab", {"symbol": "ON", "source": "schwab"}),  # 同样空 → 也跳过
                _quote_source("tdx", {"symbol": "ON", "source": "tdx"}),  # 空快照 → 跳过
                _quote_source("tickflow", {"symbol": "ON", "last_price": 62.1, "source": "tickflow"}),
            ]

    query = FinanceEquityQuoteFetcher.transform_query({"symbol": "ON"})
    result = await FinanceEquityQuoteFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert result == [{"symbol": "ON", "last_price": 62.1, "source": "tickflow"}]


async def test_equity_quote_accepts_first_source_with_market_data():
    class FakeRegistry:
        def ordered_by_names(self, names):
            return [
                _quote_source(
                    "schwab",
                    {"symbol": "ON", "last_price": 62.0, "bid": 61.9, "ask": 62.1, "source": "schwab"},
                ),
                _quote_source("tdx", {"symbol": "ON", "last_price": 61.5, "source": "tdx"}),
            ]

    query = FinanceEquityQuoteFetcher.transform_query({"symbol": "ON"})
    result = await FinanceEquityQuoteFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert result[0]["source"] == "schwab"


async def test_equity_quote_all_sources_empty_returns_no_data():
    class FakeRegistry:
        def ordered_by_names(self, names):
            return [_quote_source(name, {"symbol": "ON", "source": name}) for name in names]

    query = FinanceEquityQuoteFetcher.transform_query({"symbol": "ON"})
    result = await FinanceEquityQuoteFetcher.aextract_data(query, credentials=None, registry=FakeRegistry())

    assert result == []
