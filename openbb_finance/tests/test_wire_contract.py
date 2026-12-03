"""Wire-level acceptance of the ConvexValue request contract (review C3 / F1 / F2 / F16).

Every test here drives the **real** transport (``cv._post``) through ``httpx.MockTransport``: no
``fetch_fmp`` fake, so the budget accounting, the stop flag and the retry rule are exercised the way
production runs them. The API key is a fixture; nothing leaves the socket.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from conftest import FakeRegistry
from openbb_finance.sources import convexvalue as cv

from openbb_finance import QueryError, api

pytestmark = pytest.mark.anyio


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Patch the HTTP client to a mock transport; the test installs ``wire.handler``."""
    requests: list[httpx.Request] = []
    holder: dict[str, Any] = {"handler": lambda request: httpx.Response(200, json=[])}

    def dispatch(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return holder["handler"](request)

    transport = httpx.MockTransport(dispatch)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    monkeypatch.setattr(cv, "_client_by_loop", {}, raising=False)
    monkeypatch.setenv("CV_API_KEY", "test-fixture-key")
    monkeypatch.setattr(cv, "_RETRY_BACKOFF", (0.0, 0.0), raising=False)
    holder["set"] = lambda handler: holder.__setitem__("handler", handler)
    holder["requests"] = requests
    return holder  # type: ignore[return-value]


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    import openbb_finance.models._routed as routed

    fake = FakeRegistry()
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


def _filing(symbol: str, accepted: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "acceptedDate": accepted,
        "filingDate": accepted[:10],
        "formType": "4",
        "cik": "1",
        "link": f"https://sec/{accepted}",
        "finalLink": f"https://sec/{accepted}/doc",
    }


async def test_wire_400_dispatch_cap_keeps_the_rows_read_and_names_the_unread_segment(wire: Any) -> None:
    """F1: the wire-level budget bounds a segmented read at 400 real dispatches; the rows read stay,
    ``total`` is unknown, and the gap names the exact segment that was refused (review F1)."""
    wire["set"](lambda request: httpx.Response(200, json=[{"date": "1950-01-01", "month1": 0.01}]))
    result = api.fetch("economy.treasury-rates", start_date="1900-01-01", end_date="2010-01-01")
    assert len(wire["requests"]) == 400
    assert result.metadata["coverage"][0]["requests"] == 400
    assert result.metadata["coverage"][0]["gaps"][0]["message"] == "request budget exhausted"
    assert result.metadata["coverage"][0]["gaps"][0]["scope"].startswith("treasury-rates/")
    assert result.metadata["truncated"] is True


async def test_wire_429_stops_the_sibling_chamber(wire: Any, registry: FakeRegistry) -> None:
    """F2: a 429 from the senate feed sets the shared stop flag; the house feed dispatches nothing."""
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if "senate-latest" in request.url.path:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, json=[])

    wire["set"](handler)
    with pytest.raises(QueryError):
        api.fetch("government.trades", chamber="all", limit=5)
    assert [p for p in paths if "senate-latest" in p] == ["/api/data/fmp/stable/senate-latest"]
    assert not [p for p in paths if "house-latest" in p], paths


async def test_wire_401_is_never_retried_and_stops_the_source(wire: Any, registry: FakeRegistry) -> None:
    paths: list[str] = []
    wire["set"](lambda request: (paths.append(request.url.path), httpx.Response(401, text="bad key"))[1])
    with pytest.raises(QueryError):
        api.fetch("equity.filings", symbol="AAPL", form_type="4")
    assert len(paths) == 1 and paths[0] == "/api/data/fmp/stable/sec-filings-search/symbol"


async def test_wire_5xx_retries_cost_a_request_each(wire: Any, registry: FakeRegistry) -> None:
    """A 5xx is retried and every attempt charges the budget; after the retries the chain is a gap."""
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        return httpx.Response(503, text="down")

    wire["set"](handler)
    with pytest.raises(QueryError):
        api.fetch("equity.filings", symbol="AAPL", limit=5)
    assert counter["n"] == 3  # 1 + 2 retries


async def test_wire_mixed_page_is_a_reported_gap_and_a_repeat_is_a_stall(wire: Any, registry: FakeRegistry) -> None:
    """F16: a page mixing valid and malformed rows keeps the valid ones and reports the bad ones; a page
    repeating the previous one is a stall, never read to the budget's end."""
    good = _filing("AAPL", "2026-01-15 10:00:00")

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        page = json.loads(request.content).get("page", 0)
        return httpx.Response(200, json=[dict(good), 7] if page == 0 else [dict(good)])

    wire["set"](handler)
    result = api.fetch("equity.filings", symbol="AAPL", limit=5)
    assert [r.symbol for r in result.records] == ["AAPL"]
    messages = [g["message"] for c in result.metadata["coverage"] for g in c["gaps"]]
    assert any("malformed" in m for m in messages) and any("repeats" in m for m in messages)
    assert len(wire["requests"]) == 2  # page 0 (mixed), page 1 (repeat) — stopped, not read to 400


async def test_wire_extended_branches_send_the_documented_paths(wire: Any, registry: FakeRegistry) -> None:
    """C3: the extended branches send their documented CV path with the documented identifiers."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append((request.url.path.replace("/api/data/fmp/stable/", ""), json.loads(request.content or b"{}")))
        if request.url.path.endswith("/treasury-rates"):
            from datetime import date, timedelta

            frm = json_body.get("from") if (json_body := json.loads(request.content or b"{}")) else None
            to = json_body.get("to", "2026-11-27") if json_body else "2026-11-27"
            start = date.fromisoformat(frm) if frm else date(2026, 11, 27)
            end = date.fromisoformat(to)
            return httpx.Response(
                200,
                json=[
                    {"date": (end - timedelta(days=i)).isoformat(), "month1": 0.0412}
                    for i in range((end - start).days + 1)
                ],
            )
        if request.url.path.endswith("/search-symbol"):
            return httpx.Response(200, json=[{"symbol": "AAPL", "name": "Apple"}])
        return httpx.Response(200, json=[])

    wire["set"](handler)
    # Only the CV source is registered, so every command below is routed to it.
    api.fetch("equity.filings", symbol="AAPL", form_type="10-K", to_date="2021-01-15")
    assert seen[-1][0] == "sec-filings-search/symbol" and seen[-1][1]["from"] == "2020-01-17"  # 365 days
    seen.clear()
    api.fetch("equity.filings", form_type="10-K", to_date="2021-01-15")
    assert seen[-1][0] == "sec-filings-search/form-type" and seen[-1][1]["from"] == "2020-10-18"  # 90 days
    seen.clear()
    api.fetch("equity.filings", has_financials=True, to_date="2021-01-15")
    assert seen[-1][0] == "sec-filings-financials" and "from" not in seen[-1][1] and seen[-1][1]["to"] == "2021-01-15"
    seen.clear()
    seen.clear()
    api.fetch("economy.treasury-rates", end_date="2026-11-27")
    # The lone end_date looks back 90 days, read as <=30-day closed segments (the endpoint clips a
    # longer window): the first starts 89 days before the end, the last ends on the end date.
    assert (
        seen[0][0] == "treasury-rates"
        and seen[0][1]["from"] == "2026-08-30"
        and seen[-1][1]["to"] == "2026-11-27"
        and len(seen) == 3
    )
    seen.clear()
    api.fetch("economy.indicators", symbol="30YearFixedRateMortgageAverage", end_date="2026-02-26")
    # The lone end_date looks back 365 days; the segments partition the window exactly.
    from datetime import date, timedelta

    assert [r[0] for r in seen] == ["economic-indicators"] * 2
    assert seen[0][1]["name"] == "30YearFixedRateMortgageAverage"
    # A lone end_date looks back FMP_INDICATOR_LOOKBACK_DAYS (365): the window is 2025-02-27..2026-02-26,
    # partitioned into a <=360-day segment and its tail.
    assert date.fromisoformat(seen[0][1]["from"]) == date(2026, 2, 26) - timedelta(days=364)
    assert date.fromisoformat(seen[0][1]["to"]) < date(2026, 2, 26)
    assert date.fromisoformat(seen[1][1]["from"]) == date.fromisoformat(seen[0][1]["to"]) + __import__(
        "datetime"
    ).timedelta(days=1)
    assert seen[1][1]["to"] == "2026-02-26"
    seen.clear()
    api.fetch("government.trades", chamber="house", symbol="AAPL")
    assert seen[-1][0] == "house-trades" and seen[-1][1]["symbol"] == "AAPL" and seen[-1][1]["limit"] == 100
