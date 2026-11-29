from datetime import date, datetime, timezone

import pytest
from openbb_finance.sources.base import SourceError
from openbb_finance.sources.futunn import (
    _CALENDAR_GROUP_DATE_KEY,
    ALL_NATION_CODES,
    ALL_STAR_LEVELS,
    _extract_calendar_page,
    _extract_calendar_records,
    _flash_news_records_of,
    _normalize_earnings,
    _normalize_economic,
    _normalize_news,
    futu_region_code,
)


def _economic_page(items: dict[str, list[dict]], **extra) -> dict:
    return {"code": 0, "message": "成功", "data": {"list": items, "seqMark": "1", "hasMore": 0, "total": "1", **extra}}


def test_futunn_economic_calendar_extracts_nested_records_as_utc():
    payload = _economic_page(
        {
            "2026/11/20": [
                {
                    "itemType": 1004,
                    "itemData": {
                        "articleId": "calendar_economic_1",
                        "itemName": "經濟數據",
                        "timestamp": "1795136400",  # 2026-11-20 01:00 UTC
                        "title": "中國五年期貸款市場報價利率",
                        "country": "中國",
                        "star": 3,
                        "previous": "3.50",
                        "consensus": "3.50",
                        "actual": "3.5",
                    },
                }
            ]
        }
    )

    records = _extract_calendar_records(payload["data"])
    result = _normalize_economic(records[0])

    assert result["date"] == datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)
    assert result["country"] == "CN"
    assert result["event"] == "中國五年期貸款市場報價利率"
    assert result["category"] == "經濟數據"
    assert result["importance"] == "3"
    assert result["consensus"] == "3.50"
    assert result["actual"] == "3.5"
    assert result["source"] == "futunn"
    assert result["event_id"] == "calendar_economic_1"


def test_futunn_economic_calendar_keeps_empty_strings_as_missing_and_zero_as_data():
    result = _normalize_economic(
        {
            "itemData": {
                "timestamp": "1777392000",
                "country": "CN",
                "star": 0,
                "consensus": "",
                "forecast": 0,
                "previous": "1.0",
                "title": "CPI yoy",
            }
        }
    )

    assert result["country"] == "CN"
    assert result["importance"] == "0"  # a real zero star is data
    assert result["consensus"] == 0  # "" skipped, forecast=0 kept
    assert result["actual"] is None


def test_futunn_region_labels_normalize_to_iso_codes():
    assert futu_region_code("美國") == "US"
    assert futu_region_code("United States") == "US"
    assert futu_region_code("中國臺灣") == "TW"
    assert futu_region_code("EU") == "EU"
    assert futu_region_code("") is None


def test_futunn_economic_calendar_params_use_repeated_array_keys():
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.futunn import FutunnSource

    every = FutunnSource.economic_calendar_params(date(2026, 11, 20), date(2026, 11, 20), region=None)
    assert ("tabs", "4") in every and ("clientLang", "1") in every
    assert ("startTime", "2026/11/20") in every and ("endTime", "2026/11/20") in every  # same-day end is sent
    assert [v for k, v in every if k == "nation[]"] == list(ALL_NATION_CODES)
    assert [v for k, v in every if k == "star[]"] == list(ALL_STAR_LEVELS)

    us = FutunnSource.economic_calendar_params(date(2026, 11, 20), date(2026, 11, 21), region="US")
    assert [v for k, v in us if k == "nation[]"] == ["5"]
    assert FutunnSource(SourceConfig(name="futunn", enabled=True)).enabled


def test_futunn_earnings_normalizes_listing_symbol_and_raw_codes():
    row = _normalize_earnings(
        {
            "_calendar_group_date": "2026/11/20",
            "itemData": {
                "timestamp": "1795104000",
                "stockCode": "09863",
                "stockMarket": "HK",
                "stockName": "零跑汽車",
                "pubType": 0,
                "changeRatio": "+1.60%",
                "changePrice": "440000000",
            },
        },
        market="hk",
    )
    assert row["report_date"] == date(2026, 11, 20)  # the provider's group date, not the UTC instant (11-19 16:00Z)
    assert row["symbol"] == "09863.HK"
    assert row["pub_type"] == 0 and row["change_ratio"] == "+1.60%"
    assert row["market"] == "hk" and row["source"] == "futunn" and row["eps_actual"] is None

    cn = _normalize_earnings(
        {
            "_calendar_group_date": "2026/10/30",
            "itemData": {"stockCode": "000001", "stockMarket": "SZ", "stockName": "平安银行"},
        },
        market="cn",
    )
    assert cn["symbol"] == "000001.XSHE"


def test_futunn_news_normalizes_search_records():
    result = _normalize_news(
        {
            "title": "SPY、QQQ、<em>AAPL</em>",
            "publish_time": "1777467758",
            "url": "https://news.futunn.com/post/72302179",
        },
        query="AAPL",
    )

    assert result["date"] == datetime(2026, 4, 29, 13, 2, 38, tzinfo=timezone.utc)  # epoch decoded as UTC
    assert result["title"] == "SPY、QQQ、AAPL"
    assert result["url"] == "https://news.futunn.com/post/72302179"
    assert result["symbols"] is None  # the query code is a search term, never a provider tag


def test_futunn_news_keeps_provider_tags_only():
    # relatedStocks attached by the provider survive (as openbb symbols); nothing is fabricated from the query.
    tagged = _normalize_news({"title": "中钨高新新闻", "publish_time": "1777467758", "relatedStocks": ["000657"]})
    assert tagged["symbols"] == "000657.XSHE"
    untagged = _normalize_news({"title": "中钨高新新闻", "publish_time": "1777467758"}, query="000657.XSHE")
    assert untagged["symbols"] is None


def test_futunn_flash_news_extracts_nested_records():
    payload = {
        "data": {
            "data": {
                "news": [
                    {
                        "content": "以色列总统：英国政府必须采取紧急行动。",
                        "detailUrl": "https://news.futunn.com/flash/20234893",
                        "time": "1777468837",
                    }
                ]
            }
        }
    }

    records = _flash_news_records_of(payload)
    result = _normalize_news(records[0])

    assert result["date"] == datetime(2026, 4, 29, 13, 20, 37, tzinfo=timezone.utc)
    assert result["title"] == "以色列总统：英国政府必须采取紧急行动。"
    assert result["url"] == "https://news.futunn.com/flash/20234893"


def test_futunn_calendar_malformed_list_shapes_are_failures_not_empty_pages():
    """``{"list": {"2026-11-20": 42}}`` or a scalar ``list`` must raise: a silently empty day is worse
    than a reported page failure."""
    # A broken *group* costs only that date: the other dates' events survive and the bad group is counted.
    # The bad group is a dropped entry, not a read position (``positions_read`` is 1: only the valid row).
    assert _extract_calendar_page({"list": {"2026-11-20": 42, "2026-11-21": [{"title": "ok"}]}}) == (
        [{"title": "ok", _CALENDAR_GROUP_DATE_KEY: "2026-11-21"}],
        1,
        1,
    )
    with pytest.raises(SourceError, match="no event objects"):
        _extract_calendar_records({"list": {"2026-11-20": 42}})  # nothing valid at all: a failed page
    with pytest.raises(SourceError, match="unexpected shape"):
        _extract_calendar_records({"list": 42})
    with pytest.raises(SourceError, match="not an object"):
        _extract_calendar_records([1, 2])
    # A well-formed page with a non-dict item drops only that item.
    assert [r["title"] for r in _extract_calendar_records({"list": [{"title": "ok"}, 5, None]})] == ["ok"]


def test_futunn_earnings_item_without_item_data_drops_itself_and_keeps_its_neighbours():
    page = _economic_page(
        {
            "2026/11/20": [
                {"itemType": 1004, "itemData": None},
                {
                    "itemType": 1004,
                    "itemData": {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent", "pubType": 1},
                },
                {
                    "itemType": 1004,
                    "itemData": {"stockCode": "000001", "stockMarket": "SZ", "stockName": "PAOC", "pubType": 2},
                },
            ]
        }
    )
    import contextlib

    rows, malformed, _ = _extract_calendar_page(page["data"])
    assert len(rows) == 2 and malformed == 1  # the null-itemData wrapper is dropped and counted at page level
    out = []
    for item in rows:
        with contextlib.suppress(Exception):
            out.append(_normalize_earnings(item, market="hk")["symbol"])
    assert out == [
        "00700.HK",
        "000001.XSHE",
    ]  # both valid items survive (leading zeros kept); the broken one is dropped


def test_futunn_news_publisher_comes_from_the_outlet_field():
    row = _normalize_news({"title": "T", "time": 1763923200, "source": "信報", "url": "https://x/1"})
    assert row["publisher"] == "信報" and row["source"] == "futunn"
    assert _normalize_news({"title": "T", "time": 1763923200})["publisher"] is None


def test_futunn_news_time_that_overflows_in_utc_has_no_instant():
    """F21: an offset print that parses but cannot exist in UTC follows the no-valid-instant path at parse time."""
    from openbb_finance.sources.futunn import _parse_news_datetime

    assert _parse_news_datetime("9999-12-31T23:59:59-05:00") is None
    assert _parse_news_datetime("9999-12-31T23:59:59+05:00") == datetime(9999, 12, 31, 18, 59, 59, tzinfo=timezone.utc)
    assert _parse_news_datetime("2026-11-27T10:00:00+08:00") == datetime(2026, 11, 27, 2, 0, 0, tzinfo=timezone.utc)


def test_futunn_adapter_direct_paths_isolate_a_null_item_data():
    """F22: ``{"itemData": null}`` must not raise out of the adapter's own fetch methods."""
    import asyncio

    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.futunn import FutunnSource

    class NullItem(FutunnSource):
        async def calendar_page(self, params, seq_mark):
            tabs = dict(params)["tabs"]
            good = (
                {"itemType": 1004, "itemData": {"stockCode": "00700", "stockMarket": "HK", "stockName": "Tencent"}}
                if tabs == "1"
                else {
                    "itemType": 1004,
                    "itemData": {"title": "CPI", "country": "美國", "star": 3, "timestamp": "1781800000"},
                }
            )
            return {"list": {"2026/11/20": [{"itemType": 1004, "itemData": None}, good]}, "seqMark": "", "hasMore": 0}

    src = NullItem(SourceConfig(name="futunn", enabled=True))
    rows = asyncio.run(src.fetch_economic_calendar(date(2026, 11, 20), date(2026, 11, 20)))
    assert [r["event"] for r in rows] == ["CPI"]
    rows = asyncio.run(src.fetch_earnings_calendar(date(2026, 11, 20), date(2026, 11, 20), market="hk"))
    assert [r["symbol"] for r in rows] == ["00700.HK"]


def test_a_broken_date_group_is_never_a_read_position():
    """Round-13 review: a non-list group is a dropped entry, never a position the page delivered.

    Counting it as one would let it stand in for a row that never arrived (hiding a short page), and
    a broken group beyond the page's range would be blamed as a loss it never was.
    """
    page = {"2026/11-20": 42, "2026-11-21": [{"title": "ok"}], "2026-11-22": None}
    records, malformed, positions = _extract_calendar_page(dict(page, **{"list": page}))
    assert [r["title"] for r in records] == ["ok"]
    assert malformed == 2 and positions == 1  # two broken containers, one delivered row
    # A range of one position: only the first group is read, so the broken groups are out of range.
    records, malformed, positions = _extract_calendar_page(
        {"list": {"2026-11-21": [{"title": "ok"}], "2026-11-22": None}}, raw_cap=1
    )
    assert [r["title"] for r in records] == ["ok"] and malformed == 0 and positions == 1
