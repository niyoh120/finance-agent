"""Command registry: the ``@command`` decorator makes a Fetcher discoverable.

A concrete :class:`~openbb_core.provider.abstract.fetcher.Fetcher` subclass
carrying ``@command("equity.price.historical", "One-line summary")`` becomes a
library command. The decorator only records metadata on the class (and in a
module-level index); it deliberately does **not** create an intermediate
``Fetcher`` subclass, because OpenBB Core's ``Fetcher.__init_subclass__``
rejects metadata-only subclasses that define no extractor.

``openbb_finance`` imports every module under ``openbb_finance.models`` with
``pkgutil`` at import time, so a new model file registers itself
automatically. Duplicate command names raise at import time. A Fetcher without
the decorator is an internal extractor (for example the ConvexValue chain
fetcher used by the dashboard).
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any

from openbb_core.provider.abstract.fetcher import Fetcher

#: Attribute set on decorated Fetcher classes.
COMMAND_ATTR = "__finance_command__"


@dataclass(frozen=True)
class CommandSpec:
    """Metadata carried by a registered Fetcher."""

    name: str
    summary: str
    #: Result columns depend on the query (free SQL, user-chosen fields).
    dynamic_schema: bool = False
    #: Empty strings are meaningful values and must be preserved.
    keep_empty_strings: bool = False


def command(
    name: str,
    summary: str,
    *,
    dynamic_schema: bool = False,
    keep_empty_strings: bool = False,
) -> Any:
    """Class decorator registering a Fetcher as the library command *name*."""

    def decorate(cls: type) -> type:
        if not (isinstance(cls, type) and issubclass(cls, Fetcher)):
            raise TypeError(f"@command must decorate a Fetcher subclass, got {cls!r}")
        existing = getattr(cls, COMMAND_ATTR, None)
        if existing is not None:
            raise ValueError(f"{cls.__name__} is already registered as {existing.name!r}")
        setattr(
            cls,
            COMMAND_ATTR,
            CommandSpec(
                name=name, summary=summary, dynamic_schema=dynamic_schema, keep_empty_strings=keep_empty_strings
            ),
        )
        _register(cls)
        return cls

    return decorate


#: name -> Fetcher class, insertion ordered (import order = registration order).
_REGISTRY: dict[str, type[Fetcher]] = {}


def _register(cls: type[Fetcher]) -> None:
    spec: CommandSpec = getattr(cls, COMMAND_ATTR)
    holder = cls.__module__
    other = _REGISTRY.get(spec.name)
    if other is not None and other is not cls:
        raise ValueError(
            f"duplicate command name {spec.name!r}: {other.__module__}.{other.__name__} and {holder}.{cls.__name__}"
        )
    _REGISTRY[spec.name] = cls


def get_command(name: str) -> type[Fetcher]:
    """Return the Fetcher registered under *name*.

    An unknown name is a :class:`ParameterValidationError` (the request is
    rejected before any upstream call); ``ValueError`` stays for callers that
    pre-validate names through :func:`command_names`.
    """
    _ensure_models_loaded()
    try:
        return _REGISTRY[name]
    except KeyError:
        from openbb_finance.errors import ErrorDetail, ParameterValidationError
        from openbb_finance.redact import redact_text

        raise ParameterValidationError(
            ErrorDetail(source="openbb_finance", category="data", message=redact_text(f"unknown command: {name!r}"))
        ) from None


def command_names() -> list[str]:
    """All registered command names in registration order."""
    _ensure_models_loaded()
    return sorted(_REGISTRY)


def spec_of(fetcher: type[Fetcher]) -> CommandSpec:
    """CommandSpec of a registered Fetcher."""
    spec = getattr(fetcher, COMMAND_ATTR, None)
    if spec is None:
        raise ValueError(f"{fetcher.__name__} is not registered as a command")
    return spec


_MODELS_LOADED = False


def _ensure_models_loaded() -> None:
    """Import every module under ``openbb_finance.models`` exactly once."""
    global _MODELS_LOADED
    if _MODELS_LOADED:
        return
    _MODELS_LOADED = True
    import openbb_finance.models as models_pkg

    for module_info in pkgutil.iter_modules(models_pkg.__path__):
        if module_info.name.startswith("_"):
            continue
        importlib.import_module(f"openbb_finance.models.{module_info.name}")
