"""CLI tests: dynamic signatures, envelope, exit codes, stdout purity, stderr redaction, batch.

The CLI is a thin wrapper; tests therefore drive ``openbb_agent_cli.cli.main``
with the library registry replaced by fakes (``conftest`` from openbb_finance
is reused via ``sys.path``), and assert on the JSON document printed to stdout.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

LIB_TESTS = Path(__file__).resolve().parents[2] / "openbb_finance" / "tests"
sys.path.insert(0, str(LIB_TESTS))
sys.path.insert(0, str(LIB_TESTS.parent / "src"))

import openbb_finance.models._routed as routed  # noqa: E402
from conftest import FakeRegistry, FakeSource, bars  # noqa: E402
from openbb_agent_cli import batch as batch_mod  # noqa: E402
from openbb_agent_cli import cli  # noqa: E402
from openbb_agent_cli.signature import build_function, cli_annotation, coerce_json  # noqa: E402
from openbb_finance.commands import get_command  # noqa: E402
from openbb_finance.redact import redact_text  # noqa: E402

from openbb_finance import ParameterValidationError, api  # noqa: E402

SECRET = "CLISECRETTOKEN123"


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry({"tdx": FakeSource("tdx", data=bars("600519.XSHG", 5))})
    monkeypatch.setattr(routed, "build_default_registry", lambda: fake)
    return fake


def run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, Any, str]:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    captured = capsys.readouterr()
    assert captured.out.count("\n") == 1, "stdout must contain exactly one JSON document"
    return exc.value.code, json.loads(captured.out), captured.err


# --------------------------------------------------------------------------- #
# Dynamic signatures: every command
# --------------------------------------------------------------------------- #


_ALL_COMMANDS = [c["name"] for c in api.list_commands()]


@pytest.mark.parametrize("name", _ALL_COMMANDS)
def test_every_command_has_a_generated_signature(name: str) -> None:
    described = api.describe(name)
    query_cls = get_command(name).query_params_type
    function, _ = build_function(name, described, query_cls, run=lambda p: p)
    signature = inspect.signature(function)
    assert list(signature.parameters) == list(query_cls.model_fields)
    for field_name, field in query_cls.model_fields.items():
        param = signature.parameters[field_name]
        if field.is_required():
            assert param.default is inspect.Parameter.empty, field_name
        else:
            expected = field.default_factory() if field.default_factory is not None else field.default
            assert param.default == expected, field_name
    assert function.__doc__


@pytest.mark.parametrize("name", _ALL_COMMANDS)
def test_every_command_renders_help(capsys: pytest.CaptureFixture[str], name: str) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([name, "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert name in out
    assert "Traceback" not in out


def test_cli_registers_every_library_command_plus_batch() -> None:
    from openbb_agent_cli.cli import app

    registered = set(app._commands)
    assert {c["name"] for c in api.list_commands()} <= registered
    assert "batch" in registered


def test_sector_accepts_single_and_multiple_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--sector Tech` and `--sector Tech --sector Health` both parse into list[str] (parsed by cyclopts)."""
    from openbb_finance.sources.tradingview import fetch_equity_screener as real_fetch

    seen: list[Any] = []

    async def fake_fetch(**kwargs):
        seen.append(kwargs["sector"])
        return [{"symbol": "AAPL"}]

    monkeypatch.setattr("openbb_finance.sources.tradingview.fetch_equity_screener", fake_fetch)
    assert real_fetch  # sanity: the symbol we patch exists
    code, payload, _ = run_cli(["equity.screener", "--sector", "Tech"], capsys)
    assert code == 0 and seen[-1] == ["Tech"]
    code, payload, _ = run_cli(["equity.screener", "--sector", "Tech", "--sector", "Health"], capsys)
    assert code == 0 and seen[-1] == ["Tech", "Health"]


def test_list_parameters_parse_and_defaults_show_in_help(capsys: pytest.CaptureFixture[str]) -> None:
    function, _ = build_function(
        "technical.indicators",
        api.describe("technical.indicators"),
        get_command("technical.indicators").query_params_type,
        run=lambda p: p,
    )
    out = function("AAPL", indicators=["rsi", "macd"], sma_lengths=[10, 20])
    assert out["indicators"] == ["rsi", "macd"] and out["sma_lengths"] == [10, 20]
    assert out["ema_lengths"] == [20] and out["rsi_length"] == 14 and out["limit"] is None
    with pytest.raises(SystemExit):
        cli.main(["technical.indicators", "--help"])
    import re

    help_text = re.sub(r"[│╭╮╰╯─]+", " ", capsys.readouterr().out)
    help_text = " ".join(help_text.split())
    assert "[default: ['rsi', 'macd', 'sma', 'ema', 'bbands', 'atr', 'stoch', 'vwap']]" in help_text
    assert "[default: [20, 50]]" in help_text


def test_type_mapping_follows_the_plan() -> None:
    from datetime import date
    from typing import Literal, Union

    assert cli_annotation(str) == (str, False)
    assert cli_annotation(Literal["a", "b"]) == (Literal["a", "b"], False)
    assert cli_annotation(list[int]) == (list[int], False)
    assert cli_annotation(str | list[str] | None) == (list[str] | None, False)
    assert cli_annotation(date | None) == (str | None, False)
    assert cli_annotation(list[dict[str, Any]] | None) == (str | None, True)
    assert cli_annotation(list[Literal["call", "put"]] | None) == (list[Literal["call", "put"]] | None, False)
    assert cli_annotation(Union[list[str], str, None]) == (list[str] | None, False)
    assert coerce_json('[{"field": "a"}]', json_string=True) == [{"field": "a"}]
    assert coerce_json(["x"], json_string=False) == ["x"]


# --------------------------------------------------------------------------- #
# Execution, envelope, exit codes
# --------------------------------------------------------------------------- #


def test_success_envelope_with_schema_and_meta(capsys: pytest.CaptureFixture[str], registry: FakeRegistry) -> None:
    code, payload, err = run_cli(["equity.price.historical", "600519.XSHG", "--limit", "2"], capsys)
    assert code == 0
    assert len(payload["results"]) == 2
    assert payload["_schema"]["date"].startswith("The date")
    assert payload["_meta"] == {"returned": 2, "filtered": 5, "truncated": True}
    # Records are the library's serialized records verbatim (nulls included).
    assert all(rec.get("vwap") is None for rec in payload["results"])
    assert err == ""


def test_parameter_error_exit_2_and_query_error_exit_1(
    capsys: pytest.CaptureFixture[str], registry: FakeRegistry
) -> None:
    code, payload, _ = run_cli(["equity.price.historical", "600519.XSHG", "--limit", "0"], capsys)
    assert code == 2 and payload["code"] == "PARAMETER_ERROR" and "limit" in payload["error"]
    registry.sources["tdx"] = FakeSource("tdx", methods=("fetch_futures_search",), error=RuntimeError("tdx down"))
    code, payload, _ = run_cli(["futures.search", "--query", "rb"], capsys)
    # futures.search is a fallback route (tdx -> akshare): all sources fail -> empty success with source_errors
    assert code == 0 and payload["results"] == [] and payload["_meta"]["source_errors"][0]["source"] == "tdx"
    registry.sources["eastmoney"] = FakeSource(
        "eastmoney", methods=("fetch_etf_search",), error=RuntimeError("eastmoney 500")
    )
    code, payload, _ = run_cli(["etf.search", "--query", "x"], capsys)
    # The envelope carries the library's redacted ErrorDetail (source/category/message).
    assert code == 1
    assert payload == {"error": "eastmoney 500", "code": "QUERY_ERROR", "source": "eastmoney", "category": "error"}


def test_cli_usage_error_is_cli_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, payload, _ = run_cli(["equity.price.historical"], capsys)
    assert code == 2 and payload["code"] == "CLI_ERROR"
    code, payload, _ = run_cli(["nope.nope"], capsys)
    assert code == 2 and payload["code"] == "CLI_ERROR"


def test_empty_results_are_success(capsys: pytest.CaptureFixture[str], registry: FakeRegistry) -> None:
    registry.sources["tdx"].data = []
    code, payload, _ = run_cli(["equity.price.historical", "600519.XSHG"], capsys)
    assert code == 0 and payload["results"] == []


def test_options_query_envelope_keeps_empty_strings_and_omits_schema(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from openbb_finance.sources import convexvalue as cv

    async def fake_fetch_query(sql: str, max_rows: int | None = None) -> dict[str, Any]:
        return {"rows": [{"col": "", "n": None, "z": 0}], "row_count": 5, "truncated": True, "elapsed_ms": 7}

    monkeypatch.setattr(cv, "fetch_query", fake_fetch_query)
    code, payload, _ = run_cli(["derivatives.options.query", "--sql", "SELECT 1", "--max-rows", "10"], capsys)
    assert code == 0
    # SQL NULL (n=None) and the empty string both survive verbatim.
    assert payload == {
        "results": [{"col": "", "n": None, "z": 0}],
        "_meta": {"returned": 1, "row_count": 5, "truncated": True, "elapsed_ms": 7},
    }


def test_screener_fields_search_and_all(capsys: pytest.CaptureFixture[str]) -> None:
    code, payload, _ = run_cli(["equity.screener.fields", "--search", "RSI"], capsys)
    assert (
        code == 0
        and payload["results"]
        and all("RSI" in r["label"].upper() or "RSI" in r["name"] for r in payload["results"][:5])
    )
    assert set(payload["results"][0]) == {"name", "label"}
    code, payload, _ = run_cli(["equity.screener.fields", "--all"], capsys)
    assert code == 0 and len(payload["results"]) > 3000
    code, payload, _ = run_cli(["equity.screener.fields", "--search", "x", "--all"], capsys)
    assert code == 2 and "mutually exclusive" in payload["error"]


def test_metadata_reaches_the_envelope(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from openbb_finance.sources import convexvalue as cv

    async def fake_fetch_screen(**kwargs: Any) -> dict[str, Any]:
        return {
            "columns": ["underlying_ticker", "open_interest"],
            "rows": [["SPY", 1000], ["QQQ", None]],
            "row_count": 2,
            "truncated": True,
        }

    monkeypatch.setattr(cv, "fetch_screen", fake_fetch_screen)
    code, payload, _ = run_cli(["derivatives.options.screener"], capsys)
    assert code == 0
    assert payload["_meta"]["row_count"] == 2 and payload["_meta"]["truncated"] is True
    assert "_schema" not in payload  # dynamic columns


# --------------------------------------------------------------------------- #
# stdout purity and stderr redaction
# --------------------------------------------------------------------------- #


def test_source_stdout_prints_do_not_pollute_stdout(registry: FakeRegistry, capsys: pytest.CaptureFixture[str]) -> None:
    original = registry.sources["tdx"].fetch_price

    async def noisy(query):
        print("login success!")
        print("logout success!")
        return await original(query)

    registry.sources["tdx"].fetch_price = noisy
    code, payload, err = run_cli(["equity.price.historical", "600519.XSHG"], capsys)
    assert code == 0 and len(payload["results"]) == 5
    assert "login success" not in capsys.readouterr().out


def test_stderr_logs_are_redacted(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "openbb_finance.toml").write_text(f'[sources.tdx]\napi_key = "{SECRET}"\n', encoding="utf-8")

    original = registry.sources["tdx"].fetch_price

    async def leaky(query):
        logging.getLogger("openbb_finance.sources.tdx").warning("request to https://h/p?token=%s failed", SECRET)
        import warnings

        warnings.warn(f"insecure {SECRET}")
        print(f"source print {SECRET}")
        return await original(query)

    registry.sources["tdx"].fetch_price = leaky
    code, payload, err = run_cli(["equity.price.historical", "600519.XSHG"], capsys)
    assert code == 0
    assert SECRET not in err
    assert SECRET not in json.dumps(payload)
    assert "Traceback" not in err


def test_exception_logs_short_and_stripped_secrets_and_cyclopts_echo_are_redacted(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    """AC9: no credential marker reaches stdout/stderr via exception chains, short keys or argument echoes."""
    short_key = "ab"
    (tmp_path / "openbb_finance.toml").write_text(
        f'[sources.tdx]\napi_key = "  {SECRET}  "\n[sources.tickflow]\napi_key = "{short_key}"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    original = registry.sources["tdx"].fetch_price

    async def leaky(query):
        # 1. A provider logging the full exception chain (URL with query string + credentials).
        try:
            raise RuntimeError(f"GET https://user:{SECRET}@host/x?token={SECRET} failed")
        except RuntimeError:
            logging.getLogger("openbb_finance.sources.tdx").exception("upstream failed")
        # 2. A short credential that adapters strip before sending.
        logging.getLogger("openbb_finance.sources.tdx").error("tickflow auth failed for key=%s", short_key)
        return await original(query)

    registry.sources["tdx"].fetch_price = leaky
    code, payload, err = run_cli(["equity.price.historical", "600519.XSHG"], capsys)
    assert code == 0
    assert SECRET not in err and "Traceback" not in err and "user:" not in err
    assert "key=***" in err and short_key not in err.replace("key=***", "")

    # 3. Cyclopts echoes the offending argument value; the envelope must carry the redacted form only.
    code, payload, err = run_cli(["equity.screener", "--market", SECRET], capsys)
    assert code == 2 and payload["code"] == "CLI_ERROR"
    assert (
        payload["error"] == 'Invalid value "***" for --market. Choose from: "america", "hongkong", "china", "global".'
    )
    assert SECRET not in err and "Traceback" not in err

    # 4. Malformed JSON for a JSON-string argument is a parameter error with no traceback.
    code, payload, err = run_cli(["derivatives.options.screener", "--extra-filters", "["], capsys)
    assert code == 2 and payload["code"] == "PARAMETER_ERROR" and payload["source"] == "cli"
    assert "Traceback" not in err and SECRET not in err


def test_third_party_propagate_false_handler_is_hardened_at_execution(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    """F1: a logger with its own StreamHandler and propagate=False, attached after CLI import, is still redacted."""
    import httpx

    monkeypatch.chdir(tmp_path)
    (tmp_path / "openbb_finance.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv("CV_API_KEY", SECRET)

    third = logging.getLogger("third_party.sdk")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    third.addHandler(handler)
    third.propagate = False
    try:
        import openbb_finance.sources.convexvalue as cv

        late = logging.getLogger("third_party.attached_during_execution")

        async def fake_send(self, request, **kwargs):
            # A handler attached *during* execution (after any one-shot hardening scan) must be hardened too.
            if not late.handlers:
                late_handler = logging.StreamHandler(sys.stderr)
                late_handler.setFormatter(logging.Formatter("%(message)s"))
                late.addHandler(late_handler)
                late.propagate = False
            late.exception("late auth=%s", SECRET)
            third.exception("auth=%s url=https://u:p@h/x?k=%s", SECRET, SECRET)  # outside an except block
            try:
                raise RuntimeError(f"boom https://u:{SECRET}@h/x?k={SECRET}")
            except RuntimeError:
                third.exception("auth=%s", SECRET)
            # Re-configuring the formatter AFTER attach must not bypass redaction: a custom
            # `%(auth)s` extra field (percent style) and a brace-style formatter are both covered.
            for h in third.handlers:
                h.setFormatter(logging.Formatter("%(message)s auth=%(auth)s", style="%"))
            third.error("reconfigured auth=%s", "x", extra={"auth": SECRET})
            for h in third.handlers:
                h.setFormatter(logging.Formatter("{levelname} {message}", style="{"))
            third.error("brace auth={auth}", extra={"auth": SECRET})
            # A handler bound to the real stdout must not pollute the single JSON envelope.
            out = logging.getLogger("third_party.stdout_bound")
            if not out.handlers:
                stdout_handler = logging.StreamHandler(sys.__stdout__)
                out.addHandler(stdout_handler)
                out.propagate = False
            out.error("stdout leak auth=%s", SECRET)
            # Logger name carrying the credential + a formatter that raises on the record's message.
            bad = logging.getLogger(f"third_party.badfmt.{SECRET}")
            if not bad.handlers:
                bad_handler = logging.StreamHandler(sys.stderr)
                bad.addHandler(bad_handler)
                bad.propagate = False

            class _Raising(logging.Formatter):
                def format(self, record):
                    raise ValueError(f"boom {record.getMessage()}")

            bad.handlers[0].setFormatter(_Raising())
            bad.error("secret=%s", SECRET)
            return httpx.Response(500, text="x")

        monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
        code, payload, err = run_cli(["derivatives.options.screener", "--delta-min", "0", "--limit", "1"], capsys)
        assert code == 1 and payload["code"] == "QUERY_ERROR"
        assert SECRET not in err and "Traceback" not in err and "u:p@" not in err and "k=" not in err
        assert "auth=*** url=https://h/x" in err  # URL userinfo/query stripped, key masked, no traceback
        # A formatter that raises: the fallback line is fixed text — nothing from the record (not even the
        # logger name, which is provider-controlled and may carry a credential) reaches stderr.
        assert "[log line could not be formatted]" in err and "boom" not in err
        assert "late auth=***" in err and "reconfigured auth=x auth=***" in err
        assert "ERROR brace auth=" in err and "stdout leak auth=***" in err  # brace style: no crash, redacted
        assert "Traceback" not in err and "boom" not in err
        assert cv  # module referenced
    finally:
        third.removeHandler(handler)
        for h in list(late.handlers):
            late.removeHandler(h)
        for h in list(logging.getLogger("third_party.stdout_bound").handlers):
            logging.getLogger("third_party.stdout_bound").removeHandler(h)


def test_unknown_command_and_env_credential_are_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F2/F3: unknown command names never echo input; the env-var key CV actually sends is redacted."""
    import httpx

    monkeypatch.setenv("CV_API_KEY", SECRET)

    async def fake_send(self, request, **kwargs):
        return httpx.Response(400, text=f"bad key {request.headers.get('authorization', '')}")

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    with pytest.raises(ParameterValidationError) as excinfo:
        api.fetch(f"nope_{SECRET}")
    assert SECRET not in str(excinfo.value)
    code, payload, err = run_cli(["derivatives.options.screener", "--delta-min", "0", "--limit", "1"], capsys)
    assert code == 1 and SECRET not in json.dumps(payload) and SECRET not in err
    # batch path
    code, payload, err = run_cli(
        [
            "batch",
            "--queries",
            json.dumps(
                [{"name": "s", "command": "derivatives.options.screener", "params": {"delta_min": 0, "limit": 1}}]
            ),
        ],
        capsys,
    )
    assert code == 0 and SECRET not in json.dumps(payload) and SECRET not in err
    # A JSON argument that fails with a plain ValueError (int over the digit limit) is a parameter error.
    code, payload, err = run_cli(["derivatives.options.screener", "--extra-filters", "[" + "9" * 5000 + "]"], capsys)
    assert code == 2 and payload["code"] == "PARAMETER_ERROR" and "Traceback" not in err
    # Non-object batch sub-queries go through the same error constructor (source/category present).
    code, payload, err = run_cli(["batch", "--queries", "[1]"], capsys)
    assert code == 0 and payload["errors"]["0"] == {
        "error": "query must be an object",
        "code": "PARAMETER_ERROR",
        "source": "cli",
        "category": "data",
    }


def test_no_traceback_on_query_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import openbb_finance.models.derivatives_options_chain as chain_mod

    class Reg:
        def get(self, name):
            return None

    monkeypatch.setattr(chain_mod, "build_default_registry", lambda: Reg())
    code, payload, err = run_cli(["derivatives.options.chain", "SPY"], capsys)
    assert code == 1 and payload["code"] == "QUERY_ERROR"
    assert "Traceback" not in err


# --------------------------------------------------------------------------- #
# batch
# --------------------------------------------------------------------------- #


def test_batch_runs_sub_queries_through_api_fetch(
    monkeypatch: pytest.MonkeyPatch, registry: FakeRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    real_fetch = api.fetch

    def spy(name, /, **params):
        calls.append(name)
        return real_fetch(name, **params)

    monkeypatch.setattr(api, "fetch", spy)  # the CLI resolves the same library module lazily
    code, payload, _ = run_cli(
        [
            "batch",
            "--queries",
            json.dumps(
                [
                    {
                        "name": "h",
                        "command": "equity.price.historical",
                        "params": {"symbol": "600519.XSHG", "limit": 2},
                    },
                    {
                        "name": "bad",
                        "command": "equity.price.historical",
                        "params": {"symbol": "600519.XSHG", "limit": 0},
                    },
                    {"name": "unknown", "command": "nope", "params": {}},
                ]
            ),
        ],
        capsys,
    )
    assert code == 0
    assert calls == ["equity.price.historical", "equity.price.historical"]
    assert len(payload["results"]["h"]["results"]) == 2
    assert payload["errors"]["bad"]["code"] == "PARAMETER_ERROR"
    assert "Unsupported batch command" in payload["errors"]["unknown"]["error"]


def test_unraisable_third_party_exception_is_a_redacted_warning_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """F47: a provider whose cache directory cannot be opened leaves a half-constructed cache object
    behind whose ``__del__`` raises. The interpreter's default "Exception ignored in" dump would put a
    traceback on stderr; the CLI reports it as one redacted WARNING through logging instead, the JSON
    envelope is intact and the static catalogue is returned with the econdb error."""
    import gc

    import aiohttp
    import openbb_econdb.utils.helpers as econdb_helpers

    header = (
        "short_ticker,iso,entity,frequency,currency,transformation,scale,source,description,"
        "first_date,last_date,last_insert_timestamp"
    )
    catalogue = (
        header
        + "\n"
        + "RGDPUS,US,United States,Q,USD,Level,Billions,BEA,Real GDP,2000-01-01,2025-01-01,2025-02-01 00:00:00\n"
    )

    async def request(self, method, url, **kwargs):
        from types import SimpleNamespace

        from aiohttp import ClientResponse, HttpVersion11, RequestInfo
        from aiohttp.helpers import TimerNoop
        from multidict import CIMultiDict, CIMultiDictProxy
        from yarl import URL

        target = URL(str(url))
        info = RequestInfo(target, method, CIMultiDictProxy(CIMultiDict()), target)
        response = ClientResponse(
            method,
            target,
            writer=None,
            continue100=None,
            timer=TimerNoop(),
            request_info=info,
            traces=[],
            loop=asyncio.get_running_loop(),
            session=None,
            stream_writer=SimpleNamespace(output_size=0),
        )
        response._headers = CIMultiDictProxy(CIMultiDict({"Content-Type": "text/plain"}))
        response._raw_headers = ((b"Content-Type", b"text/plain"),)
        response.status, response.reason, response.version = 200, "OK", HttpVersion11
        response._body = catalogue.encode()
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    not_a_dir = tmp_path / "cache-is-a-file"
    not_a_dir.touch()
    monkeypatch.setattr(econdb_helpers, "get_user_cache_directory", lambda: str(not_a_dir))
    code, payload, err = run_cli(["economy.available-indicators"], capsys)
    gc.collect()  # collect the half-constructed cache object now, while stderr is captured
    err += capsys.readouterr().err
    assert code == 0 and len(payload["results"]) >= 6
    assert [e["source"] for e in payload["_meta"]["source_errors"]] == ["econdb"]
    assert "Traceback" not in err and "Exception ignored" not in err
    assert "WARNING openbb_agent_cli.unraisable" in err and "SQLiteCache.__del__" in err


def test_batch_template_names_single_source() -> None:
    """The CLI's ``--template`` Literal and ``batch.TEMPLATES`` describe the same set (F30)."""
    import typing

    annotation = cli.batch.__annotations__["template"]
    # ``Literal[...] | None`` (or a string annotation under ``from __future__ import annotations``)
    annotation = typing.get_type_hints(cli.batch)["template"]
    literal_names = set(typing.get_args(typing.get_args(annotation)[0]))
    assert literal_names == set(batch_mod.TEMPLATES)


def test_batch_templates_build_queries_without_injected_limits() -> None:
    queries = batch_mod.build_template_queries(
        "equity-overview", {"symbol": "AAPL", "start_date": "2026-01-01", "end_date": "2026-01-31"}
    )
    assert [q["command"] for q in queries] == ["equity.price.quote", "equity.price.historical", "news.company"]
    assert all("__cli_limit__" not in q["params"] for q in queries)
    assert "limit" not in queries[1]["params"]  # not injected
    assert "news_limit" not in queries[2]["params"] and "limit" not in queries[2]["params"]
    queries = batch_mod.build_template_queries("equity-overview", {"symbol": "AAPL", "limit": 10, "news_limit": 3})
    assert queries[1]["params"]["limit"] == 10 and queries[2]["params"]["limit"] == 3
    market = batch_mod.build_template_queries("market-overview", {"region": "us", "limit": 5})
    assert market[1]["params"] == {"market": "america", "volume_min": 1, "limit": 5}
    index_detail = batch_mod.build_template_queries("index-detail", {"symbol": "000300.XSHG", "interval": "5m"})
    assert index_detail[1]["params"]["interval"] == "5m" and "limit" not in index_detail[1]["params"]


def test_batch_template_requires_symbol() -> None:
    with pytest.raises(ValueError, match="requires symbol"):
        batch_mod.build_template_queries("equity-overview", {})


def test_batch_template_runs_end_to_end_with_stdout_purity(
    registry: FakeRegistry, capsys: pytest.CaptureFixture[str]
) -> None:
    original = registry.sources["tdx"].fetch_price

    async def noisy(query):
        print("baostock login")
        return await original(query)

    registry.sources["tdx"].fetch_price = noisy
    registry.sources["tickflow"] = FakeSource(
        "tickflow",
        methods=("fetch_index_snapshots",),
        data=[{"symbol": "000300.XSHG", "name": "沪深300", "price": 1.0}],
    )
    code, payload, err = run_cli(["batch", "--template", "index-detail", "--symbol", "600519.XSHG"], capsys)
    assert code == 0
    # tickflow (index snapshots) is not in the fake registry -> skipped -> empty success for that sub-query.
    assert set(payload["results"]) == {"snapshot", "historical"}
    assert payload["results"]["snapshot"]["results"][0]["symbol"] == "000300.XSHG"
    assert len(payload["results"]["historical"]["results"]) == 5
    assert "baostock" not in capsys.readouterr().out


def test_batch_nested_batch_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    code, payload, _ = run_cli(
        ["batch", "--queries", json.dumps([{"name": "b", "command": "batch", "params": {}}])], capsys
    )
    assert code == 0 and "cannot be nested" in payload["errors"]["b"]["error"]


# --------------------------------------------------------------------------- #
# output helpers
# --------------------------------------------------------------------------- #


def test_redact_text_used_by_error_payload(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from openbb_finance import QueryError

    monkeypatch.chdir(tmp_path)
    (tmp_path / "openbb_finance.toml").write_text(f'[sources.tdx]\napi_key = "{SECRET}"\n', encoding="utf-8")
    exc = QueryError.from_source("x", f"boom https://h/p?token={SECRET} {SECRET}")
    payload = batch_mod.error_payload(exc)
    assert SECRET not in payload["error"] and payload["code"] == "QUERY_ERROR"
    assert "***" in payload["error"]
    assert redact_text("plain") == "plain"
