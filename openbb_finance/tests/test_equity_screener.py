"""Tests for equity screener functionality."""

import asyncio
import sys
import types
from unittest.mock import AsyncMock

import pandas as pd
import pytest
from openbb_finance.models.equity_screener import (
    FinanceEquityScreenerData,
    FinanceEquityScreenerFetcher,
    FinanceEquityScreenerQueryParams,
)

from openbb_finance import ParameterValidationError, api


class FakeField:
    def __init__(self, name, label):
        self.name = name
        self.label = label

    def __ge__(self, value):
        return (">=", self.name, value)

    def __le__(self, value):
        return ("<=", self.name, value)

    def between(self, minimum, maximum):
        return ("between", self.name, minimum, maximum)

    def isin(self, values):
        return ("in", self.name, values)


class FakeMarket:
    AMERICA = "america"
    HONGKONG = "hongkong"
    CHINA = "china"
    ALL = "all"


class FakeStockField:
    DESCRIPTION = FakeField("DESCRIPTION", "Description")
    NAME = FakeField("NAME", "Name")
    PRICE = FakeField("PRICE", "Price")
    CHANGE_PERCENT = FakeField("CHANGE_PERCENT", "Change %")
    VOLUME = FakeField("VOLUME", "Volume")
    MARKET_CAPITALIZATION = FakeField("MARKET_CAPITALIZATION", "Market Capitalization")
    SECTOR = FakeField("SECTOR", "Sector")
    RELATIVE_STRENGTH_INDEX_14 = FakeField("RELATIVE_STRENGTH_INDEX_14", "Relative Strength Index (14)")
    EXPECTED_ANNUAL_DIVIDENDS = FakeField("EXPECTED_ANNUAL_DIVIDENDS", "Expected Annual Dividends")


class FakeStockScreener:
    last_instance = None

    def __init__(self):
        self.markets = [FakeMarket.AMERICA]
        self.range = [0, 150]
        self.selected = []
        self.filters = []
        FakeStockScreener.last_instance = self

    def set_markets(self, market):
        self.markets = [market]
        return self

    def set_range(self, start, end):
        self.range = [start, end]
        return self

    def select(self, *fields):
        self.selected = list(fields)
        return self

    def where(self, condition):
        self.filters.append(condition)
        return self

    def get(self):
        rows = [
            {
                "Symbol": "NASDAQ:AAPL",
                "Description": "Apple Inc.",
                "Name": "AAPL",
                "Price": 150.0,
                "Change %": 1.0,
                "Volume": 100,
                "Market Capitalization": 1_000_000.0,
                "Sector": "Technology",
                "Relative Strength Index (14)": 50.0,
                "Expected Annual Dividends": 1.23,
            }
        ]
        return pd.DataFrame(rows)


def install_fake_tvscreener(monkeypatch):
    fake_module = types.SimpleNamespace(
        Market=FakeMarket,
        StockField=FakeStockField,
        StockScreener=FakeStockScreener,
    )
    monkeypatch.setitem(sys.modules, "tvscreener", fake_module)
    FakeStockScreener.last_instance = None


def test_equity_screener_query_params_defaults():
    params = FinanceEquityScreenerQueryParams(filters='{"PRICE": {"min": 1}}')  # a predicate is mandatory
    assert params.market is None
    assert params.limit == 150
    assert params.price_min is None
    assert params.price_max is None
    assert params.change_percent_min is None
    assert params.change_percent_max is None
    assert params.volume_min is None
    assert params.volume_max is None
    assert params.market_cap_min is None
    assert params.market_cap_max is None
    assert params.rsi_min is None
    assert params.rsi_max is None
    assert params.sector is None


def test_equity_screener_query_params_with_values():
    params = FinanceEquityScreenerQueryParams(
        market="america",
        limit=50,
        price_min=50.0,
        price_max=200.0,
        change_percent_min=5.0,
        volume_min=1000000,
        sector=["Technology"],
    )
    assert params.market == "america"
    assert params.limit == 50
    assert params.price_min == 50.0
    assert params.price_max == 200.0
    assert params.change_percent_min == 5.0
    assert params.volume_min == 1000000
    assert params.sector == ["Technology"]


def test_equity_screener_query_params_accepts_sector_string():
    params = FinanceEquityScreenerQueryParams(sector="Technology")
    assert params.sector == "Technology"


def test_tradingview_symbol_normalization():
    from openbb_finance.sources.tradingview import _normalize_tradingview_symbol

    assert _normalize_tradingview_symbol("NASDAQ:AAPL") == "AAPL"
    assert _normalize_tradingview_symbol("NYSE:BRK.B") == "BRK.B"
    assert _normalize_tradingview_symbol("HKEX:700") == "0700.HK"
    assert _normalize_tradingview_symbol("HKEX:00700") == "0700.HK"
    assert _normalize_tradingview_symbol("HKEX:HSI") == "HSI"
    assert _normalize_tradingview_symbol("SSE:600519") == "600519.XSHG"
    assert _normalize_tradingview_symbol("SZSE:000001") == "000001.XSHE"
    assert _normalize_tradingview_symbol("600519.SH") == "600519.XSHG"


def test_equity_screener_data_validation():
    data = FinanceEquityScreenerData(
        symbol="AAPL",
        name="Apple Inc.",
        price=150.0,
        change_percent=2.5,
        volume=1000000,
        market_cap=2500000000000,
        sector="Technology",
    )
    assert data.symbol == "AAPL"
    assert data.name == "Apple Inc."
    assert data.price == 150.0
    assert data.change_percent == 2.5


def test_screener_registered_as_command():
    described = api.describe("equity.screener")
    assert described["dynamic_schema"] is True
    limit = next(p for p in described["params"] if p["name"] == "limit")
    assert limit["default"] == 150
    assert described["reference"]["kind"] == "tradingview_stock_fields"
    assert "tvscreener_version" in described["reference"]


def test_tradingview_applies_json_filter_for_common_field(monkeypatch):
    install_fake_tvscreener(monkeypatch)
    from openbb_finance.sources.tradingview import fetch_equity_screener

    asyncio.run(fetch_equity_screener(filters={"PRICE": {"min": 10000}}, limit=1))

    screener = FakeStockScreener.last_instance
    assert screener is not None
    assert (">=", "PRICE", 10000) in screener.filters


def test_tradingview_global_market_uses_all(monkeypatch):
    install_fake_tvscreener(monkeypatch)
    from openbb_finance.sources.tradingview import fetch_equity_screener

    asyncio.run(fetch_equity_screener(market="global", limit=1))

    screener = FakeStockScreener.last_instance
    assert screener is not None
    assert screener.markets == [FakeMarket.ALL]


def test_tradingview_sets_range_for_large_limit(monkeypatch):
    install_fake_tvscreener(monkeypatch)
    from openbb_finance.sources.tradingview import fetch_equity_screener

    asyncio.run(fetch_equity_screener(limit=500))

    screener = FakeStockScreener.last_instance
    assert screener is not None
    assert screener.range == [0, 500]


def test_tradingview_custom_fields_keep_symbol(monkeypatch):
    install_fake_tvscreener(monkeypatch)
    from openbb_finance.sources.tradingview import fetch_equity_screener

    result = asyncio.run(fetch_equity_screener(fields=["EXPECTED_ANNUAL_DIVIDENDS"], limit=1))

    screener = FakeStockScreener.last_instance
    assert screener is not None
    assert FakeStockField.EXPECTED_ANNUAL_DIVIDENDS in screener.selected
    assert result == [{"symbol": "AAPL", "Expected Annual Dividends": 1.23, "source_symbol": "NASDAQ:AAPL"}]


@pytest.mark.anyio
async def test_equity_screener_fetcher_with_filters(monkeypatch):
    mock_data = [
        {
            "symbol": "AAPL",
            "name": "Apple Inc.",
            "price": 150.0,
            "change_percent": 3.5,
            "volume": 50000000,
            "market_cap": 2500000000000,
            "sector": "Technology",
        },
        {
            "symbol": "MSFT",
            "name": "Microsoft Corporation",
            "price": 380.0,
            "change_percent": 4.2,
            "volume": 30000000,
            "market_cap": 2800000000000,
            "sector": "Technology",
        },
    ]

    extract_data = AsyncMock(return_value=mock_data)
    monkeypatch.setattr(FinanceEquityScreenerFetcher, "extract_data", extract_data)

    result = await api.afetch("equity.screener", market="america", limit=50, change_percent_min=3.0)

    assert len(result.records) == 2
    assert all(isinstance(row, FinanceEquityScreenerData) for row in result.records)
    assert result.records[0].symbol == "AAPL"
    assert result.records[1].symbol == "MSFT"
    extract_data.assert_awaited_once()


def test_equity_screener_rejects_invalid_filter_json_before_any_request(monkeypatch):
    called = AsyncMock()
    monkeypatch.setattr("openbb_finance.sources.tradingview.fetch_equity_screener", called)
    with pytest.raises(ParameterValidationError, match="Invalid filters JSON"):
        api.fetch("equity.screener", filters="x")
    called.assert_not_awaited()


def test_equity_screener_requires_a_predicate_before_any_request(monkeypatch):
    called = AsyncMock()
    monkeypatch.setattr("openbb_finance.sources.tradingview.fetch_equity_screener", called)
    with pytest.raises(ParameterValidationError, match="equity.screener.fields"):
        api.fetch("equity.screener", market="america", limit=50)
    called.assert_not_awaited()


def test_equity_screener_fields_list_is_coerced_to_json(monkeypatch):
    async def fetch_equity_screener(**kwargs):
        assert kwargs["fields"] == ["SYMBOL", "NAME"]
        return [{"symbol": "AAPL"}]

    monkeypatch.setattr("openbb_finance.sources.tradingview.fetch_equity_screener", fetch_equity_screener)
    result = api.fetch("equity.screener", volume_min=1, fields=["SYMBOL", "NAME"])
    assert result.records[0].symbol == "AAPL"


@pytest.mark.anyio
async def test_equity_screener_splits_sector_string(monkeypatch):
    captured = {}

    async def fetch_equity_screener(**kwargs):
        captured.update(kwargs)
        return [{"symbol": "AAPL"}]

    monkeypatch.setattr(
        "openbb_finance.sources.tradingview.fetch_equity_screener",
        fetch_equity_screener,
    )

    query = FinanceEquityScreenerQueryParams(sector="Technology,Healthcare")
    await FinanceEquityScreenerFetcher.aextract_data(query, credentials=None)

    assert captured["sector"] == ["Technology", "Healthcare"]


def _network_available(host: str = "scanner.tradingview.com", port: int = 443, timeout: float = 5.0) -> bool:
    """Whether the TradingView scanner endpoint accepts TCP connections (so a live run is possible)."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@pytest.mark.anyio
@pytest.mark.skipif(not _network_available(), reason="no network route to scanner.tradingview.com")
async def test_tradingview_source_integration():
    """Live integration test for the TradingView source: a real screen over the network.

    Only the network is real — the call goes through the same ``fetch_equity_screener`` the
    ``equity.screener`` command uses (tvscreener over HTTPS), so this verifies the installed
    tvscreener version still speaks the scanner's protocol and the field names we send still exist.
    """
    from openbb_finance.sources.tradingview import fetch_equity_screener

    result = await fetch_equity_screener(
        market="america",
        change_percent_min=5.0,
        limit=5,
    )

    assert isinstance(result, list)
    assert len(result) <= 5
    assert result, "expected at least one US symbol with a >= 5% move on a trading day"
    first = result[0]
    assert "symbol" in first and first["symbol"]
    assert first.get("change_percent") is None or first["change_percent"] >= 5.0
