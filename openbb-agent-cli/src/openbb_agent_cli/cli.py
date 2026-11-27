"""Agent-friendly JSON CLI for the openbb-finance command library.

A thin wrapper: every library command (``api.list_commands()``) becomes a
``cyclopts`` command with a signature generated from the Fetcher's
QueryParams, and execution always goes through ``api.fetch``. Adding a
Fetcher with ``@command`` therefore adds a CLI command with no change here.

Output protocol: one JSON document on stdout per invocation.
``{"results", "_schema"?, "_meta"?}`` on success; ``{"error", "code"}`` on
failure. Exit codes: ``0`` success, ``1`` query failure (``QUERY_ERROR`` /
``EMPTY`` is a success), ``2`` parameter validation error (``PARAMETER_ERROR``
/ ``CLI_ERROR``), ``130`` interrupted. stderr carries only redacted logs.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

from cyclopts import App
from cyclopts.exceptions import CycloptsError

from openbb_agent_cli import __version__
from openbb_agent_cli.batch import (
    TEMPLATES,
    error_payload,
    parse_batch_queries,
    run_batch_queries,
)
from openbb_agent_cli.output import build_success_envelope
from openbb_agent_cli.runtime import capture_stdout, emit, install_logging
from openbb_agent_cli.signature import build_function

# ``openbb_finance`` is imported *after* ``install_logging()`` (see ``_library``): the
# library and the provider packages emit import-time warnings that must go through
# the redacting handler rather than straight to stderr.
_library = None


def _lib():
    """Import the library lazily, once, after the output boundary is in place."""
    global _library
    if _library is None:
        install_logging()
        from openbb_finance.commands import get_command
        from openbb_finance.errors import FinanceError, ParameterValidationError, QueryError

        from openbb_finance import api

        _library = SimpleNamespace(
            api=api,
            get_command=get_command,
            FinanceError=FinanceError,
            QueryError=QueryError,
            ParameterValidationError=ParameterValidationError,
        )
    return _library


EXIT_OK = 0
EXIT_QUERY_ERROR = 1
EXIT_PARAMETER_ERROR = 2
EXIT_CLI_ERROR = 2
EXIT_INTERRUPTED = 130

app = App(
    name="openbb-agent-cli",
    version=__version__,
    help="Agent-friendly JSON CLI for openbb-finance. Run `openbb-agent-cli <command> --help` for parameters.",
)


def _envelope(command: str, result) -> dict[str, Any]:
    described = _lib().api.describe(command)
    return build_success_envelope(
        result.to_dicts(),
        described_fields=None if described["dynamic_schema"] else described["fields"],
        meta=result.metadata or None,
        keep_empty_strings=described["keep_empty_strings"],
    )


def _exit_code(exc: BaseException) -> int:
    lib = _lib()
    if isinstance(exc, (lib.ParameterValidationError, CycloptsError)):
        return EXIT_PARAMETER_ERROR
    return EXIT_QUERY_ERROR


def _run_command(command: str, params: dict[str, Any]) -> None:
    try:
        with capture_stdout():
            result = _lib().api.fetch(command, **params)
        emit(_envelope(command, result))
    except _lib().FinanceError as exc:
        emit(error_payload(exc))
        raise SystemExit(_exit_code(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — CLI boundary: redacted payload, no traceback
        emit(error_payload(exc))
        raise SystemExit(_exit_code(exc)) from exc


def _register_commands() -> None:
    lib = _lib()
    for entry in lib.api.list_commands():
        name = entry["name"]
        described = lib.api.describe(name)
        query_cls = lib.get_command(name).query_params_type  # type: ignore[attr-defined]
        function, _json_fields = build_function(
            name, described, query_cls, run=lambda params, n=name: _run_command(n, params)
        )
        app.command(function, name=name)


_register_commands()


@app.command(name="batch")
def batch(
    queries: str | None = None,
    template: Literal[TEMPLATES] | None = None,  # single source: batch.TEMPLATES
    symbol: str | None = None,
    region: Literal["cn", "us", "hk"] = "cn",
    country: str = "china",
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int | None = None,
    news_limit: int | None = None,
    interval: str | None = None,
    max_workers: int = 1,
) -> None:
    """Run multiple finance queries in one JSON response.

    Each sub-query runs through the same library entry point as the single
    commands (no per-command default limits are injected). Templates:
    equity-overview (quote, historical, news), market-overview (index
    snapshots, movers, world news), macro-overview (GDP, CPI, PMI, calendar),
    index-detail (snapshot, historical). ``interval`` only feeds the
    historical sub-queries; ``limit``/``news_limit`` pass through to the
    sub-queries when set.
    """
    try:
        parsed = parse_batch_queries(
            queries,
            template,
            {
                "symbol": symbol,
                "region": region,
                "country": country,
                "start_date": start_date,
                "end_date": end_date,
                "limit": limit,
                "news_limit": news_limit,
                "interval": interval,
            },
        )
        with capture_stdout():
            payload = run_batch_queries(parsed, max_workers)
        emit(payload)
    except CycloptsError:
        raise
    except Exception as exc:  # noqa: BLE001
        emit(error_payload(exc))
        raise SystemExit(EXIT_PARAMETER_ERROR if isinstance(exc, (ValueError,)) else EXIT_QUERY_ERROR) from exc


def main(argv: list[str] | None = None) -> None:
    """Run the CLI."""
    install_logging()
    try:
        app(argv, exit_on_error=False, print_error=False)
    except CycloptsError as exc:
        # Cyclopts' own message may echo the offending argument value verbatim;
        # only the redacted summary reaches the envelope.
        emit(error_payload(exc))
        raise SystemExit(EXIT_CLI_ERROR) from exc
    except _lib().FinanceError as exc:
        # Raised while binding arguments (e.g. malformed JSON) before the
        # command body ran; same envelope and exit codes as inside a command.
        emit(error_payload(exc))
        raise SystemExit(_exit_code(exc)) from exc
    except KeyboardInterrupt:
        emit({"error": "Interrupted", "code": "INTERRUPTED"})
        raise SystemExit(EXIT_INTERRUPTED) from None
    except Exception as exc:  # noqa: BLE001 — CLI boundary: redacted payload, no traceback
        emit(error_payload(exc))
        raise SystemExit(EXIT_QUERY_ERROR) from exc


if __name__ == "__main__":
    main()
