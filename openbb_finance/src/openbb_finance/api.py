"""Public library API: ``list_commands`` / ``describe`` / ``fetch`` / ``afetch``.

Everything an AI-written program needs to call ``openbb_finance`` goes
through this module. Commands are the Fetchers registered with
``@command``; their parameter schemas and result fields come from the
Fetcher's pydantic models, so ``describe`` is always in sync with the code.

Execution is the single boundary in :mod:`openbb_finance.executor`:
stage-1 failures raise :class:`ParameterValidationError`, later failures raise
:class:`QueryError`, empty results are successes. Per-source request failures
land in ``Result.metadata["source_errors"]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from pydantic import BaseModel

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import CommandSpec, command_names, get_command, spec_of
from openbb_finance.errors import ErrorDetail, ParameterValidationError, QueryError
from openbb_finance.executor import (
    Result,
    attach_collector_metadata,
    run_fetcher,
    run_provider_fetcher,
    run_sync,
)
from openbb_finance.models._paging import command_scope, reset_cv_scope
from openbb_finance.redact import redact_any
from openbb_finance.schema import describe_model

#: ``reference(fetcher) -> dict | None``: adds a reference catalogue to ``describe``.
ReferenceHook = Callable[[type[Fetcher]], dict[str, Any] | None]
REFERENCE_HOOKS: dict[str, ReferenceHook] = {}

#: Free-text notes surfaced through ``describe`` (known boundaries, upstream page sizes).
COMMAND_NOTES: dict[str, list[str]] = {}

#: ``{command: {field: hint}}`` for validator-enforced requirements that depend on other fields.
CONDITIONAL_REQUIREMENTS: dict[str, dict[str, str]] = {}


def register_reference(name: str, hook: ReferenceHook) -> None:
    """Register a ``describe`` reference catalogue builder for command *name*."""
    REFERENCE_HOOKS[name] = hook


def list_commands() -> list[dict[str, Any]]:
    """Every registered command with its summary and flags, in registration order."""
    out: list[dict[str, Any]] = []
    for name in command_names():
        spec = spec_of(get_command(name))
        out.append(
            {
                "name": spec.name,
                "summary": spec.summary,
                "dynamic_schema": spec.dynamic_schema,
                "keep_empty_strings": spec.keep_empty_strings,
            }
        )
    return out


def describe(name: str) -> dict[str, Any]:
    """Full description of command *name*: parameters, result fields, notes and references."""
    fetcher = get_command(name)
    spec: CommandSpec = spec_of(fetcher)
    query_cls: type[BaseModel] = fetcher.query_params_type
    data_cls = fetcher.data_type
    params = describe_model(query_cls)
    conditional = {
        field: hint for field, hint in CONDITIONAL_REQUIREMENTS.get(name, {}).items() if field in query_cls.model_fields
    }
    for param in params:
        hint = conditional.get(param["name"])
        if hint:
            param["description"] = f"{param['description']} {hint}".strip()
            # A validator-enforced requirement is a requirement for callers, even when the
            # field type is Optional (e.g. so the dashboard's `symbol` + `date` style stays valid).
            if hint.startswith("Required"):
                param["required"] = True
    out: dict[str, Any] = {
        "name": spec.name,
        "summary": spec.summary,
        "params": params,
        "fields": describe_model(data_cls) if data_cls is not None else [],
        "dynamic_schema": spec.dynamic_schema,
        "keep_empty_strings": spec.keep_empty_strings,
    }
    if conditional:
        out["conditional_requirements"] = [f"{field}: {hint}" for field, hint in conditional.items()]
    notes = COMMAND_NOTES.get(name)
    if notes:
        out["notes"] = list(notes)
    hook = REFERENCE_HOOKS.get(name)
    if hook is not None:
        reference = hook(fetcher)
        if reference:
            out["reference"] = reference
    return out


async def afetch(name: str, /, **params: Any) -> Result:
    """Execute command *name* and return a :class:`Result`.

    Raises :class:`ParameterValidationError` before any upstream request when
    the parameters are rejected, and :class:`QueryError` for upstream or
    record failures. Empty results are successes with ``records == []``.
    """
    fetcher = get_command(name)
    collector = SourceCollector()
    # The business entry owns the command's shared budget + stop flag: every CV request of this
    # invocation — retries, segments and sibling branches — is bounded by it and stops with it.
    with command_scope(need=None):
        try:
            result = await run_fetcher(
                fetcher,
                params,
                credentials=None,
                source=name,
                collector=collector,
                extra_kwargs={"collector": collector},
            )
        finally:
            reset_cv_scope()  # clear anything a legacy command installed inside the outer scope
    result.metadata = attach_collector_metadata(result.metadata, collector)
    result.metadata = redact_any(result.metadata)
    return result


def fetch(name: str, /, **params: Any) -> Result:
    """Synchronous wrapper of :func:`afetch` running on the resident background loop."""
    return run_sync(afetch(name, **params))


__all__ = [
    "COMMAND_NOTES",
    "CONDITIONAL_REQUIREMENTS",
    "Data",
    "ErrorDetail",
    "ParameterValidationError",
    "QueryError",
    "Result",
    "SourceCollector",
    "afetch",
    "describe",
    "fetch",
    "get_command",
    "list_commands",
    "register_reference",
    "run_provider_fetcher",
]
