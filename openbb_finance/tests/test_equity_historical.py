from datetime import date, datetime
from types import SimpleNamespace

import pytest
from openbb_finance.models.equity_historical import (
    FinanceEquityHistoricalData,
    FinanceEquityHistoricalFetcher,
    FinanceEquityHistoricalQueryParams,
)


class FakeRegistry:
    def ordered_by_names(self, names):
        assert names == ["tdx", "tickflow", "baostock", "akshare"]
        return [
            SimpleNamespace(
                name="tdx",
                fetch_price=self.fetch_price,
            )
        ]

    async def fetch_price(self, query):
        return [
            {
                "symbol": query.symbol,
                "date": date(2026, 4, 24),
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.5,
                "volume": 100,
                "source": "tdx",
            }
        ]


@pytest.mark.anyio
async def test_equity_historical_uses_routed_source():
    data = await FinanceEquityHistoricalFetcher.aextract_data(
        FinanceEquityHistoricalQueryParams(
            symbol="600519.XSHG",
            start_date=date(2026, 4, 24),
            end_date=date(2026, 4, 24),
        ),
        credentials=None,
        registry=FakeRegistry(),
    )

    result = FinanceEquityHistoricalFetcher.transform_data(
        FinanceEquityHistoricalQueryParams(symbol="600519.XSHG"),
        data,
    )

    assert len(result.result) == 1
    assert isinstance(result.result[0], FinanceEquityHistoricalData)
    assert result.result[0].symbol == "600519.XSHG"
    assert result.result[0].source == "tdx"
    assert result.metadata == {"returned": 1, "filtered": 1}


def test_equity_historical_preserves_intraday_datetime():
    moment = datetime(2026, 5, 6, 9, 35)
    result = FinanceEquityHistoricalFetcher.transform_data(
        FinanceEquityHistoricalQueryParams(symbol="600519.XSHG", interval="5m"),
        [
            {
                "symbol": "600519.XSHG",
                "date": moment,
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.5,
                "volume": 100,
                "source": "tdx",
            }
        ],
    )

    assert result.result[0].date == moment
