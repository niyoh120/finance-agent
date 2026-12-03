"""Schema introspection for ``api.describe``.

Everything here derives from the Fetcher's pydantic QueryParams / Data models,
so ``describe`` stays a pure function of the registered Fetchers. Defaults
resolve ``default_factory`` to actual values, required fields carry a
``required`` flag, and conditional requirements (validators that depend on
other fields) are described in the field description text.
"""

from __future__ import annotations

import types
import typing
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

_SIMPLE_NAMES: dict[type, str] = {
    str: "str",
    int: "int",
    float: "float",
    bool: "bool",
    date: "date",
    datetime: "datetime",
}


def type_name(annotation: Any) -> str:
    """Human-readable, stable rendering of a field annotation.

    ``Annotated[T, ...]`` (OpenBB's ``ForceInt``, ``NonNegativeFloat``...) renders as its inner type ``T``:
    the validator metadata is not a type for the caller.
    """
    if annotation is None or annotation is type(None):
        return "null"
    if typing.get_origin(annotation) is typing.Annotated:
        args = typing.get_args(annotation)
        return type_name(args[0]) if args else "any"
    origin = typing.get_origin(annotation)
    if origin is typing.Literal:
        return " | ".join(repr(arg) for arg in typing.get_args(annotation))
    if origin in (typing.Union, types.UnionType):
        parts = [type_name(arg) for arg in typing.get_args(annotation) if arg is not type(None)]
        return " | ".join(parts) if parts else "null"
    if origin in (list, typing.List, set, frozenset, tuple):
        args = typing.get_args(annotation)
        inner = type_name(args[0]) if args else "any"
        return f"list[{inner}]" if origin is not tuple else f"tuple[{inner}, ...]"
    if origin is dict or origin is typing.Dict:
        return "dict"
    if isinstance(annotation, type) and annotation in _SIMPLE_NAMES:
        return _SIMPLE_NAMES[annotation]
    if isinstance(annotation, type) and annotation.__name__ == "NonNegativeInt":
        return "int"
    name = getattr(annotation, "__name__", None)
    if name:
        if name in {"NonNegativeInt", "PositiveInt"}:
            return "int"
        return name
    return str(annotation).replace("typing.", "")


def _default_value(field: FieldInfo) -> Any:
    if field.default_factory is not None:
        try:
            return field.default_factory()
        except Exception:  # noqa: BLE001
            return None
    if field.default is PydanticUndefined:
        return None
    return field.default


def _serialize_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [_serialize_default(item) for item in value]
    return value


def _choices(annotation: Any) -> list[str] | None:
    if typing.get_origin(annotation) is typing.Literal:
        return [str(arg) for arg in typing.get_args(annotation)]
    return None


def _is_optional(field: FieldInfo) -> bool:
    if not field.is_required():
        return True
    args = typing.get_args(field.annotation)
    return type(None) in args


def describe_model(model: type[BaseModel]) -> list[dict[str, Any]]:
    """Describe every field of a pydantic model in declaration order."""
    fields_out: list[dict[str, Any]] = []
    for name, field in model.model_fields.items():
        description = (field.description or "").strip()
        entry: dict[str, Any] = {
            "name": name,
            "type": type_name(field.annotation),
            "required": field.is_required(),
            "description": description or name,
        }
        choices = _choices(field.annotation)
        if choices:
            entry["choices"] = choices
        if not field.is_required():
            default = _default_value(field)
            if _is_optional(field) and default is None:
                entry["default"] = None
            else:
                entry["default"] = _serialize_default(default)
        json_extra = getattr(model, "__json_schema_extra__", {}).get(name)
        if isinstance(json_extra, dict):
            extra_choices = json_extra.get("choices")
            if extra_choices and "choices" not in entry:
                entry["choices"] = [str(item) for item in extra_choices]
        fields_out.append(entry)
    return fields_out
