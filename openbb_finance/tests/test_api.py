"""``openbb_finance.api``: discovery, describe, execution, errors, redaction, sync wrapper."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import pathlib
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Literal
from unittest import mock

import aiohttp
import akshare as akshare_pkg
import openbb_finance.models._routed as routed
import pandas as pd
import pytest
import requests
from conftest import (  # noqa: I001 — tests dir is on sys.path via rootdir
    FakeRegistry,
    FakeSource,
    bars,
    json_response,
    stub_requests_send,
)
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_finance.commands import COMMAND_ATTR, command, get_command
from openbb_finance.executor import run_fetcher
from openbb_finance.models.equity_historical import FinanceEquityHistoricalQueryParams
from openbb_finance.redact import redact_text
from openbb_finance.schema import describe_model
from openbb_finance.sources import convexvalue as cv
from openbb_finance.sources.base import SourceError
from pydantic import Field

from openbb_finance import ErrorDetail, ParameterValidationError, QueryError, api

# Untouched originals of the two transport methods the library observes (restored by the F40 test).
_original_requests_request = requests.Session.request
_original_aiohttp_request = aiohttp.ClientSession._request

pytestmark = pytest.mark.anyio


# --------------------------------------------------------------------------- #
# 1. Command discovery
# --------------------------------------------------------------------------- #


def _names() -> set[str]:
    return {c["name"] for c in api.list_commands()}


def test_list_commands_covers_every_decorated_fetcher() -> None:
    import pkgutil

    import openbb_finance.models as models_pkg

    decorated: dict[str, type] = {}
    for info in pkgutil.iter_modules(models_pkg.__path__):
        if info.name.startswith("_"):
            continue
        import importlib

        module = importlib.import_module(f"openbb_finance.models.{info.name}")
        for attr in vars(module).values():
            spec = getattr(attr, COMMAND_ATTR, None) if isinstance(attr, type) else None
            if spec is not None:
                decorated[spec.name] = attr
    assert set(decorated) <= _names()
    assert _names() == set(decorated)  # every registered command is a decorated Fetcher in the models package
    # one command per fetcher
    assert len(decorated) == len({id(cls) for cls in decorated.values()})


def test_expected_commands_present_and_absent() -> None:
    names = _names()
    assert {"derivatives.options.query", "equity.screener.fields", "derivatives.options.chain"} <= names
    assert "derivatives.options.unusual" not in names


def test_command_names_follow_the_openbb_kebab_convention() -> None:
    """OpenBB's command vocabulary is kebab-case (``economy.available-indicators``, ``equity.price.historical``).

    A multi-word command registered with an underscore would be discoverable under a name no
    OpenBB client, doc or ``--help`` example uses, so the convention is enforced for every name.
    """
    names = _names()
    assert names == {n.replace("_", "-") for n in names}  # no underscores anywhere
    assert "economy.available-indicators" in names
    assert "equity.earnings-calendar" in names
    assert "equity.insider-trading" in names
    # The underscore spellings are gone: they would be a second, undocumented name for one Fetcher.
    for underscore in ("economy.available_indicators", "equity.earnings_calendar", "equity.insider_trading"):
        assert underscore not in names


def test_internal_cv_chain_fetcher_is_not_a_command() -> None:
    from openbb_finance.models.equity_options_chain import FinanceOptionsChainFetcher

    assert not hasattr(FinanceOptionsChainFetcher, COMMAND_ATTR)
    # Unknown names are parameter errors (rejected before any request), with no raw KeyError.
    with pytest.raises(ParameterValidationError, match="unknown command"):
        get_command("FinanceOptionsChain")


def test_duplicate_command_name_raises_at_import(monkeypatch: pytest.MonkeyPatch) -> None:
    import openbb_finance.commands as commands

    class Dup(Fetcher[QueryParams, list[Data]]):
        @staticmethod
        def transform_query(params):  # pragma: no cover
            return QueryParams(**params)

        @staticmethod
        async def aextract_data(query, credentials, **kwargs):  # pragma: no cover
            return []

        @staticmethod
        def transform_data(query, data, **kwargs):  # pragma: no cover
            return []

    with pytest.raises(ValueError, match="duplicate command name"):

        @command("equity.search", "dup")
        class DupCommand(Dup):
            pass

    # cleanup: the decorator raised before registering, nothing to undo
    assert "equity.search" in commands.command_names()


# --------------------------------------------------------------------------- #
# 2. describe
# --------------------------------------------------------------------------- #


def test_describe_returns_params_and_fields_for_every_command() -> None:
    for entry in api.list_commands():
        described = api.describe(entry["name"])
        assert described["name"] == entry["name"]
        assert described["summary"]
        assert described["params"] == [] or get_command(entry["name"]).query_params_type.model_fields
        for param in described["params"]:
            assert {"name", "type", "required", "description"} <= set(param)
        if not entry["dynamic_schema"] and entry["name"] != "index.available":
            assert described["fields"], entry["name"]


def test_describe_technical_lists_show_real_defaults() -> None:
    params = {p["name"]: p for p in api.describe("technical.indicators")["params"]}
    assert params["indicators"]["default"] == ["rsi", "macd", "sma", "ema", "bbands", "atr", "stoch", "vwap"]
    assert params["sma_lengths"]["default"] == [20, 50]
    assert params["ema_lengths"]["default"] == [20]
    assert params["indicators"]["type"] == "list['rsi' | 'macd' | 'sma' | 'ema' | 'bbands' | 'atr' | 'stoch' | 'vwap']"


def test_describe_options_query_is_dynamic_and_keeps_empty_strings() -> None:
    described = api.describe("derivatives.options.query")
    assert described["dynamic_schema"] is True
    assert described["keep_empty_strings"] is True


def test_describe_equity_screener_reference_and_defaults() -> None:
    described = api.describe("equity.screener")
    assert described["reference"]["kind"] == "tradingview_stock_fields"
    assert described["reference"]["tvscreener_version"]
    assert described["reference"]["count"] > 3000
    assert {"name", "label"} == set(described["reference"]["fields"][0])
    limit = next(p for p in described["params"] if p["name"] == "limit")
    assert limit["default"] == 150


def test_describe_options_screener_limit_default_50() -> None:
    limit = next(p for p in api.describe("derivatives.options.screener")["params"] if p["name"] == "limit")
    assert limit["default"] == 50


def test_describe_carries_date_requirements_for_option_commands() -> None:
    hist = api.describe("derivatives.options.historical")
    assert any("Required" in p["description"] for p in hist["params"] if p["name"] == "start_date")
    assert any("Required" in p["description"] for p in hist["params"] if p["name"] == "end_date")
    daily = api.describe("derivatives.options.daily")
    assert any("required" in p["description"] for p in daily["params"] if p["name"] == "date")
    assert "conditional_requirements" in daily


# --------------------------------------------------------------------------- #
# 3. Auto-registration: a new Fetcher appears everywhere without CLI/generator changes
# --------------------------------------------------------------------------- #

#: A complete new model file, written into a *copy* of the package so the real
#: ``pkgutil`` scan under ``openbb_finance.models`` picks it up in a child process.
_EXAMPLE_MODEL_SOURCE = """
from typing import Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

from openbb_finance.commands import command


class AutoExampleQuery(QueryParams):
    symbol: str = Field(description="Symbol.")
    n: int = Field(default=2, ge=1, description="Rows.")
    factor: float = Field(default=1.0, description="Multiplier.")
    mode: Literal[1, 2] = Field(default=1, description="Int literal (1 = as-is, 2 = double n).")


class AutoExampleData(Data):
    symbol: str = Field(description="Symbol.")
    value: float = Field(description="Example value.")


@command("auto.example", "示例命令：自动接入 list_commands/CLI/文档")
class AutoExampleFetcher(Fetcher[AutoExampleQuery, list[AutoExampleData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict) -> AutoExampleQuery:
        return AutoExampleQuery(**params)

    @staticmethod
    async def aextract_data(query: AutoExampleQuery, credentials, **kwargs):
        rows = query.n * (2 if query.mode == 2 else 1)
        return [{"symbol": query.symbol, "value": float(i) * query.factor} for i in range(rows)]

    @staticmethod
    def transform_data(query, data, **kwargs):
        return AnnotatedResult(result=[AutoExampleData.model_validate(row) for row in data], metadata={"example": True})
"""


def _make_example_site(tmp_path: pathlib.Path) -> pathlib.Path:
    """Copy the library package into a temp site dir and drop in the new model file."""
    import shutil

    site = tmp_path / "site"
    src = pathlib.Path(__file__).resolve().parents[1] / "src" / "openbb_finance"
    shutil.copytree(src, site / "openbb_finance", ignore=shutil.ignore_patterns("__pycache__"))
    (site / "openbb_finance" / "models" / "zz_auto_example.py").write_text(_EXAMPLE_MODEL_SOURCE, encoding="utf-8")
    return site


def _run_child(site: pathlib.Path, script: str) -> dict[str, Any]:
    """Run *script* in a fresh interpreter with the temp site + CLI sources on PYTHONPATH; return its last JSON line."""
    import subprocess

    cli_src = pathlib.Path(__file__).resolve().parents[2] / "openbb-agent-cli" / "src"
    env = {**os.environ, "PYTHONPATH": f"{site}{os.pathsep}{cli_src}", "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_new_model_file_is_picked_up_by_package_scan(tmp_path) -> None:
    """AC3: a new file under ``openbb_finance.models`` is registered by the import-time scan."""
    site = _make_example_site(tmp_path)
    out = _run_child(
        site,
        """
import json
from openbb_finance import api
from openbb_finance.commands import get_command, spec_of
from openbb_finance.models.zz_auto_example import AutoExampleFetcher
assert get_command("auto.example") is AutoExampleFetcher
r = api.fetch("auto.example", symbol="X", n=3, factor=2)
d = api.describe("auto.example")
n_default = next(p for p in d["params"] if p["name"] == "n")["default"]
print(json.dumps({"records": r.to_dicts(), "meta": r.metadata, "summary": d["summary"],
                  "field0": d["fields"][0]["name"], "n_default": n_default, "spec": spec_of(AutoExampleFetcher).name}))
""",
    )
    assert out == {
        "records": [{"symbol": "X", "value": 0.0}, {"symbol": "X", "value": 2.0}, {"symbol": "X", "value": 4.0}],
        "meta": {"example": True},
        "summary": "示例命令：自动接入 list_commands/CLI/文档",
        "field0": "symbol",
        "n_default": 2,
        "spec": "auto.example",
    }


def test_new_model_file_is_a_real_cli_command_and_in_docs(tmp_path) -> None:
    """AC3: without touching CLI or generator code the new Fetcher has a CLI command, --help and README rows."""
    site = _make_example_site(tmp_path)
    out = _run_child(
        site,
        """
import contextlib, io, json
from openbb_agent_cli.cli import app, main
from openbb_finance import docs

assert "auto.example" in set(app._commands), sorted(app._commands)

def run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            main(argv)
        except SystemExit as e:
            code = e.code
    return code, buf.getvalue()

code, out = run(["auto.example", "--help"])
assert code == 0 and "--symbol" in out and "--factor" in out and "[default: 2]" in out, out
code, out = run(["auto.example", "X", "--n", "3", "--factor", "2"])
payload = json.loads(out)
code2, out2 = run(["auto.example", "X", "--mode", "2"])     # int Literal -> 4 rows, factor default 1
payload2 = json.loads(out2)
code3, out3 = run(["auto.example", "X", "--mode", "3"])     # invalid Literal -> CLI_ERROR
table = docs.render_command_table(); details = docs.render_command_details()
print(json.dumps({"code": code, "payload": payload, "code2": code2, "rows2": [r["value"] for r in payload2["results"]],
                  "code3": code3, "code3_payload": json.loads(out3), "table": "`auto.example`" in table,
                  "details": "### `auto.example`" in details and "--n" in details}))
""",
    )
    assert out["code"] == 0 and out["payload"] == {
        "results": [{"symbol": "X", "value": 0.0}, {"symbol": "X", "value": 2.0}, {"symbol": "X", "value": 4.0}],
        "_schema": {"symbol": "Symbol.", "value": "Example value."},
        "_meta": {"example": True},
    }
    assert out["code2"] == 0 and out["rows2"] == [0.0, 1.0, 2.0, 3.0]  # mode arrived as int 2
    assert out["code3"] == 2 and out["code3_payload"]["code"] == "CLI_ERROR"
    assert out["table"] is True and out["details"] is True


def test_signature_generation_handles_default_before_required_and_int_literals() -> None:
    """F7: pydantic models may declare defaulted fields before required ones; int Literals keep their type."""
    pytest.importorskip("cyclopts")
    from cyclopts import App
    from openbb_agent_cli.signature import build_function

    class _OddQuery(QueryParams):
        mode: Literal[1, 2] = Field(default=1, description="Int literal.")
        first: int = Field(default=5, description="Defaulted before a required field.")
        symbol: str = Field(description="Required.")

    described = {
        "name": "odd",
        "summary": "odd",
        "dynamic_schema": False,
        "keep_empty_strings": False,
        "notes": [],
        "conditional_requirements": [],
        "fields": [],
        "params": describe_model(_OddQuery),
    }
    captured: dict[str, Any] = {}
    function, _ = build_function("odd", described, _OddQuery, run=lambda p: captured.update(p) or p)
    app = App()
    app.command(function, name="odd")
    params = list(inspect.signature(function).parameters)
    # Required parameters come first; optional ones keep declaration order after them (mode, then first).
    assert params == ["symbol", "mode", "first"]
    with pytest.raises(SystemExit) as run:
        app(["odd", "A", "--mode", "2"])
    assert run.value.code == 0
    assert captured == {"symbol": "A", "mode": 2, "first": 5}
    assert type(captured["mode"]) is int


# --------------------------------------------------------------------------- #
# 4. Defaults and limit
# --------------------------------------------------------------------------- #


async def test_index_snapshots_defaults_to_us(registry: FakeRegistry) -> None:
    source = FakeSource("tickflow", methods=("fetch_index_snapshots",), data=[{"symbol": "SPX"}])
    registry.sources["tickflow"] = source
    api.fetch("index.snapshots")
    assert source.calls[0][2] == {"symbols": None, "region": "us", "collector": source.calls[0][2]["collector"]}


async def test_index_snapshots_falls_back_to_eastmoney_and_reports_tickflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """index.snapshots is a multi-source fallback (tickflow -> eastmoney).

    Partial failure returns data plus source_errors; total failure is an empty success.
    """
    import httpx
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.eastmoney import EastmoneySource
    from openbb_finance.sources.tickflow import TickflowSource

    def fake_handler(request: httpx.Request) -> httpx.Response:
        if "tickflow" in str(request.url.host):
            return httpx.Response(503, text="tickflow down")
        # Eastmoney ulist.np/get shape
        return httpx.Response(
            200,
            json={"data": {"diff": [{"f12": "000001", "f14": "上证指数", "f2": 3000.5, "f3": 0.1}]}},
        )

    transport = httpx.MockTransport(fake_handler)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    registry = FakeRegistry(
        {
            "tickflow": TickflowSource(
                SourceConfig(name="tickflow", enabled=True, api_key="k", base_url="https://tickflow.test")
            ),
            "eastmoney": EastmoneySource(SourceConfig(name="eastmoney", enabled=True)),
        }
    )
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("index.snapshots", region="cn")
    assert [r.symbol for r in result.records] == ["000001"]
    assert [e["source"] for e in result.metadata["source_errors"]] == ["tickflow"]

    # Every capable source failing -> empty success listing each attempted source.
    state = {"all_down": True}

    def fake_handler2(request: httpx.Request) -> httpx.Response:
        if state["all_down"]:
            return httpx.Response(503, text="down")
        return fake_handler(request)

    def patched_init2(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake_handler2)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init2)
    result = api.fetch("index.snapshots", region="cn")
    assert result.records == []
    assert [e["source"] for e in result.metadata["source_errors"]] == ["tickflow", "eastmoney"]


async def test_list_commands_return_everything_without_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """No implicit upstream limit and no local truncation: fixtures exceed the old caps."""
    many_news = [
        {
            "date": datetime(2026, 1, (i % 28) + 1, 12, 0, tzinfo=timezone.utc),
            "title": f"n{i}",
            "url": f"https://n/{i}",
            "source": "futunn",
        }
        for i in range(80)
    ]
    seen: dict[str, Any] = {}

    async def fake_fetch_news(query, limit=None, **kwargs):
        seen["news_limit"] = limit
        return many_news

    async def fake_fetch_fmp(endpoint, **params):
        seen[f"fmp_{endpoint}"] = params
        if params.get("page"):  # every paged endpoint ends after one page
            return []
        if endpoint == "sec-filings-search/symbol":
            return [
                {
                    "acceptedDate": f"2025-01-{i + 1:02d} 10:00:00",
                    "filingDate": "2025-01-01 00:00:00",
                    "link": f"https://sec/{i}",
                    "finalLink": f"https://sec/{i}/doc.htm",
                    "formType": "8-K",
                }
                for i in range(12)
            ]
        if endpoint == "senate-trades":
            return [
                {
                    "symbol": "AAPL",
                    "transactionDate": f"2025-01-{i + 1:02d}",
                    "lastName": "Doe",
                    "office": "Doe",
                    "type": "buy",
                    "amount": "\$1,001-$15,000",
                    "link": f"https://s/{i}",
                }
                for i in range(12)
            ]
        if endpoint == "insider-trading/search":
            # A trade row carries its filing date and link (the identifying fields the shape check
            # requires); the generic rows below name no insider record.
            return [{"symbol": "AAPL", "filingDate": "2025-01-01", "link": f"https://sec/{i}"} for i in range(12)]
        return [{"date": "2025-01-01", "symbol": "AAPL", "revenue": i} for i in range(12)]

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    futunn = FakeSource("futunn", methods=("fetch_news",))
    futunn.fetch_news = fake_fetch_news
    registry = FakeRegistry({"futunn": futunn})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)

    # The news commands are paged by contract (limit defaults to 100, capped at 500): the snapshot
    # source is asked for offset + limit rows, and the page is cut after the merge.
    # The snapshot source is asked for its whole (bounded) page: the library filters, sorts and cuts.
    news = api.fetch("news.company", symbol="00700.HK", start_date="2026-01-01", end_date="2026-01-31")
    assert len(news.records) == 80 and seen["news_limit"] is None and news.metadata["page"]["has_more"] is False
    news = api.fetch("news.company", symbol="00700.HK", start_date="2026-01-01", end_date="2026-01-31", limit=50)
    assert len(news.records) == 50 and seen["news_limit"] is None and news.metadata["page"]["has_more"] is True

    list_kwargs = {"equity.filings": {"from_date": "2024-01-01", "to_date": "2025-12-31"}}
    for name in (
        "equity.fundamental.income",
        "equity.fundamental.balance",
        "equity.fundamental.cash",
        "equity.fundamental.ratios",
        "equity.estimates",
        "equity.insider-trading",
        "equity.filings",
        "government.trades",
    ):
        seen.clear()
        result = api.fetch(name, symbol="AAPL", **list_kwargs.get(name, {}))
        assert len(result.records) == 12, name  # > old 5/10/50/100 caps
        endpoint = next(k for k in seen if k.startswith("fmp_"))
        # Server-paginated endpoints send their fixed request size; the rest send no limit at all.
        paged = endpoint in {"fmp_sec-filings-search/symbol", "fmp_senate-trades", "fmp_insider-trading/search"}
        assert (seen[endpoint]["limit"] == 100) if paged else (seen[endpoint]["limit"] is None), name


async def test_news_limit_is_a_total_across_merged_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """``limit`` applies once to the merged list. Each source is asked for ``offset + limit`` rows (a
    source never needs more than the caller's page can reach), and the page is cut after the merge."""
    calls: dict[str, Any] = {}

    async def finnhub_news(query, limit=None, *, start_date=None, end_date=None):
        calls["finnhub"] = limit
        return [
            {"date": "2026-01-02", "title": "f1", "url": "https://f/1", "source": "finnhub"},
            {"date": "2026-01-01", "title": "f0", "url": "https://f/0", "source": "finnhub"},
        ]

    async def futunn_news(query, limit=None, *, start_date=None, end_date=None, keyword=None):
        calls["futunn"] = limit
        return [{"date": "2026-01-03", "title": "u2", "url": "https://u/2", "source": "futunn"}]

    registry = FakeRegistry(
        {
            "finnhub": FakeSource("finnhub", methods=("fetch_news",)),
            "futunn": FakeSource("futunn", methods=("fetch_news",)),
        }
    )
    registry.sources["finnhub"].fetch_news = finnhub_news
    registry.sources["futunn"].fetch_news = futunn_news
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)

    # finnhub is a US source, futunn serves HK/CN: route each through its own market.
    # The snapshot sources are taken whole (their own page cap bounds them) and the page is cut after
    # the merge: the union's newest row is page 0 whatever the sources' own order.
    result = api.fetch("news.company", symbol="AAPL", start_date="2026-01-01", end_date="2026-01-03", limit=1)
    assert calls["finnhub"] is None and [r.title for r in result.records] == ["f1"]  # newest of the union
    result = api.fetch("news.company", symbol="AAPL", start_date="2026-01-01", end_date="2026-01-03")
    assert len(result.records) == 2 and result.metadata["page"]["total"] == 2
    result = api.fetch("news.company", symbol="AAPL", start_date="2026-01-01", end_date="2026-01-03", limit=1, offset=1)
    assert [r.title for r in result.records] == ["f0"]
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-01-01", end_date="2026-01-03", limit=1)
    assert calls["futunn"] is None and [r.title for r in result.records] == ["u2"]


async def test_equity_historical_limit_returns_newest_n(registry: FakeRegistry) -> None:
    registry.sources["tdx"] = FakeSource("tdx", data=bars("600519.XSHG", 30))
    result = api.fetch("equity.price.historical", symbol="600519.XSHG", limit=5)
    assert [r.date for r in result.records] == [
        date(2026, 1, 1) + __import__("datetime").timedelta(days=i) for i in range(25, 30)
    ]
    assert result.metadata == {"returned": 5, "filtered": 30, "truncated": True}


async def test_fmp_lists_sort_on_resolved_aliases_before_truncating(monkeypatch: pytest.MonkeyPatch) -> None:
    """F15: HTTP rows carry aliases (``date`` -> period_ending, ``filingDate`` -> filing_date); sorting must
    see the resolved field so ``limit=1, desc`` returns the newest row, with metadata naming the sort."""
    rows_old_to_new = [
        {"date": "2024-01-31", "fiscalYear": 2024, "symbol": "AAPL", "revenue": 1},
        {"date": "2025-01-31", "fiscalYear": 2025, "symbol": "AAPL", "revenue": 2},
    ]

    async def fake_fetch_fmp(endpoint, **params):
        if endpoint == "income-statement":
            return rows_old_to_new
        if endpoint == "sec-filings-search/symbol":
            return [
                {
                    "acceptedDate": "2024-01-01 10:00:00",
                    "filingDate": "2024-01-01 00:00:00",
                    "link": "https://sec/x",
                    "finalLink": "https://sec/x/doc.htm",
                    "formType": "8-K",
                },
                {
                    "acceptedDate": "2025-01-01 10:00:00",
                    "filingDate": "2025-01-01 00:00:00",
                    "link": "https://sec/y",
                    "finalLink": "https://sec/y/doc.htm",
                    "formType": "8-K",
                },
            ]
        return []

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    result = api.fetch("equity.fundamental.income", symbol="AAPL", limit=1, sort_by="period_ending", sort_dir="desc")
    assert [r.period_ending.isoformat() for r in result.records] == ["2025-01-31"]
    assert result.metadata["sort_by"] == "period_ending" and result.metadata["filtered"] == 2
    result = api.fetch("equity.fundamental.income", symbol="AAPL", limit=1, sort_dir="asc")
    assert [r.period_ending.isoformat() for r in result.records] == ["2024-01-31"]
    result = api.fetch(
        "equity.filings",
        symbol="AAPL",
        limit=1,
        sort_by="filing_date",
        sort_dir="desc",
        from_date="2024-01-01",
        to_date="2025-12-31",
    )
    assert [r.filing_date.isoformat() for r in result.records] == ["2025-01-01"]


async def test_options_screener_malformed_rows_are_query_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """F16: a bare string row (would be zipped per character) or a length mismatch is a QueryError, not a record."""

    async def fake_fetch_screen(columns, filters, sort, limit):
        return {"columns": ["ticker"], "rows": ["ABCDE"], "row_count": 1, "truncated": False}

    monkeypatch.setattr(cv, "fetch_screen", fake_fetch_screen)
    with pytest.raises(QueryError, match="malformed row"):
        api.fetch("derivatives.options.screener", delta_min=0, limit=5)

    async def mismatch(columns, filters, sort, limit):
        return {"columns": ["ticker", "strike"], "rows": [["SPY"]], "row_count": 1, "truncated": False}

    monkeypatch.setattr(cv, "fetch_screen", mismatch)
    with pytest.raises(QueryError, match="malformed row"):
        api.fetch("derivatives.options.screener", delta_min=0, limit=5)


async def test_etf_holdings_limit_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    # Upstream order: the *lowest* weights come first (H0..H4), the highest weight (H9) is last.
    # HTTP rows use FMP's camelCase alias for the weight column.
    rows = [{"symbol": f"H{i}", "weightPercentage": float(i), "shares_number": float(10 - i)} for i in range(10)]

    async def fake_fetch_fmp(endpoint, **params):
        seen.update(params)
        return rows

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    # The request carries no limit; nothing is truncated.
    result = api.fetch("etf.holdings", symbol="SPY")
    assert "limit" not in seen
    assert len(result.records) == 10
    # limit only (sort_by defaults to None) -> the first N rows in *upstream* order.
    result = api.fetch("etf.holdings", symbol="SPY", limit=3)
    assert [r.symbol for r in result.records] == ["H0", "H1", "H2"]
    assert "sort_by" not in result.metadata
    # sort_by weight desc -> full-list sort, then truncate: the highest weight (H9, upstream index 9) is now first.
    result = api.fetch("etf.holdings", symbol="SPY", sort_by="weight_percentage", sort_dir="desc", limit=3)
    assert [r.symbol for r in result.records] == ["H9", "H8", "H7"]
    assert result.metadata == {
        "returned": 3,
        "filtered": 10,
        "truncated": True,
        "sort_by": "weight_percentage",
        "sort_dir": "desc",
    }
    # sort_by shares_number asc -> the highest-weight row (H9, 1 share) is inside the first 3.
    result = api.fetch("etf.holdings", symbol="SPY", sort_by="shares_number", sort_dir="asc", limit=3)
    assert [r.symbol for r in result.records] == ["H9", "H8", "H7"]
    assert result.metadata["sort_by"] == "shares_number"


async def test_api_fetch_and_cli_return_identical_records(registry: FakeRegistry, capsys) -> None:
    pytest.importorskip("openbb_agent_cli")
    from openbb_agent_cli.cli import main

    registry.sources["tdx"] = FakeSource("tdx", data=bars("600519.XSHG", 7))
    lib = api.fetch("equity.price.historical", symbol="600519.XSHG", limit=3)
    with pytest.raises(SystemExit) as exc:
        main(["equity.price.historical", "600519.XSHG", "--limit", "3"])
    assert exc.value.code == 0
    import json

    payload = json.loads(capsys.readouterr().out)
    # The envelope strips null fields (vwap=None) from the same records the library returned.
    # AC4: identical records, no post-filtering on either side.
    assert payload["results"] == lib.to_dicts()
    assert any(row.get("vwap") is None for row in lib.to_dicts())  # the fixture has nulls, and they survive


# --------------------------------------------------------------------------- #
# 5. metadata
# --------------------------------------------------------------------------- #


async def test_intraday_partial_bar_marker_in_metadata(monkeypatch: pytest.MonkeyPatch) -> None:

    import openbb_finance.intraday as intraday

    today = datetime(2026, 1, 9, 10, 0)  # Friday, CN session open
    registry = FakeRegistry(
        {"tdx": FakeSource("tdx", data=bars("600519.XSHG", 3, start=today.date() - timedelta(days=2)))}
    )
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    monkeypatch.setattr(intraday, "now_utc", lambda: datetime(2026, 1, 9, 2, 0, tzinfo=timezone.utc))  # 10:00 Shanghai
    # Friday 10:00 Shanghai is inside the CN session; no patch of is_market_open needed.
    assert intraday.is_market_open("cn", now=intraday.now_utc())
    result = api.fetch("equity.price.historical", symbol="600519.XSHG")
    assert result.metadata["last_bar_partial"] is True
    assert result.metadata["last_bar_market"] == "cn"
    assert "partial-session" in result.metadata["last_bar_warning"]


async def test_options_screener_metadata_row_count_and_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_screen(**kwargs):
        return {
            "columns": ["ticker", "open_interest"],
            "rows": [["SPY", 1], ["QQQ", None]],
            "row_count": 57,
            "truncated": True,
        }

    monkeypatch.setattr(cv, "fetch_screen", fake_fetch_screen)
    result = api.fetch("derivatives.options.screener")
    assert result.metadata["row_count"] == 57
    assert result.metadata["truncated"] is True
    assert result.metadata["returned"] == 2


async def test_chain_window_and_atm_in_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    import openbb_finance.models.derivatives_options_chain as chain_mod

    exp = date.today() + __import__("datetime").timedelta(days=3)

    class Reg:
        def get(self, name):
            return SimpleNamespace(
                name="schwab",
                enabled=True,
                fetch_options_chain=self._fetch,
            )

        @staticmethod
        async def _fetch(symbol, **kwargs):
            return {
                "records": [
                    {
                        "symbol": "SPY",
                        "expiration": exp,
                        "strike": 500.0,
                        "option_type": "call",
                        "underlying_price": 501.0,
                        "contract_symbol": "SPY1",
                    },
                    {
                        "symbol": "SPY",
                        "expiration": exp,
                        "strike": 505.0,
                        "option_type": "call",
                        "underlying_price": 501.0,
                        "contract_symbol": "SPY2",
                    },
                ],
                "contract_count": 2,
            }

    monkeypatch.setattr(chain_mod, "build_default_registry", lambda: Reg())
    monkeypatch.setattr(chain_mod, "_cv_api_key", lambda: "")
    result = api.fetch("derivatives.options.chain", symbol="SPY", dte_min=0, dte_max=10, atm=5)
    assert result.metadata["window"]["mode"] == "dte" and result.metadata["window"]["span"] == 10
    assert result.metadata["atm"] == 5
    assert result.metadata["atm_reference_price"] == 501.0
    assert result.metadata["cv_enrichment"] == "disabled"


# --------------------------------------------------------------------------- #
# 6. options.query
# --------------------------------------------------------------------------- #


async def test_options_query_one_record_per_row_with_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_query(sql, max_rows=None):
        return {
            "rows": [{"t": "SPY", "oi": 1}, {"t": "QQQ", "oi": 2}],
            "row_count": 2,
            "truncated": False,
            "elapsed_ms": 3,
        }

    monkeypatch.setattr(cv, "fetch_query", fake_fetch_query)
    result = api.fetch("derivatives.options.query", sql="SELECT 1")
    assert len(result.records) == 2
    assert result.metadata["row_count"] == 2 and result.metadata["elapsed_ms"] == 3

    async def malformed_rows(sql, max_rows=None):
        return {"rows": [{"t": "SPY"}, "not-a-dict"], "row_count": 2}

    monkeypatch.setattr(cv, "fetch_query", malformed_rows)
    # A malformed row is a query failure, never a silently dropped record.
    with pytest.raises(QueryError, match="malformed"):
        api.fetch("derivatives.options.query", sql="SELECT 1")


async def test_options_query_empty_is_success_and_keeps_empty_strings(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_query(sql, max_rows=None):
        return {"rows": [], "row_count": 0, "truncated": False}

    monkeypatch.setattr(cv, "fetch_query", fake_fetch_query)
    assert api.fetch("derivatives.options.query", sql="SELECT 1").records == []

    async def fake_fetch_query2(sql, max_rows=None):
        return {"rows": [{"col": "", "n": None, "z": 0}]}

    monkeypatch.setattr(cv, "fetch_query", fake_fetch_query2)
    result = api.fetch("derivatives.options.query", sql="SELECT 1")
    assert result.to_dicts() == [{"col": "", "n": None, "z": 0}]


# --------------------------------------------------------------------------- #
# 7. Chain two paths (library vs dashboard)
# --------------------------------------------------------------------------- #


async def test_dashboard_chain_fetcher_direct_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb_finance.models.equity_options_chain import FinanceOptionsChainFetcher

    async def fake_fetch_chains(symbol):
        return {"chain": [{"expiration": "2030-01-18", "strikes": [[500.0, [None] * 32, [None] * 32]]}]}

    monkeypatch.setattr(cv, "fetch_chains", fake_fetch_chains)
    q = FinanceOptionsChainFetcher.transform_query({"symbol": "spy"})
    data = await FinanceOptionsChainFetcher.aextract_data(q, None)
    assert data["records"] == [] and isinstance(data, dict)
    # transform_query + aextract_data without collector keep the plain return convention


async def test_dashboard_daily_fetcher_symbol_date_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb_finance.models.equity_options_daily import FinanceOptionDailyFetcher

    async def fake_open_close(ticker, date):
        return {"symbol": ticker, "from": date, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}

    monkeypatch.setattr(cv, "fetch_option_open_close", fake_open_close)
    q = FinanceOptionDailyFetcher.transform_query({"symbol": "O:SPY", "date": "2026-06-30"})
    assert q.date == "2026-06-30"
    rows = await FinanceOptionDailyFetcher.aextract_data(q, None)
    assert rows["from"] == "2026-06-30"


# --------------------------------------------------------------------------- #
# 8. Error model
# --------------------------------------------------------------------------- #


def test_parameter_errors_before_any_upstream(registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    called = []

    async def boom(**kwargs):
        called.append(1)
        return []

    monkeypatch.setattr("openbb_finance.sources.tradingview.fetch_equity_screener", boom)
    schwab_calls: list = []

    class Reg:
        def get(self, name):
            return SimpleNamespace(name="schwab", enabled=True, fetch_options_chain=schwab_calls.append)

    import openbb_finance.models.derivatives_options_chain as chain_mod

    monkeypatch.setattr(chain_mod, "build_default_registry", lambda: Reg())
    cases = [
        ("economy.indicators", {"symbol": "main", "country": "US,DE"}, "multiple countries"),
        ("equity.screener", {"filters": "{bad"}, "Invalid filters JSON"),
        ("equity.screener", {"market": "china"}, "equity.screener.fields"),
        # Parsed-but-empty filters add no predicate: still rejected before TradingView is contacted.
        ("equity.screener", {"market": "china", "filters": "{}"}, "equity.screener.fields"),
        ("equity.screener", {"market": "china", "filters": '{"PRICE": {}}'}, "equity.screener.fields"),
        ("equity.screener", {"market": "china", "filters": '{"PRICE": {"min": null}}'}, "equity.screener.fields"),
        ("equity.screener", {"market": "china", "filters": '{"PRICE": 5}'}, "must be an object"),
        # A simple predicate does not bypass advanced-filter structure validation.
        ("equity.screener", {"market": "china", "price_min": 10, "filters": '{"PRICE": null}'}, "must be an object"),
        ("equity.screener", {"market": "china", "price_min": 10, "filters": "{bad"}, "Invalid filters JSON"),
        ("derivatives.options.historical", {"symbol": "O:SPY"}, "start_date and end_date"),
        ("derivatives.options.daily", {"symbol": "O:SPY"}, "one of date, start_date, or end_date"),
        ("derivatives.options.chain", {"symbol": "SPY", "expiration": "2020-01-17"}, "today or later"),
    ]
    for name, params, match in cases:
        with pytest.raises(ParameterValidationError, match=match):
            api.fetch(name, **params)
    assert called == [] and schwab_calls == []


async def test_single_source_route_raises_query_error_on_request_failure(registry: FakeRegistry) -> None:
    registry.sources["eastmoney"] = FakeSource(
        "eastmoney", methods=("fetch_etf_search",), error=RuntimeError("eastmoney 500")
    )
    with pytest.raises(QueryError) as excinfo:
        api.fetch("etf.search", query="x")
    # Single-source route: the failed request is attributed to the source.
    assert excinfo.value.detail.source == "eastmoney"
    assert excinfo.value.detail.message == "eastmoney 500"
    # skipped before request (source missing): no error, empty success
    del registry.sources["eastmoney"]
    result = api.fetch("etf.search", query="x")
    assert result.records == [] and "source_errors" not in result.metadata


async def test_multi_source_fallback_reports_failed_sources(registry: FakeRegistry) -> None:
    registry.sources["tdx"] = FakeSource("tdx", error=RuntimeError("tdx down"))
    registry.sources["tickflow"] = FakeSource("tickflow", data=bars("AAPL", 3, source="tickflow"))
    result = api.fetch("equity.price.historical", symbol="AAPL")
    assert result.records[0].source == "tickflow"
    assert result.metadata["source_errors"] == [{"source": "tdx", "category": "error", "message": "tdx down"}]

    registry.sources["tickflow"].error = RuntimeError("tickflow down")
    registry.sources["tickflow"].data = None
    result = api.fetch("equity.price.historical", symbol="AAPL")
    assert result.records == []
    assert [e["source"] for e in result.metadata["source_errors"]] == ["tdx", "tickflow"]


async def test_placeholder_sources_never_appear_in_source_errors(registry: FakeRegistry) -> None:
    # Sources without the capability are skipped before any request (never in source_errors).
    futunn = FakeSource("futunn", methods=("fetch_news",), error=RuntimeError("futunn down"))
    registry.sources["futunn"] = futunn
    registry.sources["openbb"] = FakeSource("openbb", methods=())
    result = api.fetch("news.company", symbol="00700.HK")
    assert result.records == []
    assert [e["source"] for e in result.metadata["source_errors"]] == ["futunn"]


async def test_news_defaults_resolve_on_utc_days_and_reversed_window_is_a_parameter_error() -> None:
    """Omitted / None dates share one library default; a reversed window fails before any request."""
    fetcher = get_command("news.world")
    assert fetcher.transform_query({}).start_date is None
    assert fetcher.transform_query({"start_date": None, "end_date": None}).end_date is None
    from openbb_finance.models._windows import resolve_news_window

    today = date(2026, 6, 30)
    assert resolve_news_window(None, None, today=today) == (date(2026, 6, 24), today)
    assert resolve_news_window(None, date(2026, 6, 10), today=today) == (date(2026, 6, 4), date(2026, 6, 10))
    assert resolve_news_window(date(2026, 6, 10), None, today=today) == (date(2026, 6, 10), today)
    with pytest.raises(ParameterValidationError):
        api.fetch("news.world", start_date="2026-06-10", end_date="2026-06-01")


async def test_index_available_falls_back_to_static_catalogue(registry: FakeRegistry) -> None:
    registry.sources["tickflow"] = FakeSource(
        "tickflow", methods=("fetch_available_indices",), error=SourceError("tickflow down")
    )
    result = api.fetch("index.available")
    assert result.records and all(r.symbol for r in result.records)
    assert result.metadata["source_errors"][0]["source"] == "tickflow"


async def test_quote_dashboard_contract_unchanged() -> None:
    """Dashboard calls aextract_data without a collector: a failed quote still returns []."""
    from openbb_finance.models.equity_quote import FinanceEquityQuoteFetcher

    class Reg:
        def ordered_by_names(self, names):
            return [FakeSource("tdx", methods=("fetch_quote",), error=RuntimeError("x"))]

    q = FinanceEquityQuoteFetcher.transform_query({"symbol": "ON"})
    assert await FinanceEquityQuoteFetcher.aextract_data(q, None, registry=Reg()) == []


async def test_quote_via_api_all_sources_failed_lists_each(registry: FakeRegistry) -> None:
    registry.sources["tdx"] = FakeSource("tdx", methods=("fetch_quote",), error=RuntimeError("tdx down"))
    registry.sources["tickflow"] = FakeSource(
        "tickflow", methods=("fetch_quote",), data={"symbol": "ON", "source": "tickflow"}
    )  # empty snapshot
    registry.sources["akshare"] = FakeSource("akshare", methods=("fetch_quote",), error=RuntimeError("akshare down"))
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert result.records == []
    sources = sorted(e["source"] for e in result.metadata["source_errors"])
    assert sources == ["akshare", "tdx"]
    # tickflow answered with a valid empty snapshot: no error entry
    assert "tickflow" not in sources


async def test_tickflow_empty_quote_is_not_a_source_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real TickflowSource with an HTTP stub: valid empty quote response -> no source_errors entry."""
    import httpx
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.tickflow import TickflowSource

    captured: list[Any] = []

    def fake_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.params)
        return httpx.Response(200, json={"data": []})

    transport = httpx.MockTransport(fake_handler)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    source = TickflowSource(SourceConfig(name="tickflow", enabled=True, api_key="k"))
    registry = FakeRegistry({"tickflow": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("equity.price.quote", symbol="AAPL")
    assert result.records == []
    assert "source_errors" not in result.metadata
    assert captured and captured[0]["symbols"] == "AAPL.US"


async def test_akshare_futures_failure_is_a_source_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real AkshareSource.fetch_futures_search + real akshare SDK over a stubbed transport: a failing
    contract request -> recorded as a failed request with the SDK's error message."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["螺纹钢", "RB_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    mark_body = "var x = " + json.dumps(mark_table) + ";"

    def answer(url: str, params):
        if "qihuohangqing" in url:
            return json_response(200, mark_body, text=mark_body)
        if "getHQFuturesData" in url:
            raise requests.ConnectionError("sina timeout")
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.search", query="螺纹钢")
    assert result.records == []
    assert result.metadata["source_errors"][0]["source"] == "akshare"
    assert "sina timeout" in result.metadata["source_errors"][0]["message"]
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_tickflow_without_key_is_skipped_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pre-request short-circuit (no API key) leaves no source_errors entry."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.tickflow import TickflowSource

    tickflow = TickflowSource(SourceConfig(name="tickflow", enabled=True))  # no key
    eastmoney = FakeSource("eastmoney", methods=("fetch_etf_search",), data=[{"symbol": "X"}])
    registry = FakeRegistry({"tickflow": tickflow, "eastmoney": eastmoney})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("etf.search", query="x")
    assert "source_errors" not in result.metadata


async def test_stage1_failures_are_parameter_errors_except_nested_parameter_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F19: any exception raised by ``transform_query`` is a parameter error; only an already-classified
    nested ``ParameterValidationError`` propagates unchanged."""
    from openbb_finance.commands import get_command
    from openbb_finance.executor import run_fetcher

    F = get_command("equity.price.historical")

    async def run_with(side_effect):
        with mock.patch.object(F, "transform_query", staticmethod(lambda **kwargs: (_ for _ in ()).throw(side_effect))):
            return await run_fetcher(F, {"symbol": "X"}, source="equity.price.historical")

    with pytest.raises(ParameterValidationError):
        await run_with(QueryError.from_source("nested", "transform exploded"))
    nested = ParameterValidationError.from_source("provider", "bad param")
    with pytest.raises(ParameterValidationError) as excinfo:
        await run_with(nested)
    assert excinfo.value is nested  # nested parameter errors are never re-classified
    with pytest.raises(ParameterValidationError):
        await run_with(RuntimeError("pydantic blew up"))


async def test_akshare_quote_records_failed_market_request_before_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: the market-wide spot request failing is recorded at the catch point even when the per-symbol
    fallback succeeds; without a collector the legacy contract is unchanged."""
    import sys

    from openbb_finance.collector import SourceCollector
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    def spot():
        raise RuntimeError("spot endpoint 503")

    def individual(ak, plain):
        return {"symbol": plain, "last_price": 10.0}

    fake_ak = SimpleNamespace(stock_zh_a_spot_em=spot)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)
    monkeypatch.setattr("openbb_finance.sources.akshare._fetch_individual_quote", individual)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    collector = SourceCollector()
    quote = await source.fetch_quote("600519.XSHG", collector=collector)
    assert quote["last_price"] == 10.0
    assert [e.source for e in collector.errors] == ["akshare"] and "503" in collector.errors[0].message
    assert (await source.fetch_quote("600519.XSHG"))["last_price"] == 10.0  # no collector: unchanged contract


async def test_equity_quote_public_route_records_akshare_market_request_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4: through ``api.fetch`` (not the adapter directly), a failed AKShare market-wide request is recorded
    in ``source_errors`` even though the per-symbol fallback answers. Only the akshare library calls are replaced."""
    import sys

    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    def spot():
        raise RuntimeError("spot endpoint 503")

    def individual(ak, plain):
        return {"symbol": plain, "last_price": 10.5, "source": "akshare"}

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_zh_a_spot_em=spot))
    monkeypatch.setattr("openbb_finance.sources.akshare._fetch_individual_quote", individual)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert [r.last_price for r in result.records] == [10.5]
    assert [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert "503" in result.metadata["source_errors"][0]["message"]


async def test_equity_quote_market_snapshot_outcomes_with_the_real_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """F28: real akshare SDK over a stubbed transport for *both* endpoints — the eastmoney market
    snapshot (``clist``) and the per-symbol quote (``stock/get``). HTTP 200 ``diff=[]`` is a valid
    empty snapshot and HTTP 503 a failed one; in both cases the per-symbol endpoint answers with the
    real eastmoney payload (``f43`` = last price, taken verbatim by the SDK) and a failed snapshot is
    listed in ``source_errors`` while a valid empty one is not."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    state: dict[str, Any] = {"status": 200, "payload": {"data": {"diff": [], "total": 0}}}
    quote_payload = {
        "rc": 0,
        "rt": 17,
        "svr": 1,
        "lt": 1,
        "full": 0,
        "data": {
            "f58": "贵州茅台",
            "f57": "600519",
            "f43": "1050",
            "f169": "1",
            "f170": "1",
            "f46": "0",
            "f44": "0",
            "f47": "1",
            "f48": "1",
            "f60": "x",
        },
    }
    endpoints: list[str] = []

    def answer(url: str, params):
        if "clist" in url:
            endpoints.append("market")
            return json_response(int(state["status"]), state["payload"])
        if "stock/get" in url:
            endpoints.append("individual")
            return json_response(200, quote_payload)
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)

    # Valid empty snapshot (no quotes in the market list; the SDK divides by zero) -> no error entry.
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert [r.last_price for r in result.records] == [1050.0]
    assert endpoints == ["market", "individual"]
    assert "source_errors" not in result.metadata

    # Failed snapshot (503; its empty body would parse into no rows) -> listed, per-symbol still answers.
    state.update(status=503)
    endpoints.clear()
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert [r.last_price for r in result.records] == [1050.0]
    assert [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert "503" in result.metadata["source_errors"][0]["message"]


async def test_equity_quote_per_symbol_fallback_empty_is_valid_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """F33: real akshare SDK; both quote levels answer HTTP 200 with no data -> a valid empty response
    (records [], no source_errors); the dashboard-style direct call still raises a SourceError."""
    import openbb_finance.sources.akshare as ak_mod
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource
    from openbb_finance.sources.base import SourceError

    # market snapshot: empty diff page; per-symbol endpoint (stock_individual_info_em): no quote data
    stub_requests_send(
        monkeypatch,
        lambda url, params: json_response(
            200,
            {"data": {"diff": [], "total": 0}}
            if "clist" in url
            else {"rc": 0, "rt": 17, "svr": 1, "lt": 1, "full": 0, "data": {}},
        ),
    )
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    registry = FakeRegistry({"akshare": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert result.records == [] and "source_errors" not in result.metadata
    with pytest.raises(SourceError):  # direct call without a collector keeps the dashboard contract
        await source.fetch_quote("600519.XSHG")
    assert ak_mod  # module referenced


async def test_akshare_direct_call_keeps_legacy_contract_on_parseable_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """F38: without a collector (dashboard direct calls) the adapter keeps its legacy return contract —
    a 503 whose body the SDK parses into contracts is returned as rows; only the library path rejects it."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    mark = pd.DataFrame({"mark": ["ZZ_SHFE"], "symbol": ["品种"]})
    monkeypatch.setattr(akshare_pkg, "futures_symbol_mark", lambda: mark)
    monkeypatch.setattr("akshare.futures.futures_zh_sina.futures_symbol_mark", lambda: mark)
    row = {**_SINA_ROW, "symbol": "zz2601", "exchange": "SHFE", "name": "zz2601"}
    stub_requests_send(monkeypatch, lambda url, params: json_response(503, [row]))
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    assert len(await source.fetch_futures_search("品种")) == 1  # legacy: returned
    registry = FakeRegistry({"akshare": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.search", query="品种")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]


def test_concurrent_first_install_wraps_each_transport_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """F40: two threads racing the very first install must not stack observers — one wrapper per
    transport, and a single request yields exactly one piece of evidence."""
    import threading

    import aiohttp
    import openbb_finance.transport as transport

    monkeypatch.setattr(transport, "_AIOHTTP_WRAPPED", False)
    monkeypatch.setattr(transport, "_REQUESTS_WRAPPED", False)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", _original_aiohttp_request)
    monkeypatch.setattr(requests.Session, "request", _original_requests_request)
    threads = [threading.Thread(target=transport.install_aiohttp_observer) for _ in range(8)]
    threads += [threading.Thread(target=transport.install_requests_observer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (
        getattr(aiohttp.ClientSession._request, "__openbb_observer__", None) is None
    )  # aiohttp hooks the body, not _request
    assert type(aiohttp.ClientResponse.__dict__["_body"]).__name__ == "_ObservedBody"
    transport.install_aiohttp_observer()  # idempotent afterwards
    assert type(aiohttp.ClientResponse.__dict__["_body"]).__name__ == "_ObservedBody"
    observer = requests.Session.request
    assert getattr(observer, "__openbb_observer__", None) == "requests"
    transport.install_requests_observer()
    assert requests.Session.request is observer


async def test_akshare_failed_mark_table_is_rejected_before_the_sdk_memoizes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F24 (concurrent window): the library path rejects a failed mark table inside the HTTP layer,
    before the SDK parses it and memoizes it process-wide. A second query running while the first is
    still inside that exchange cannot pick up the rejected table: both are recorded as failures and
    the SDK cache stays empty."""
    import threading

    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    # The sina mark table: per exchange a header row followed by ``[product name, mark]`` rows.
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    answered = threading.Event()
    release = threading.Event()
    seen: list[str] = []

    def answer(url: str, params):
        if "qihuohangqing" in url:
            seen.append("mark")
            answered.set()
            assert release.wait(10)
            return json_response(
                503, "var x = " + json.dumps(mark_table) + ";", text="var x = " + json.dumps(mark_table) + ";"
            )
        seen.append("contracts")
        return json_response(200, [_SINA_ROW])

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    first = asyncio.create_task(api.afetch("futures.search", query="品种"))
    assert await asyncio.to_thread(answered.wait, 5)
    second = asyncio.create_task(api.afetch("futures.search", query="品种"))
    await asyncio.sleep(0.05)
    release.set()
    for task in (first, second):
        result = await task
        assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert seen.count("mark") == 2
    assert akshare_sdk.futures_symbol_mark.cache_info().currsize == 0


async def test_akshare_failed_mark_table_is_evicted_from_the_sdk_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """F24 (review): the SDK memoizes the sina mark table with ``functools.lru_cache`` *after* parsing
    the body, so a rejected 503 table would be reused by every later call without any request. The
    adapter evicts it: the next call requests the table again and rejects it again."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    # The sina mark table: per exchange a header row followed by ``[product name, mark]`` rows.
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    requests_seen: list[str] = []

    def answer(url: str, params):
        requests_seen.append("mark" if "qihuohangqing" in url else "contracts")
        if "qihuohangqing" in url:
            return json_response(
                503, "var x = " + json.dumps(mark_table) + ";", text="var x = " + json.dumps(mark_table) + ";"
            )
        return json_response(200, [_SINA_ROW])

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    for attempt in (1, 2):
        result = api.fetch("futures.search", query="品种")
        assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"], attempt
    assert requests_seen.count("mark") == 2


async def test_akshare_mark_table_503_with_parseable_body_is_a_failed_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """F24: the sina mark table (a .js document the SDK parses) served with HTTP 503 but a parseable body
    must not be used: real SDK, status rejected, no rows, one source error."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    # The sina mark table: per exchange a header row followed by ``[product name, mark]`` rows.
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    stub_requests_send(
        monkeypatch,
        lambda url, params: json_response(
            503, "var x = " + json.dumps(mark_table) + ";", text="var x = " + json.dumps(mark_table) + ";"
        ),
    )
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.search", query="品种")
    assert result.records == [] and "503" in result.metadata["source_errors"][0]["message"]


async def test_transport_probes_are_task_scoped_and_never_uninstalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """F31: the transport probes record into a ContextVar through a process-wide wrapper that is installed
    once and never removed: two interleaved calls see only their own evidence, and nothing is left set
    on the global method afterwards."""
    import openbb_finance.transport as transport
    import requests

    # Stub *under* the observer (which wraps ``requests.Session.request``; the stub sits on ``send``).
    body = lambda url: "<generic:Obs/>" if "A" in url else "<message:DataSet/>"  # noqa: E731
    stub_requests_send(monkeypatch, lambda url, params: json_response(200, body(url), text=body(url)))
    transport.install_requests_observer()
    observer = requests.Session.request
    assert getattr(observer, "__openbb_observer__", None) == "requests"
    transport.install_requests_observer()
    assert requests.Session.request is observer  # idempotent: never re-wrapped

    async def task(key: str) -> list[str]:
        with transport.observe_requests() as mine:
            await asyncio.sleep(0)  # let the other task enter its own block
            requests.Session().get(f"https://x/{key}")
            await asyncio.sleep(0)  # interleave with the other task's request
            return [exchange.text for exchange in mine.requests]

    a, b = await asyncio.gather(task("A"), task("B"))
    assert a == ["<generic:Obs/>"] and b == ["<message:DataSet/>"]
    assert transport._current() is None  # reset after each block


async def test_pre_request_skips_are_not_recorded_on_every_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: a keyless TickFlow (SourceSkippedError) is never a failed request, whichever route catches it."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.tickflow import TickflowSource

    tickflow = TickflowSource(SourceConfig(name="tickflow", enabled=True))  # no key -> every call skips
    for name, params, capable in (
        ("index.available", {}, ("fetch_available_indices",)),
        ("equity.price.quote", {"symbol": "AAPL"}, ("fetch_quote",)),
        ("etf.historical", {"symbol": "SPY"}, ("fetch_price",)),
        ("index.price.historical", {"symbol": "000300.XSHG"}, ("fetch_price",)),
    ):
        fake = FakeSource("eastmoney", methods=capable, data=[{"symbol": "X"}] if "fetch_price" in capable else [])
        if "fetch_quote" in capable:
            fake.fetch_quote = None  # not capable: let the route end with an empty success
            fake = FakeSource("eastmoney")
        registry = FakeRegistry({"tickflow": tickflow, "eastmoney": fake})
        monkeypatch.setattr(routed, "build_default_registry", lambda reg=registry: reg)
        result = api.fetch(name, **params)
        assert "source_errors" not in result.metadata, (name, result.metadata)


async def test_tdx_futures_quote_http_200_empty_is_a_valid_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real TdxSource: HTTP 200 with no quote rows -> valid empty (no source_errors), not a failed request."""
    import httpx
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.tdx import TdxSource

    def fake_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [], "meta": {}})

    transport = httpx.MockTransport(fake_handler)
    real_init = httpx.AsyncClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    tdx = TdxSource(SourceConfig(name="tdx", enabled=True, base_url="http://tdx"))
    registry = FakeRegistry({"tdx": tdx})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.price.quote", symbol="rb.SHFE")
    assert result.records == [] and "source_errors" not in result.metadata


def _akshare_http(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> None:
    """HTTP boundary for the real akshare SDK: ``requests.Session.request`` answers from *state*.

    ``state = {"status": int, "payload": object}``. Only the sina mark table (a ``.js`` document the
    SDK parses itself) is replaced at the function level; everything else is the real SDK.
    """

    mark = pd.DataFrame({"mark": ["ZZ_SHFE", "HC_SHFE"], "symbol": ["螺纹X", "热卷X"]})

    def fake_mark():
        return mark

    monkeypatch.setattr(akshare_pkg, "futures_symbol_mark", fake_mark)
    monkeypatch.setattr("akshare.futures.futures_zh_sina.futures_symbol_mark", fake_mark)

    stub_requests_send(monkeypatch, lambda url, params: json_response(int(state["status"]), state["payload"]))


async def test_akshare_public_path_never_reuses_a_mark_table_cached_by_a_direct_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F24: the SDK memoizes the mark table process-wide without checking the response. A direct call
    (dashboard path, legacy contract: a 503 whose body parses is returned as rows) may have cached a
    failed table; the library path never reuses a table it did not validate itself — it evicts it and
    fetches one through the validator, which rejects and records the failure. The direct-call contract
    is unchanged."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    mark_body = "var x = " + json.dumps(mark_table) + ";"
    seen: list[str] = []

    def answer(url: str, params):
        if "qihuohangqing" in url:
            seen.append("mark")
            return json_response(503, mark_body, text=mark_body)  # parseable body, failed status
        if "getHQFuturesData" in url:
            seen.append("contracts")
            return json_response(200, [{**_SINA_ROW, "symbol": "zz2601", "exchange": "SHFE", "name": "品种2601"}])
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    registry = FakeRegistry({"akshare": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    # Direct call: legacy contract — the SDK parsed the 503 body into a table, rows are returned.
    assert len(await source.fetch_futures_search("品种")) == 1
    assert akshare_sdk.futures_symbol_mark.cache_info().currsize == 1
    seen.clear()
    # Public path: the unvalidated memoized table is evicted, re-requested through the validator and rejected.
    result = api.fetch("futures.search", query="品种")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert seen == ["mark"] and akshare_sdk.futures_symbol_mark.cache_info().currsize == 0
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_akshare_unvalidated_table_cached_concurrently_is_never_adopted(monkeypatch: pytest.MonkeyPatch) -> None:
    """F24 (mixed race): a direct call's 503 table can land in the SDK's process-wide memo *after* the
    library's own validated fetch started (last writer wins). The validation verdict is bound to the
    table object, never to the memoized function: a later public query that receives the unvalidated
    table evicts it, re-requests through the validator and records the failure."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    header = ["品种", "代码"]

    def mark_body(name: str) -> str:
        return (
            "var x = "
            + json.dumps(
                {
                    "czce": [header, ["a", "b"]],
                    "dce": [header, ["a", "b"]],
                    "shfe": [header, [name, "ZZ_SHFE"]],
                    "cffex": [header, ["a", "b"]],
                    "gfex": [header, ["a", "b"]],
                }
            )
            + ";"
        )

    states: dict[str, Any] = {"status": 503, "name": "BAD"}
    seen: list[str] = []

    def answer(url: str, params):
        if "qihuohangqing" in url:
            seen.append(f"mark:{states['status']}")
            return json_response(states["status"], mark_body(states["name"]), text=mark_body(states["name"]))
        if "getHQFuturesData" in url:
            seen.append("contracts")
            return json_response(200, [{**_SINA_ROW, "symbol": "zz2601", "exchange": "SHFE", "name": "x"}])
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    monkeypatch.setattr(routed, "build_default_registry", lambda: FakeRegistry({"akshare": source}))
    # 1. The direct (legacy) path caches the 503 table.
    assert len(await source.fetch_futures_search("BAD")) == 1
    assert akshare_sdk.futures_symbol_mark().attrs.get("openbb_validated") is None
    # 2. The library then validates its own fetch (200) — the memo, however, ends up holding the
    #    unvalidated table again (as when a concurrent direct call finished last).
    states.update(status=200, name="GOOD")
    akshare_sdk.futures_symbol_mark.cache_clear()
    assert len(await source.fetch_futures_search("GOOD")) == 1
    cached = akshare_sdk.futures_symbol_mark()
    cached.attrs.pop("openbb_validated", None)  # simulate the direct call's table winning the memo
    # 3. A public query never adopts it: evict, re-request (503 again upstream), reject and record.
    states.update(status=503, name="BAD")
    seen.clear()
    result = api.fetch("futures.search", query="GOOD")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert seen[0] == "mark:503"
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_akshare_contract_request_uses_the_mapping_validated_in_this_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F24: the SDK's ``futures_zh_realtime`` re-reads its process-wide memo to map a product to its
    sina node. When a direct call (legacy contract) has put a *different* mapping for the same
    product into that memo, the public query must request the node from *its own* validated table
    — both paths run here, each requesting its own node."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    header = ["品种", "代码"]

    def mark_body(node: str) -> str:
        return (
            "var x = "
            + json.dumps(
                {
                    "czce": [header, ["a", "b"]],
                    "dce": [header, ["a", "b"]],
                    "shfe": [header, ["SAME_PRODUCT", node]],
                    "cffex": [header, ["a", "b"]],
                    "gfex": [header, ["a", "b"]],
                }
            )
            + ";"
        )

    state: dict[str, Any] = {"status": 200, "node": "ZZ_SHFE"}
    requested_nodes: list[str] = []

    def answer(url: str, params):
        if "qihuohangqing" in url:
            body = mark_body(state["node"])
            return json_response(state["status"], body, text=body)
        if "getHQFuturesData" in url:
            node = params["node"]
            requested_nodes.append(node)
            return json_response(
                200, [{**_SINA_ROW, "symbol": f"{node.split('_')[0].lower()}2601", "exchange": "SHFE", "name": "x"}]
            )
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    monkeypatch.setattr(routed, "build_default_registry", lambda: FakeRegistry({"akshare": source}))
    # 1. Direct call (legacy contract): memoizes the ZZ_SHFE mapping and requests ZZ_SHFE.
    assert len(await source.fetch_futures_search("SAME_PRODUCT")) == 1
    assert requested_nodes == ["ZZ_SHFE"]
    # 2. Public query: fetches and validates its own table (HC_SHFE) and requests HC_SHFE from it,
    #    although the memo still holds the direct call's ZZ_SHFE table at that moment.
    state.update(status=200, node="HC_SHFE")
    requested_nodes.clear()
    result = api.fetch("futures.search", query="SAME_PRODUCT")
    assert [r.symbol for r in result.records] == ["HC.SHFE"] and "source_errors" not in result.metadata
    assert requested_nodes == ["HC_SHFE"]
    assert akshare_sdk.futures_symbol_mark().attrs.get("openbb_validated") is True
    # 3. A direct call that replaces the memo with an unvalidated table is never adopted later.
    state.update(status=503, node="ZZ_SHFE")
    akshare_sdk.futures_symbol_mark.cache_clear()
    assert len(await source.fetch_futures_search("SAME_PRODUCT")) == 1  # legacy: parses the 503 body
    assert akshare_sdk.futures_symbol_mark().attrs.get("openbb_validated") is None
    requested_nodes.clear()
    result = api.fetch("futures.search", query="SAME_PRODUCT")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]
    assert requested_nodes == []  # nothing was requested from the unvalidated mapping
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_akshare_library_path_contract_request_goes_through_the_node_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The library path issues the realtime contract request through ``_fetch_realtime_contracts``
    with the node resolved from the validated table (never through the SDK's memo re-read)."""
    import akshare as akshare_sdk
    import openbb_finance.sources.akshare as akshare_mod
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    mark_body = "var x = " + json.dumps(mark_table) + ";"
    stub_requests_send(
        monkeypatch,
        lambda url, params: (
            json_response(200, mark_body, text=mark_body) if "qihuohangqing" in url else json_response(200, [_SINA_ROW])
        ),
    )
    calls: list[str] = []
    real = akshare_mod._fetch_realtime_contracts

    def spy(node: str):
        calls.append(node)
        return real(node)

    monkeypatch.setattr(akshare_mod, "_fetch_realtime_contracts", spy)
    monkeypatch.setattr(
        routed,
        "build_default_registry",
        lambda: FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))}),
    )
    api.fetch("futures.search", query="品种")
    assert calls == ["ZZ_SHFE"]
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_equity_quote_page_failure_after_a_successful_page_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    """F42: the eastmoney market snapshot is paginated over one URL; the evidence of a ``requests``
    call is never de-duplicated by URL/body, so a 503 on page 2 (same body as page 1) is recorded and
    the fallback to the per-symbol endpoint carries the source error."""
    from urllib.parse import parse_qs, urlsplit

    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    fields = (
        "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13,f14,f15,f16,f17,f18,f20,f21,f22,"
        "f23,f24,f25,f62,f115,f128,f136,f152,f190,f191"
    ).split(",")
    row = dict.fromkeys(fields, 1)
    row.update(f12="600000", f14="other", f2=1050)
    page_body = {"data": {"diff": [row], "total": 400}}
    quote_payload = {
        "rc": 0,
        "rt": 17,
        "svr": 1,
        "lt": 1,
        "full": 0,
        "data": {
            "f58": "贵州茅台",
            "f57": "600519",
            "f43": "1050",
            "f169": "1",
            "f170": "1",
            "f46": "0",
            "f44": "0",
            "f47": "1",
            "f48": "1",
            "f60": "x",
        },
    }
    pages: list[str] = []

    def answer(url: str, params):
        if "clist" in url:
            page = parse_qs(urlsplit(url).query)["pn"][0]
            pages.append(page)
            return json_response(200 if page == "1" else 503, page_body)  # page 2 fails, page 1's body
        if "stock/get" in url:
            return json_response(200, quote_payload)
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("equity.price.quote", symbol="600519.XSHG")
    assert pages[0] == "1" and "2" in pages
    assert [r.last_price for r in result.records] == [1050.0]  # per-symbol fallback answered
    assert (
        "503" in result.metadata["source_errors"][0]["message"]
        and result.metadata["source_errors"][0]["source"] == "akshare"
    )


async def test_akshare_futures_valid_empty_shape_is_per_endpoint_family(monkeypatch: pytest.MonkeyPatch) -> None:
    """F24: the valid "no data" document depends on the endpoint the SDK called. The sina realtime
    contracts document is a list — only a bare ``[]`` is a valid empty response there; the eastmoney
    shapes (``{"data": {}}``, ``{"data": {"diff": []}}``) are malformed on that endpoint and are
    recorded as failures. The eastmoney quote endpoints keep their own shapes."""
    import akshare as akshare_sdk
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    akshare_sdk.futures_symbol_mark.cache_clear()
    # The sina mark table: per exchange a header row followed by ``[product name, mark]`` rows.
    header = ["品种", "代码"]
    mark_table = {
        "czce": [header, ["a", "b"]],
        "dce": [header, ["a", "b"]],
        "shfe": [header, ["品种", "ZZ_SHFE"]],
        "cffex": [header, ["a", "b"]],
        "gfex": [header, ["a", "b"]],
    }
    mark_body = "var x = " + json.dumps(mark_table) + ";"
    state: dict[str, Any] = {"contracts": []}
    requested: list[str] = []

    def answer(url: str, params):
        if "qihuohangqing" in url:
            return json_response(200, mark_body, text=mark_body)
        if "getHQFuturesData" in url:
            requested.append("contracts")
            return json_response(200, state["contracts"])
        raise AssertionError(url)

    stub_requests_send(monkeypatch, answer)
    registry = FakeRegistry({"akshare": AkshareSource(SourceConfig(name="akshare", enabled=True))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.search", query="品种")
    assert result.records == [] and "source_errors" not in result.metadata  # sina's valid empty: []
    assert requested == ["contracts"]
    for eastmoney_shape in ({"data": {}}, {"data": {"diff": []}}, {"data": {"list": []}}, {"data": None}):
        state["contracts"] = eastmoney_shape
        result = api.fetch("futures.search", query="品种")
        assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"], (
            eastmoney_shape
        )
    akshare_sdk.futures_symbol_mark.cache_clear()


async def test_akshare_futures_outcomes_classified_on_the_transport_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """F24: with the real akshare SDK, HTTP 200 `[]` (no listed contracts) is a valid empty response;
    HTTP 503 and a non-empty payload missing a column are failed requests. Only ``requests`` is replaced."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    state: dict[str, Any] = {"status": 200, "payload": []}
    _akshare_http(monkeypatch, state)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    registry = FakeRegistry({"akshare": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)

    result = api.fetch("futures.search", query="螺纹X")
    assert result.records == [] and "source_errors" not in result.metadata  # 200 [] -> valid empty

    state.update(status=503, payload=[])
    result = api.fetch("futures.search", query="螺纹X")
    assert [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]  # 503 -> failed request

    state.update(status=200, payload=[{"symbol": "zz2601"}])  # non-empty but missing the SDK columns -> malformed
    result = api.fetch("futures.search", query="螺纹X")
    assert [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]

    # HTTP status is authoritative: a 503 whose body happens to parse into contracts is still a failure.
    full = {**_SINA_ROW, "symbol": "zz2601", "exchange": "SHFE", "name": "zz2601"}
    state.update(status=503, payload=[full])
    result = api.fetch("futures.search", query="螺纹X")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]

    # A nested object without the endpoint's empty shape is malformed, never "empty".
    state.update(status=200, payload={"data": {"unexpected": 1}})
    result = api.fetch("futures.search", query="螺纹X")
    assert [e["source"] for e in result.metadata["source_errors"]] == ["akshare"]

    # Without a collector the direct call keeps the legacy contract: empty -> [], failures -> [].
    state.update(status=200, payload=[])
    assert await source.fetch_futures_search("螺纹X") == []
    state.update(status=503, payload=[])
    assert await source.fetch_futures_search("螺纹X") == []


async def test_akshare_futures_partial_failure_is_recorded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: real AkshareSource + real SDK over a stubbed transport: one product's request fails (503),
    another returns rows -> the failure is recorded once in source_errors (no duplicate from the route)."""
    from openbb_finance.config import SourceConfig
    from openbb_finance.sources.akshare import AkshareSource

    calls: list[str] = []

    def send(url: str, params: dict) -> "requests.Response":
        calls.append(url)
        node = str(params.get("node", ""))
        if "RB" in node:  # 螺纹X -> RB_SHFE: 503
            return json_response(503, [])
        return json_response(200, [{**_SINA_ROW, "symbol": "hc2601", "exchange": "SHFE", "name": "热卷2601"}])

    mark = pd.DataFrame({"mark": ["RB_SHFE", "HC_SHFE"], "symbol": ["螺纹X", "热卷X"]})
    monkeypatch.setattr(akshare_pkg, "futures_symbol_mark", lambda: mark)
    monkeypatch.setattr("akshare.futures.futures_zh_sina.futures_symbol_mark", lambda: mark)
    stub_requests_send(monkeypatch, send)
    source = AkshareSource(SourceConfig(name="akshare", enabled=True))
    registry = FakeRegistry({"akshare": source})
    monkeypatch.setattr(routed, "build_default_registry", lambda: registry)
    result = api.fetch("futures.search", query="X")  # name mode: both products share "X"
    assert len(result.records) == 1
    errors = result.metadata["source_errors"]
    assert [e["source"] for e in errors] == ["akshare"]  # recorded exactly once (no duplicate from the route)

    # All-fail through the route: the adapter re-raises the last failure; the collector de-duplicates it.
    stub_requests_send(monkeypatch, lambda url, params: _resp(503))
    result = api.fetch("futures.search", query="X")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["akshare", "akshare"]


#: Every column the real ``akshare.futures_zh_realtime`` reads (``temp_df[...]``), with plausible values.
_SINA_ROW = {
    c: "1"
    for c in (
        "trade",
        "settlement",
        "presettlement",
        "prevsettlement",
        "open",
        "high",
        "low",
        "close",
        "preclose",
        "bidprice1",
        "askprice1",
        "bidvol1",
        "askvol1",
        "volume",
        "position",
        "bid",
        "ask",
        "changepercent",
    )
}


def _resp(status: int, payload: object = []) -> "requests.Response":
    import requests

    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(payload).encode()
    return response


async def test_empty_data_and_no_records_are_successes(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb_core.provider.utils.errors import EmptyDataError

    class _Empty(Fetcher[QueryParams, list[Data]]):
        require_credentials = False

        @staticmethod
        def transform_query(params):
            return QueryParams(**params)

        @staticmethod
        async def aextract_data(query, credentials, **kwargs):
            raise EmptyDataError()

        @staticmethod
        def transform_data(query, data, **kwargs):  # pragma: no cover
            return []

    result = await run_fetcher(_Empty, {}, source="x")
    assert result.records == [] and result.metadata == {}


async def test_malformed_transform_result_is_query_error() -> None:
    class _Bad(Fetcher[QueryParams, list[Data]]):
        require_credentials = False

        @staticmethod
        def transform_query(params):
            return QueryParams(**params)

        @staticmethod
        async def aextract_data(query, credentials, **kwargs):
            return [{"nope": 1}]

        @staticmethod
        def transform_data(query, data, **kwargs):
            return "not-a-list"

    with pytest.raises(QueryError):
        await run_fetcher(_Bad, {}, source="x")


# --------------------------------------------------------------------------- #
# 9. Redaction
# --------------------------------------------------------------------------- #


SECRET = "SUPERSECRETTOKEN"


def test_redact_text_strips_urls_userinfo_and_truncates() -> None:
    text = f"failed https://user:pw@host.example/path?token={SECRET}#frag " + "x" * 500
    out = redact_text(text, secrets=[SECRET])
    assert "user:pw@" not in out and "token=" not in out and SECRET not in out and "#frag" not in out
    assert out.startswith("failed https://host.example/path")
    assert len(out) <= 303


def test_redact_text_compacts_pydantic_errors() -> None:
    from pydantic import ValidationError

    try:
        FinanceEquityHistoricalQueryParams(limit=0)  # any pydantic model with a ge=1 constraint
    except ValidationError as exc:
        out = redact_text(str(exc))
    assert "limit Input should be greater than or equal to 1" in out
    assert "errors.pydantic.dev" not in out and "input_value" not in out


@pytest.fixture
def secret_in_config(monkeypatch: pytest.MonkeyPatch, tmp_path) -> str:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "openbb_finance.toml").write_text(f'[sources.tdx]\napi_key = "{SECRET}"\n', encoding="utf-8")
    return SECRET


async def test_secret_never_leaks_single_source_failure(secret_in_config: str, registry: FakeRegistry) -> None:
    registry.sources["eastmoney"] = FakeSource(
        "eastmoney",
        methods=("fetch_etf_search",),
        error=SourceError(f"GET https://x/y?token={SECRET} body={SECRET}"),
    )
    with pytest.raises(QueryError) as excinfo:
        api.fetch("etf.search", query="x")
    assert SECRET not in str(excinfo.value)
    assert SECRET not in repr(excinfo.value.detail.as_dict())


async def test_secret_never_leaks_multi_source_paths(secret_in_config: str, registry: FakeRegistry) -> None:
    registry.sources["tdx"] = FakeSource("tdx", error=SourceError(f"https://h/y?token={SECRET}"))
    registry.sources["tickflow"] = FakeSource("tickflow", data=bars("AAPL", 2, "tickflow"))
    result = api.fetch("equity.price.historical", symbol="AAPL")
    assert SECRET not in str(result.metadata)
    registry.sources["tickflow"].error = SourceError(f"{SECRET}")
    registry.sources["tickflow"].data = None
    result = api.fetch("equity.price.historical", symbol="AAPL")
    assert SECRET not in str(result.metadata)


# --------------------------------------------------------------------------- #
# 10. Sync wrapper and concurrency
# --------------------------------------------------------------------------- #


async def test_sync_fetch_inside_running_loop() -> None:
    registry = FakeRegistry({"tdx": FakeSource("tdx", data=bars("AAPL", 3))})
    original = routed.build_default_registry
    routed.build_default_registry = lambda: registry
    try:
        result = await asyncio.to_thread(api.fetch, "equity.price.historical", symbol="AAPL")
        assert len(result.records) == 3
        result = api.fetch("equity.price.historical", symbol="AAPL")
        assert len(result.records) == 3
    finally:
        routed.build_default_registry = original


def test_concurrent_sync_calls_do_not_stack_loops() -> None:
    registry = FakeRegistry({"tdx": FakeSource("tdx", data=bars("AAPL", 3))})
    original = routed.build_default_registry
    routed.build_default_registry = lambda: registry
    try:
        threads = [
            threading.Thread(target=lambda: api.fetch("equity.price.historical", symbol="AAPL")) for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert all(not t.is_alive() for t in threads)
    finally:
        routed.build_default_registry = original


async def test_cv_clients_reused_across_sync_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """ConvexValue keeps one AsyncClient per loop; repeated sync calls must reuse the background loop's client."""
    import httpx

    monkeypatch.setattr(cv, "_get_api_key", lambda: "k")

    def fake_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"sector": "Tech", "weightPercentage": 25.0}])

    transport = httpx.MockTransport(fake_handler)
    real_init = httpx.AsyncClient.__init__
    loops: set[int] = set()

    def patched_init(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)
    for _ in range(3):
        api.fetch("etf.sectors", symbol="SPY")
    # The real per-loop cache has no entry bound to a closed loop: every cached
    # client belongs to a loop that is still running (the resident one), and the
    # repeated sync calls all landed on that single loop.
    assert len(cv._client_by_loop) == 1
    for loop in list(cv._client_by_loop):
        assert not loop.is_closed()
        loops.add(id(loop))
    assert len(loops) == 1


async def test_slow_oecd_request_does_not_block_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow sync extractor (OECD CPI runs in a worker thread) leaves the loop free for other tasks."""
    import openbb_oecd.utils.helpers as oecd_helpers
    from pandas import DataFrame

    ticks: list[float] = []

    def slow_cached(url, function=None, query_dict=None, **kwargs):
        time.sleep(0.4)
        return DataFrame(
            {
                "REF_AREA": ["USA"],
                "TIME_PERIOD": ["2024-Q1"],
                "VALUE": [1.0],
                "EXPENDITURE": ["_T"],
                "METHODOLOGY": ["N"],
                "UNIT_MEASURE": ["PA"],
                "FREQ": ["Q"],
            }
        )

    monkeypatch.setattr(oecd_helpers, "get_possibly_cached_data", slow_cached)

    async def ticker():
        for _ in range(10):
            ticks.append(time.monotonic())
            await asyncio.sleep(0.05)

    async def run_cpi():
        return await api.afetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")

    ticker_task = asyncio.create_task(ticker())
    result, _ = await asyncio.gather(run_cpi(), ticker_task)
    assert len(result.records) == 1
    # The ticker kept running while the slow extractor was in flight.
    assert len(ticks) == 10


def test_error_detail_shape() -> None:
    detail = ErrorDetail(source="s", category="c", message="m")
    assert detail.as_dict() == {"source": "s", "category": "c", "message": "m"}


async def test_ratios_ttm_period_maps_suffixed_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """``period=ttm`` reads ``ratios-ttm`` and maps the TTM-suffixed upstream keys onto the standard names
    (``netIncomePerEBTTTM`` included); the reporting period is TTM with no period end."""
    seen: dict[str, Any] = {}

    async def fake_fetch_fmp(endpoint, **params):
        seen["endpoint"] = endpoint
        seen.update(params)
        return [
            {
                "symbol": "AAPL",
                "currentRatioTTM": 1.02,
                "netIncomePerEBTTTM": 0.83,
                "debtToEquityRatioTTM": 1.87,
                "dividendYieldTTM": 0.0042,
                "priceToEarningsRatioTTM": 0.0,
            }
        ]

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    result = api.fetch("equity.fundamental.ratios", symbol="AAPL", period="ttm", limit=None)
    row = result.records[0]
    assert seen["endpoint"] == "ratios-ttm" and seen["limit"] is None
    assert row.current_ratio == 1.02 and row.net_income_per_ebt == 0.83
    assert row.debt_to_equity_ratio == 1.87 and row.dividend_yield == 0.0042
    assert row.price_to_earnings_ratio == 0.0 and row.fiscal_period == "TTM"
    assert row.period_ending is None and row.fiscal_year is None
