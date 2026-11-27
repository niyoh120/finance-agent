"""Batch query templating and execution for the agent CLI.

Turns a template name (or a raw JSON query list) into a list of
``{name, command, params}`` queries and runs each through ``api.fetch``,
collecting per-query envelopes and errors. Successful sub-queries are wrapped
individually by :mod:`openbb_agent_cli.output`; errors carry the same
redacted ``{error, code}`` shape as single commands. No default limits are
injected per command: params go to the library verbatim.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from .output import build_success_envelope

#: Template names accepted by ``batch --template``.
TEMPLATES: tuple[str, ...] = ("equity-overview", "market-overview", "macro-overview", "index-detail")


def _library():
    """The ``openbb_finance`` API module, imported lazily (after the CLI output boundary is installed)."""
    from openbb_finance import api

    return SimpleNamespace(api=api)


def error_payload(exc: BaseException) -> dict[str, str]:
    """Redacted ``{error, code, source?, category?}`` payload for any exception.

    ``FinanceError`` keeps its ``ErrorDetail`` (source/category/message); other
    exceptions are summarized through :func:`describe_exception` so raw
    ``str(exc)`` text (which may embed URLs or credentials) never reaches the
    envelope unredacted.
    """
    from openbb_finance.errors import FinanceError, ParameterValidationError
    from openbb_finance.redact import describe_exception

    if isinstance(exc, FinanceError):
        payload = {
            "error": exc.detail.message,
            "code": "PARAMETER_ERROR" if isinstance(exc, ParameterValidationError) else "QUERY_ERROR",
        }
        if exc.detail.source:
            payload["source"] = exc.detail.source
        if exc.detail.category:
            payload["category"] = exc.detail.category
        return payload
    detail = describe_exception(exc, source="cli")
    payload = {"error": detail.message, "code": "CLI_ERROR", "source": detail.source, "category": detail.category}
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        payload["code"] = "PARAMETER_ERROR"
    return payload


def _historical_params(params: dict[str, Any]) -> dict[str, Any]:
    """Shared historical sub-query params; interval only rides along when set."""
    historical: dict[str, Any] = {
        "symbol": params.get("symbol"),
        "start_date": params.get("start_date"),
        "end_date": params.get("end_date"),
    }
    limit = params.get("limit")
    if limit is not None:
        historical["limit"] = limit
    interval = params.get("interval")
    if interval:
        historical["interval"] = interval
    return historical


def build_template_queries(template: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    symbol = params.get("symbol")
    region = params.get("region", "cn")
    country = params.get("country", "china")
    start_date = params.get("start_date")
    end_date = params.get("end_date")

    if template == "equity-overview":
        if not symbol:
            raise ValueError("template equity-overview requires symbol")
        return [
            {"name": "quote", "command": "equity.price.quote", "params": {"symbol": symbol}},
            {"name": "historical", "command": "equity.price.historical", "params": _historical_params(params)},
            {
                "name": "news",
                "command": "news.company",
                "params": _with_optional(
                    {"symbol": symbol}, start_date=start_date, end_date=end_date, limit=params.get("news_limit")
                ),
            },
        ]

    if template == "market-overview":
        market_by_region = {"cn": "china", "us": "america", "hk": "hongkong"}
        return [
            {"name": "indices", "command": "index.snapshots", "params": {"region": region}},
            {
                "name": "movers",
                "command": "equity.screener",
                "params": _with_optional(
                    {"market": market_by_region.get(region, region), "volume_min": 1}, limit=params.get("limit")
                ),
            },
            {
                "name": "news",
                "command": "news.world",
                "params": _with_optional({}, start_date=start_date, end_date=end_date, limit=params.get("news_limit")),
            },
        ]

    if template == "macro-overview":
        return [
            {
                "name": "gdp",
                "command": "economy.gdp.nominal",
                "params": _with_optional({"country": country}, start_date=start_date, end_date=end_date),
            },
            {
                "name": "cpi",
                "command": "economy.cpi",
                "params": _with_optional(
                    {"country": country, "transform": "yoy"}, start_date=start_date, end_date=end_date
                ),
            },
            {
                "name": "pmi",
                "command": "economy.indicators",
                "params": _with_optional(
                    {"symbol": "PMI", "country": country}, start_date=start_date, end_date=end_date
                ),
            },
            {
                "name": "calendar",
                "command": "economy.calendar",
                "params": _with_optional({}, start_date=start_date, end_date=end_date),
            },
        ]

    if template == "index-detail":
        if not symbol:
            raise ValueError("template index-detail requires symbol")
        return [
            {"name": "snapshot", "command": "index.snapshots", "params": {"region": region, "symbol": [symbol]}},
            {"name": "historical", "command": "index.price.historical", "params": _historical_params(params)},
        ]

    raise ValueError(f"Unknown batch template: {template}")


def _with_optional(base: dict[str, Any], **optional: Any) -> dict[str, Any]:
    return {**base, **{key: value for key, value in optional.items() if value is not None}}


def parse_batch_queries(
    queries: str | None, template: str | None, template_params: dict[str, Any]
) -> list[dict[str, Any]]:
    if template:
        return build_template_queries(template, template_params)
    if queries is None:
        raise ValueError("Either queries or template is required")

    parsed = json.loads(queries)
    if not isinstance(parsed, list):
        raise ValueError("queries must be a JSON array")
    return parsed


def execute_batch_query(index: int, query: dict[str, Any]) -> tuple[str, dict[str, Any] | None, dict[str, str] | None]:
    """Run one batch entry; returns ``(name, envelope, error)``."""
    name = str(query.get("name") or index)
    command = query.get("command")
    params = query.get("params", {})

    try:
        if not isinstance(command, str):
            raise ValueError("query command must be a string")
        if not isinstance(params, dict):
            raise ValueError("query params must be an object")
        if command == "batch":
            raise ValueError("batch cannot be nested")
        api = _library().api
        if command not in {item["name"] for item in api.list_commands()}:
            raise ValueError(f"Unsupported batch command: {command}")
        result = api.fetch(command, **params)
    except Exception as exc:  # noqa: BLE001 — isolated per query; FinanceError keeps its ErrorDetail
        return name, None, error_payload(exc)

    described = _library().api.describe(command)
    envelope = build_success_envelope(
        result.to_dicts(),
        described_fields=None if described["dynamic_schema"] else described["fields"],
        meta=result.metadata or None,
        keep_empty_strings=described["keep_empty_strings"],
    )
    return name, envelope, None


def run_batch_queries(queries: list[dict[str, Any]], max_workers: int = 1) -> dict[str, Any]:
    """Run queries sequentially (``max_workers`` accepted for compatibility)."""
    del max_workers
    results: dict[str, Any] = {}
    errors: dict[str, dict[str, str]] = {}
    for index, query in enumerate(queries):
        if not isinstance(query, dict):
            errors[str(index)] = error_payload(ValueError("query must be an object"))
            continue
        name, envelope, error = execute_batch_query(index, query)
        if error is not None:
            errors[name] = error
        else:
            results[name] = envelope
    return {"results": results, "errors": errors}
