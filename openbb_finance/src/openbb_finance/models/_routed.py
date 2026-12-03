"""Shared fallback-loop helpers for routed (multi-source) commands.

The three per-source outcomes map onto the collector like this:

- the source has no ``fetch_*`` capability -> nothing recorded (skipped);
- the adapter raised -> ``record_error`` (request failed);
- the adapter returned records -> ``record_success``;
- the adapter returned ``[]`` -> ``record_empty`` (valid empty response).

A "primary wins" loop (first source with data) and a "merge" loop
(aggregator) both live here so every routed Fetcher reports identically.
``registry`` is injected through kwargs so tests can pass fakes.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from openbb_core.provider.utils.errors import EmptyDataError

from openbb_finance.collector import SourceCollector
from openbb_finance.registry import build_default_registry
from openbb_finance.sources.base import EmptyResponseError, SourceSkippedError


def _wants_collector(fetch: Callable[..., Any]) -> bool:
    """True when the adapter method declares a ``collector`` keyword (per-source state inside the adapter)."""
    try:
        params = inspect.signature(fetch).parameters
    except (TypeError, ValueError):
        return False
    return "collector" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def resolve_registry(kwargs: dict[str, Any]) -> Any:
    return kwargs.get("registry") or build_default_registry()


def collector_from(kwargs: dict[str, Any]) -> SourceCollector | None:
    collector = kwargs.get("collector")
    return collector if isinstance(collector, SourceCollector) else None


#: Routing mode for ``first_source_with_data``.
#:
#: - ``"fallback"``: every candidate failing is an empty success (errors in metadata);
#: - ``"single"``: the only capable source failing raises ``QueryError``.
SINGLE = "single"
FALLBACK = "fallback"


class _LastFailure:
    """Remembers the last request failure so single-source routes can re-raise it."""

    def __init__(self) -> None:
        self.source: str | None = None
        self.exc: BaseException | None = None


async def first_source_with_data(
    sources: list[Any],
    method: str,
    *args: Any,
    collector: SourceCollector | None = None,
    accept: Callable[[Any], bool] | None = None,
    mode: str = FALLBACK,
    wrap: Callable[[Any], Any] | None = None,
    winner: list[str] | None = None,
    **kwargs: Any,
) -> Any:
    """Return the first enabled source's non-empty result, else ``[]``.

    ``winner`` (a list) receives the name of the source whose result was returned, when one was.

    ``accept`` lets callers treat a non-empty payload as "no data" (for
    example an identifier-only quote row) and keep falling through. In
    ``mode="single"`` a failed request on the only capable source raises
    ``QueryError``; in ``mode="fallback"`` all failures yield an empty success
    with the errors recorded on the collector.
    """
    capable = [source for source in sources if getattr(source, method, None) is not None]
    last = _LastFailure()
    for source in capable:
        fetch = getattr(source, method)
        call_kwargs = (
            {**kwargs, "collector": collector} if collector is not None and _wants_collector(fetch) else kwargs
        )
        try:
            result = await fetch(*args, **call_kwargs)
            if wrap is not None:
                result = wrap(result)
        except SourceSkippedError:
            # No request was made (e.g. missing API key): nothing to record.
            continue
        except (EmptyResponseError, EmptyDataError):
            # The request succeeded; the upstream simply has no payload.
            if collector is not None:
                collector.record_empty(source.name)
            continue
        except Exception as exc:  # noqa: BLE001
            if collector is not None:
                collector.record_error(source.name, exc)
            last.source, last.exc = source.name, exc
            continue
        if collector is not None:
            (collector.record_success if result else collector.record_empty)(source.name)
        if result and (accept is None or accept(result)):
            if winner is not None:
                winner.append(source.name)
            return result
    if mode == SINGLE and last.exc is not None:
        from openbb_finance.errors import QueryError

        raise QueryError.from_exception(last.exc, source=last.source or "source") from last.exc
    return []
