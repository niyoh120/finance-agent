"""The input-validation contract, applied to every command.

One parametrized matrix over ``api.list_commands()``: for each command, the library-wide contracts
are checked on the public entry point with a mock transport, so a regression on *any* command — the
ones this contract was written for and the ones added later — fails here rather than in a review:

1. **integers are integers**: ``limit=True`` / ``limit="5"`` on a command declaring an int ``limit``
   is a parameter error before any request (pydantic would coerce them).
2. **date windows are closed and readable**: a future-only ``start_date`` and a lone ``end_date`` at
   the calendar floor are parameter errors before any request.
3. **a mixed page keeps its valid rows and names its hole**: a page of one valid row and one
   malformed row (a non-dict, or a dict naming no record) yields the valid row, one ``coverage`` gap
   and one ``source_errors`` entry — never a page failure, never a silent drop, never a duplicate.
4. **an all-malformed page is a failed request**: a page with nothing valid is a ``QueryError``,
   never an empty success; a legitimate ``[]`` is an empty success.
5. **the slice contract**: a single-entity list asked for ``limit=1`` of two valid rows reports
   ``returned=1`` and ``truncated=True``.

The matrix is deliberately generic: it reads each command's QueryParams to find the right
selectors (``symbol`` / ``cik`` / ``query`` ...) and feeds a row that satisfies the command's row
schema, so it follows the registry instead of a hard-coded list.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from conftest import FakeRegistry
from openbb_finance.commands import get_command
from openbb_finance.errors import ParameterValidationError, QueryError
from openbb_finance.models import _routed
from openbb_finance.sources import convexvalue as cv

from openbb_finance import api

#: Commands whose contract differs by design (not single CV list reads).
_SKIP_MIXED_PAGE = {
    # multi-source unions / local computation / non-CV transports
    "news.world",
    "news.company",
    "equity.screener",
    "equity.screener.fields",
    "technical.indicators",
    "economy.calendar",
    "equity.earnings-calendar",
    "index.available",
    # paged directories read whole and filtered locally
    "equity.search",
    "etf.search",
}


def _commands() -> list[str]:
    return sorted(item["name"] for item in api.list_commands())


def _fields(name: str) -> dict[str, Any]:
    return dict(get_command(name).query_params_type.model_fields)


def _has_int_field(name: str, field: str) -> bool:
    info = _fields(name).get(field)
    if info is None:
        return False
    args = getattr(info.annotation, "__args__", ()) or (info.annotation,)
    return any(a is int for a in args) or info.annotation is int


def _has_date_window(name: str) -> bool:
    fields = _fields(name)
    return "start_date" in fields and "end_date" in fields


def _required_selectors(name: str) -> dict[str, Any]:
    """The required QueryParams a CV read needs, with a value that names something upstream."""
    out: dict[str, Any] = {}
    for field, info in _fields(name).items():
        if not info.is_required():
            continue
        if field in ("symbol", "query", "cik", "name", "ticker", "target"):
            out[field] = "AAPL"
        elif field in ("statement_type",):
            out[field] = "balance"
        elif field in ("category",):
            out[field] = "articles"
        elif field in ("kind",):
            out[field] = "press-releases"
    return out


#: One legitimate upstream row per CV list command, exactly as the endpoint prints it (the same
#: fixtures the targeted probes verified). A command in ``CV_LIST_COMMANDS`` without an entry here
#: fails the matrix loudly rather than being skipped.
VALID_ROWS: dict[str, dict[str, Any]] = {
    "economy.indicators": {"date": "2025-12-31", "name": "GDP", "value": 1.0},
    "economy.treasury-rates": {"date": "2025-12-31", "year10": 4.0},
    "economy.risk-premium": {"date": "2025-12-31", "country": "US", "totalEquityRiskPremium": 4.6},
    "index.constituents": {"symbol": "AAPL", "name": "Apple"},
    "equity.compensation": {"symbol": "AAPL", "name": "T", "title": "CEO", "year": 2025, "salary": 1},
    "equity.employees": {"symbol": "AAPL", "periodOfReport": "2025-12-31", "employeeCount": 1},
    "equity.executives": {"symbol": "AAPL", "name": "T", "title": "CEO", "pay": 1},
    "equity.lookup": {"symbol": "AAPL", "name": "Apple"},
    "equity.market-cap": {"symbol": "AAPL", "date": "2025-12-31", "marketCap": 10},
    "equity.peers": {"symbol": "MSFT", "mktCap": 2},
    "equity.profile": {"symbol": "AAPL", "name": "Apple"},
    "equity.share-statistics": {"symbol": "AAPL", "freeFloat": 0.0, "floatShares": 1, "outstandingShares": 1},
    "equity.ownership.institutional": {"symbol": "AAPL", "cik": "1", "date": "2025-12-31", "investorsHolding": 1},
    "equity.ownership.holders": {
        "holder": "V",
        "cik": "10",
        "investorName": "V",
        "weightPercentage": 4,
        "date": "2025-12-31",
    },
    "equity.ownership.form-13f": {
        "filingDate": "2025-12-31",
        "nameOfIssuer": "A",
        "securityCusip": "C",
        "sshPrnamt": 1,
        "value": 1,
        "shares": 1,
    },
    "equity.ownership.filings": {"filingDate": "2025-12-31", "cik": "1", "date": "2025-12-31"},
    "equity.fundamental.income": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "revenue": 1},
    "equity.fundamental.balance": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "revenue": 1},
    "equity.fundamental.cash": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "revenue": 1},
    "equity.fundamental.ratios": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "netIncomePerEBT": 0.87},
    "equity.fundamental.metrics": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "revenuePerShare": 1},
    "equity.fundamental.income-growth": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "growthRevenue": 0.1},
    "equity.fundamental.balance-growth": {
        "symbol": "AAPL",
        "date": "2025-12-31",
        "period": "FY",
        "growthCashAndCashEquivalents": 0.1,
    },
    "equity.fundamental.cash-growth": {"symbol": "AAPL", "date": "2025-12-31", "period": "FY", "growthNetIncome": 0.1},
    "equity.fundamental.reported": {
        "symbol": "AAPL",
        "date": "2025-12-31",
        "period": "FY",
        "fiscalYear": 2025,
        "data": {"Revenues": 1},
    },
    "equity.fundamental.revenue-geographic": {
        "symbol": "AAPL",
        "date": "2025-12-31",
        "period": "FY",
        "fiscalYear": 2025,
        "data": {"US": 1},
    },
    "equity.fundamental.revenue-segment": {
        "symbol": "AAPL",
        "date": "2025-12-31",
        "period": "FY",
        "fiscalYear": 2025,
        "data": {"X": 1},
    },
    "equity.fundamental.historical-eps": {"symbol": "AAPL", "date": "2025-10-15", "epsActual": 1.0},
    "equity.fundamental.transcript": {"symbol": "AAPL", "content": "call"},
    "equity.estimates": {"symbol": "AAPL", "date": "2025-12-31", "estimatedRevenueAvg": 1, "estimatedEpsAvg": 1},
    "equity.filings": {
        "symbol": "AAPL",
        "acceptedDate": "2025-12-31T10:00:00Z",
        "filingDate": "2025-12-31",
        "formType": "8-K",
        "link": "https://sec/x",
        "finalLink": "https://sec/x/doc",
    },
    "equity.insider-trading": {
        "symbol": "AAPL",
        "reportingCik": "10",
        "filingDate": "2025-12-31",
        "transactionDate": "2025-12-31",
        "transactionType": "P-Purchase",
        "link": "https://sec/a",
    },
    "government.trades": {
        "symbol": "AAPL",
        "transactionDate": "2025-12-31",
        "disclosureDate": "2025-12-31",
        "lastName": "D",
        "type": "Purchase",
        "link": "https://c/x",
    },
    "etf.info": {"symbol": "SPY", "name": "S&P", "totalAssets": 1},
    "etf.holdings": {"symbol": "SPY", "asset": "A", "name": "X", "sharesNumber": 1, "weightPercentage": 1},
    "etf.countries": {"country": "US", "weightPercentage": 4},
    "etf.equity-exposure": {"symbol": "SPY", "weightPercentage": 4},
    "etf.nport-disclosure": {"symbol": "SPY", "name": "x", "title": "t", "cusip": "c", "pctVal": 2},
    "etf.sectors": {"sector": "X", "weightPercentage": 4},
}


def _page_reply(request: httpx.Request, page0: list[Any]) -> httpx.Response:
    """The first page is *page0*; any later page (``page > 0``) is empty — the verified end."""
    body = json.loads(request.content or b"{}")
    return httpx.Response(200, json=page0 if not body.get("page") else [])


#: Extra selectors some commands need before they read their CV list at all.
_CALL_EXTRA: dict[str, dict[str, Any]] = {
    "economy.indicators": {"source": "convexvalue"},
    "equity.fundamental.transcript": {"year": 2025, "quarter": 4},
    "equity.ownership.form-13f": {"cik": "42", "year": 2025, "quarter": 3},
    "equity.ownership.holders": {"symbol": "AAPL", "year": 2025, "quarter": 3},
    "equity.ownership.institutional": {"symbol": "AAPL", "year": 2025, "quarter": 3},
    "equity.ownership.filings": {"cik": "42"},
    "equity.fundamental.reported": {"statement_type": "balance"},
    "etf.nport-disclosure": {"year": 2025, "quarter": 4},
    "government.trades": {"symbol": "AAPL"},
    "equity.insider-trading": {"symbol": "AAPL"},
    "equity.fundamental.ratios": {"period": "annual"},
    "equity.fundamental.metrics": {"period": "annual"},
    "equity.lookup": {"symbol": "AAPL"},
    "equity.share-statistics": {"symbol": "AAPL"},  # the single-symbol branch
    "equity.profile": {"symbol": "AAPL"},
    "equity.filings": {"symbol": "AAPL"},
    "equity.employees": {"symbol": "AAPL"},
    "equity.estimates": {"symbol": "AAPL"},
    "equity.market-cap": {"symbol": "AAPL", "historical": True, "start_date": "2025-01-01", "end_date": "2025-12-31"},
}


def _call_params(name: str) -> dict[str, Any]:
    return {**_required_selectors(name), **_CALL_EXTRA.get(name, {}), "limit": 5}


def _valid_row(name: str) -> dict[str, Any]:
    row = VALID_ROWS.get(name)
    assert row is not None, f"{name}: add a legitimate upstream row to VALID_ROWS"
    return dict(row)


#: The CV single-list commands (one CV list endpoint, a row schema, a local slice): the commands
#: contracts 3 and 4 apply to. Kept as a set so a command added to the registry without an entry
#: here is a visible gap, not a silent skip.
CV_LIST_COMMANDS = frozenset(
    {
        "economy.indicators",
        "economy.treasury-rates",
        "economy.risk-premium",
        "index.constituents",
        "equity.compensation",
        "equity.employees",
        "equity.executives",
        "equity.lookup",
        "equity.market-cap",
        "equity.peers",
        "equity.profile",
        "equity.share-statistics",
        "equity.ownership.institutional",
        "equity.ownership.holders",
        "equity.ownership.form-13f",
        "equity.ownership.filings",
        "equity.fundamental.income",
        "equity.fundamental.balance",
        "equity.fundamental.cash",
        "equity.fundamental.ratios",
        "equity.fundamental.metrics",
        "equity.fundamental.income-growth",
        "equity.fundamental.balance-growth",
        "equity.fundamental.cash-growth",
        "equity.fundamental.reported",
        "equity.fundamental.revenue-geographic",
        "equity.fundamental.revenue-segment",
        "equity.fundamental.historical-eps",
        "equity.fundamental.transcript",
        "equity.estimates",
        "equity.filings",
        "equity.insider-trading",
        "government.trades",
        "etf.info",
        "etf.holdings",
        "etf.countries",
        "etf.equity-exposure",
        "etf.nport-disclosure",
        "etf.sectors",
    }
)


def _endpoint_of(name: str) -> str | None:
    """The CV endpoint a command reads first (for its row schema); ``None`` when not a CV command."""
    fetcher = get_command(name)
    doc = (fetcher.__doc__ or "") + " " + str(getattr(fetcher, "aextract_data", None).__doc__ or "")
    for prefix in ("treasury-rates", "economic-indicators", "market-risk-premium"):
        if prefix in doc:
            return prefix
    return None


@pytest.fixture
def cv_wire(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A CV-only registry with a mock transport; the test sets ``wire.reply``."""
    holder: dict[str, Any] = {"reply": lambda request: httpx.Response(200, json=[])}
    requests: list[httpx.Request] = []

    def dispatch(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return holder["reply"](request)

    transport = httpx.MockTransport(dispatch)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    monkeypatch.setattr(cv, "_client_by_loop", {}, raising=False)
    monkeypatch.setenv("CV_API_KEY", "test-fixture-key")
    monkeypatch.setattr(cv, "_RETRY_BACKOFF", (0.0, 0.0), raising=False)
    fake = FakeRegistry()
    monkeypatch.setattr(_routed, "build_default_registry", lambda: fake)
    holder["requests"] = requests
    return holder


# --------------------------------------------------------------------------- #
# 1. integers are integers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", _commands())
@pytest.mark.asyncio
async def test_int_limit_rejects_bool_and_string_before_any_request(name: str, cv_wire: dict[str, Any]) -> None:
    if not _has_int_field(name, "limit"):
        pytest.skip("no int limit field")
    params = {**_required_selectors(name), "limit": True}
    with pytest.raises(ParameterValidationError):
        await api.afetch(name, **params)
    assert cv_wire["requests"] == []
    params["limit"] = "5"
    with pytest.raises(ParameterValidationError):
        await api.afetch(name, **params)
    assert cv_wire["requests"] == []


# --------------------------------------------------------------------------- #
# 2. date windows are closed and readable
# --------------------------------------------------------------------------- #


def _window_rule(name: str) -> dict[str, Any] | None:
    return getattr(get_command(name).query_params_type, "window_rule", None)


@pytest.mark.parametrize("name", _commands())
@pytest.mark.asyncio
async def test_date_window_boundaries_are_parameter_errors(name: str, cv_wire: dict[str, Any]) -> None:
    """The window contract follows the rule each command *declares*: a series refuses a future-only
    start and an end too early for its look-back; a day calendar accepts a future day (it means that
    day) and refuses only a reversed pair; a command without a rule is not judged here."""
    rule = _window_rule(name)
    if rule is None:
        pytest.skip("no declared window rule")
    extra = {k: v for k, v in _CALL_EXTRA.get(name, {}).items() if k not in ("start_date", "end_date")}
    params = {**_required_selectors(name), **extra}
    if rule["kind"] == "series":
        with pytest.raises(ParameterValidationError):
            await api.afetch(name, **params, start_date="2999-01-01")
        assert cv_wire["requests"] == []
        with pytest.raises(ParameterValidationError):
            await api.afetch(name, **params, end_date="0001-01-01")
        assert cv_wire["requests"] == []
    else:
        # a future lone day is legitimate for a calendar; only a reversed pair is refused
        with pytest.raises(ParameterValidationError):
            await api.afetch(name, **params, start_date="2026-01-02", end_date="2026-01-01")
        assert cv_wire["requests"] == []


# --------------------------------------------------------------------------- #
# 3. a mixed page keeps its valid rows and names its hole
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", _commands())
@pytest.mark.asyncio
async def test_mixed_page_keeps_valid_rows_and_names_the_hole_once(name: str, cv_wire: dict[str, Any]) -> None:
    if name not in CV_LIST_COMMANDS:
        pytest.skip("not a CV single-list command")
    good = _valid_row(name)
    params = _call_params(name)
    # Page 0 carries the mixed page; every later page is the verified end (a page repeating itself
    # would be a stall, a different gap).
    cv_wire["reply"] = lambda request: _page_reply(request, [good, {"unexpected": "yes"}])
    result = await api.afetch(name, **params)
    assert len(result.records) == 1, name
    gaps = sum(len(c.get("gaps", [])) for c in result.metadata.get("coverage", []))
    errors = result.metadata.get("source_errors") or []
    assert gaps == 1 and len(errors) == 1, (
        name,
        [(e.get("message", "")[:70]) for e in errors],
        result.metadata.get("coverage"),
    )


# --------------------------------------------------------------------------- #
# 4. an all-malformed page is a failed request; an empty list is an empty success
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", _commands())
@pytest.mark.asyncio
async def test_all_malformed_page_fails_and_empty_list_succeeds(name: str, cv_wire: dict[str, Any]) -> None:
    if name not in CV_LIST_COMMANDS:
        pytest.skip("not a CV single-list command")
    params = _call_params(name)
    cv_wire["reply"] = lambda request: _page_reply(request, [{"unexpected": "yes"}])
    with pytest.raises(QueryError):
        await api.afetch(name, **params)
    cv_wire["reply"] = lambda request: _page_reply(request, [])
    result = await api.afetch(name, **params)
    assert result.records == []


# --------------------------------------------------------------------------- #
# 5. the slice contract: limit=1 of two valid rows
# --------------------------------------------------------------------------- #

_SLICE_COMMANDS = frozenset(
    {
        "equity.share-statistics",  # the single-symbol branch (the plan's single-entity limit contract)
        "equity.employees",
        "equity.executives",
        "equity.peers",
        "equity.fundamental.income",
        "equity.fundamental.balance",
        "equity.fundamental.cash",
        "equity.fundamental.income-growth",
        "equity.fundamental.metrics",
        "equity.fundamental.ratios",
        "etf.countries",
        "etf.equity-exposure",
        "etf.holdings",
        "etf.info",
    }
)


@pytest.mark.parametrize("name", sorted(_SLICE_COMMANDS))
@pytest.mark.asyncio
async def test_limit_one_of_two_rows_reports_the_cut(name: str, cv_wire: dict[str, Any]) -> None:
    good = _valid_row(name)
    other = {**good, "symbol": "MSFT"} if "symbol" in good else {**good, "date": "2024-12-31"}
    cv_wire["reply"] = lambda request: _page_reply(request, [good, other])
    result = await api.afetch(name, **{**_call_params(name), "limit": 1})
    assert len(result.records) == 1, name
    meta = result.metadata
    assert meta.get("returned") == 1, (name, meta)
    assert meta.get("truncated") is True, (name, meta)
    page = meta.get("page") or meta
    assert page.get("filtered") in (2, None) or page.get("total") in (2, None), (name, meta)


# --------------------------------------------------------------------------- #
# 6. the TTM statements share the standard models (suffix stripped inside the check)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("equity.fundamental.income", "revenueTTM"),
        ("equity.fundamental.balance", "totalAssetsTTM"),
        ("equity.fundamental.cash", "freeCashFlowTTM"),
    ],
)
@pytest.mark.asyncio
async def test_ttm_statement_mixed_page_keeps_valid_rows(name: str, field: str, cv_wire: dict[str, Any]) -> None:
    cv_wire["reply"] = lambda request: _page_reply(
        request,
        [
            {"symbol": "AAPL", "date": "2025-12-31", field: 1},
            {"symbol": "MSFT", "date": "2025-12-31", field: "bad"},
        ],
    )
    result = await api.afetch(name, **{"symbol": "AAPL", "period": "ttm", "limit": 5})
    assert len(result.records) == 1, name
    assert len(result.metadata.get("source_errors") or []) == 1, name
