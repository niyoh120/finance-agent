from datetime import date, datetime, timezone

import pytest
from openbb_finance.config import SourceConfig
from openbb_finance.sources.base import SourceHttpError
from openbb_finance.sources.finnhub import FinnhubSource

pytestmark = pytest.mark.anyio


def test_finnhub_reads_custom_base_url():
    source = FinnhubSource(
        SourceConfig(
            name="finnhub",
            enabled=True,
            api_key="token",
            base_url="https://proxy.example.com/finnhub/",
        )
    )

    assert source.base_url == "https://proxy.example.com/finnhub"


def test_finnhub_disables_without_api_key():
    source = FinnhubSource(SourceConfig(name="finnhub", enabled=True, api_key=""))

    assert source.enabled is False


async def test_finnhub_company_news_normalizes_records():
    class FakeFinnhubSource(FinnhubSource):
        async def _get(self, path, params):
            assert path == "/company-news"
            assert params["symbol"] == "AAPL"
            assert params == {"symbol": "AAPL", "from": "2026-06-28", "to": "2026-06-28"}
            return [
                {
                    "datetime": 1782629364,
                    "headline": "Apple news",
                    "source": "Reuters",
                    "summary": "Summary",
                    "url": "https://example.com/news",
                    "related": "AAPL",
                    "image": "https://example.com/image.jpg",
                },
                {"datetime": "", "headline": "No date"},
            ]

    source = FakeFinnhubSource(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    result = await source.fetch_news("aapl", limit=5, start_date=date(2026, 6, 28), end_date=date(2026, 6, 28))

    # The epoch is decoded as UTC, whatever the host time zone.
    assert result[0] == {
        "date": datetime(2026, 6, 28, 6, 49, 24, tzinfo=timezone.utc),
        "title": "Apple news",
        "author": "Reuters",
        "excerpt": "Summary",
        "body": None,
        "images": "https://example.com/image.jpg",
        "url": "https://example.com/news",
        "symbols": "AAPL",
        "source": "finnhub",
        "publisher": "Reuters",
    }
    # A row without a parsable instant is dated "now" (UTC) and filtered out when that is outside the window.
    assert [item["title"] for item in result] == ["Apple news"]


async def test_finnhub_company_news_filters_on_the_utc_day():
    class FakeFinnhubSource(FinnhubSource):
        async def _get(self, path, params):
            # 2026-06-15 23:30 UTC and 2026-06-16 00:30 UTC
            return [
                {"datetime": 1781566200, "headline": "a", "url": "https://x/a"},
                {"datetime": 1781569800, "headline": "b", "url": "https://x/b"},
            ]

    source = FakeFinnhubSource(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    result = await source.fetch_news("aapl", limit=None, start_date=date(2026, 6, 15), end_date=date(2026, 6, 15))
    assert [item["title"] for item in result] == ["a"]


async def test_finnhub_world_news_filters_dates_and_limit():
    class FakeFinnhubSource(FinnhubSource):
        async def _get(self, path, params):
            assert path == "/news"
            assert params == {"category": "general"}
            return [
                {"datetime": 1782518400, "headline": "Old"},
                {"datetime": 1782604800, "headline": "Inside"},
                {"datetime": 1782691200, "headline": "Later"},
            ]

    source = FakeFinnhubSource(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    # 1782518400 = 2026-06-27 00:00 UTC, 1782604800 = 2026-06-28 00:00 UTC, 1782691200 = 2026-06-29 00:00 UTC
    start_date = date(2026, 6, 28)
    end_date = date(2026, 6, 29)

    filtered = await source.fetch_world_news(limit=10, start_date=start_date, end_date=end_date)
    limited = await source.fetch_world_news(limit=1, start_date=start_date, end_date=end_date)

    assert [item["title"] for item in filtered] == ["Inside", "Later"]
    assert [item["title"] for item in limited] == ["Inside"]


async def test_finnhub_reports_http_status_for_route_decisions():
    class FakeFinnhubSource(FinnhubSource):
        async def _get(self, path, params):
            raise SourceHttpError("Finnhub request failed: 429", status_code=429)

    source = FakeFinnhubSource(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    with pytest.raises(SourceHttpError) as excinfo:
        await source.fetch_news("AAPL", limit=5)
    assert excinfo.value.status_code == 429 and excinfo.value.fatal


async def test_finnhub_error_object_is_a_failed_request_not_an_empty_page():
    from openbb_finance.sources.base import SourceError

    class Erroring(FinnhubSource):
        async def _get(self, path, params):
            return {"error": "service rejected the request"}

    source = Erroring(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    with pytest.raises(SourceError, match="unexpected Finnhub news payload: dict"):
        await source.fetch_news("aapl", limit=5, start_date=date(2026, 6, 28), end_date=date(2026, 6, 28))
    with pytest.raises(SourceError, match="unexpected Finnhub news payload: dict"):
        await source.fetch_world_news(limit=5, start_date=date(2026, 6, 28), end_date=date(2026, 6, 28))


async def test_finnhub_out_of_range_epoch_is_dropped_not_stamped_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: an epoch the platform cannot represent must never surface as the newest news."""
    from openbb_finance.sources.finnhub import _parse_datetime

    assert _parse_datetime(10**20) is None and _parse_datetime(-(10**20)) is None
    assert _parse_datetime(1764220800) is not None and _parse_datetime("1764220800") is not None

    class HugeEpoch(FinnhubSource):
        async def _get(self, path, params):
            return [
                {"datetime": 10**20, "headline": "broken", "url": "https://fh/1", "source": "wire"},
                {"datetime": 1764220800, "headline": "real", "url": "https://fh/2", "source": "wire"},
            ]

    source = HugeEpoch(SourceConfig(name="finnhub", enabled=True, api_key="token"))
    rows = await source.fetch_world_news(None)
    assert [r["title"] for r in rows] == ["real"]
