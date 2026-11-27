"""Dynamic signature generation for the CLI.

Each library command (from ``api.list_commands()``) becomes a ``cyclopts``
command whose parameters mirror the Fetcher's QueryParams fields (read from
the pydantic model, so the real typing is preserved) and whose help text comes
from ``api.describe(name)``. Type mapping (per the approved plan):

| QueryParams field type                 | CLI parameter type           |
| :------------------------------------- | :--------------------------- |
| scalar, ``Literal``, ``list[scalar]``  | native type                  |
| scalar ∪ list                          | ``list[str]``                |
| ``date``                               | ``str`` (pydantic validates) |
| ``list[dict]`` / ``dict``               | JSON string                  |

Help text shows the resolved default (``default_factory`` included). The
generated function binds the parsed arguments and calls ``api.fetch``.
"""

from __future__ import annotations

import inspect
import json
import typing
from datetime import date, datetime
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from cyclopts import Parameter
from pydantic.fields import FieldInfo

_SCALARS = (str, int, float, bool)
_LIST_ORIGINS = (list, typing.List)


def _is_optional(tp: Any) -> bool:
    return (get_origin(tp) in (Union, UnionType)) and type(None) in get_args(tp)


def _unwrap_optional(tp: Any) -> Any:
    args = [arg for arg in get_args(tp) if arg is not type(None)]
    return args[0] if len(args) == 1 else Union[tuple(args)]


def _is_dict_like(tp: Any) -> bool:
    if tp is dict or get_origin(tp) is dict or get_origin(tp) is typing.Dict:
        return True
    if get_origin(tp) in (Union, UnionType):
        return any(_is_dict_like(arg) for arg in get_args(tp) if arg is not type(None))
    return False


def cli_annotation(field_type: Any) -> tuple[Any, bool]:
    """Return ``(cli_type, is_json_string)`` for a QueryParams field annotation."""
    optional = _is_optional(field_type)
    inner = _unwrap_optional(field_type) if optional else field_type
    json_string = False

    origin = get_origin(inner)
    if inner in (date, datetime):
        mapped: Any = str
    elif inner in _SCALARS or origin is Literal or inner is Any:
        mapped = inner
    elif _is_dict_like(inner):
        mapped, json_string = str, True
    elif origin in (Union, UnionType):
        parts = list(get_args(inner))
        if any(_is_dict_like(p) for p in parts):
            mapped, json_string = str, True
        elif any(get_origin(p) in _LIST_ORIGINS for p in parts):
            # scalar ∪ list -> list[str]
            mapped = list[str]
        else:
            mapped = str
    elif origin in _LIST_ORIGINS:
        (item,) = get_args(inner) or (Any,)
        item_origin = get_origin(item)
        if _is_dict_like(item):
            mapped, json_string = str, True
        elif item in _SCALARS or item_origin is Literal or item is Any:
            mapped = list[item]  # type: ignore[valid-type]
        elif item_origin in (Union, UnionType):
            mapped = list[str]
        elif item in (date, datetime):
            mapped = list[str]
        else:
            mapped = list[str]
    else:
        mapped = str

    if optional:
        mapped = mapped | None
    return mapped, json_string


def _cli_default(field: FieldInfo) -> Any:
    if field.is_required():
        return inspect.Parameter.empty
    if field.default_factory is not None:
        try:
            value = field.default_factory()
        except Exception:  # noqa: BLE001
            value = None
    elif field.default is not None:
        value = field.default
    else:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [item.isoformat() if isinstance(item, (date, datetime)) else item for item in value]
    return value


def coerce_json(value: Any, *, json_string: bool) -> Any:
    """Parse a JSON-string CLI argument back into the library value.

    A malformed JSON string is reported as ``ParameterValidationError`` (the
    same class the library raises for bad parameters) so the CLI maps it to
    the redacted ``PARAMETER_ERROR`` envelope instead of a raw parse traceback.
    """
    if not json_string or value is None:
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError as exc:
            # JSONDecodeError carries msg/pos; a plain ValueError (e.g. int exceeding the digit limit) does not.
            from json import JSONDecodeError

            from openbb_finance.errors import ErrorDetail, ParameterValidationError

            if isinstance(exc, JSONDecodeError):
                message = f"invalid JSON argument: {exc.msg} at position {exc.pos}"
            else:
                message = f"invalid JSON argument: {type(exc).__name__} (value not echoed)"
            raise ParameterValidationError(ErrorDetail(source="cli", category="data", message=message)) from exc
    return value


def _kebab(name: str) -> str:
    return name.replace("_", "-")


def build_function(name: str, described: dict[str, Any], query_cls: type, *, run) -> tuple[Any, dict[str, bool]]:
    """Create the cyclopts command function for *name*.

    ``run(params: dict) -> Result`` executes the command; the returned mapping
    tells the caller which fields arrive as JSON strings.

    Parameters are emitted in two groups — required first, then optional — so
    the resulting ``inspect.Signature`` is always valid (Python forbids a
    non-default parameter after a defaulted one).
    """
    params_meta = {param["name"]: param for param in described["params"]}
    parameters: list[inspect.Parameter] = []
    json_fields: dict[str, bool] = {}
    annotations: dict[str, Any] = {}
    for required in (True, False):
        for field_name, field in query_cls.model_fields.items():
            if field_name.startswith("_") or field.is_required() is not required:
                continue
            cli_type, json_string = cli_annotation(field.annotation)
            json_fields[field_name] = json_string
            meta = params_meta.get(field_name, {})
            default = _cli_default(field)
            description = (field.description or meta.get("description") or field_name).strip()
            annotation = Annotated[cli_type, Parameter(name=f"--{_kebab(field_name)}", help=description)]  # type: ignore[valid-type]
            annotations[field_name] = annotation
            parameters.append(
                inspect.Parameter(
                    field_name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default, annotation=annotation
                )
            )
    signature = inspect.Signature(parameters)

    def _command(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        params = {key: coerce_json(value, json_string=json_fields[key]) for key, value in bound.arguments.items()}
        return run(params)

    _command.__signature__ = signature  # type: ignore[attr-defined]
    _command.__annotations__ = annotations
    _command.__name__ = name.replace(".", "_")
    _command.__qualname__ = _command.__name__
    _command.__doc__ = _help_text(name, described, query_cls)
    return _command, json_fields


def _help_text(name: str, described: dict[str, Any], query_cls: type) -> str:
    lines = [described.get("summary") or name]
    notes = described.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"Note: {note}" for note in notes)
    hints = described.get("conditional_requirements") or []
    if hints:
        lines.append("")
        lines.extend(hints)
    return "\n".join(lines)


__all__ = ["build_function", "cli_annotation", "coerce_json"]
