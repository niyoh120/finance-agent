"""Unified execution boundary for every library command.

``api.fetch`` never calls ``Fetcher.fetch_data``: Core propagates all three
stages' exceptions unchanged, which makes it impossible to tell a parameter
error from an upstream failure. The executor below runs the same three stages
in the same order as Core, but classifies failures per stage:

1. ``transform_query`` — any exception becomes :class:`ParameterValidationError`;
2. extraction — async extractors are awaited, sync extractors run in a worker
   thread; ``EmptyDataError`` becomes an empty success;
3. ``transform_data`` — ``EmptyDataError`` becomes an empty success,
   ``AnnotatedResult`` is unwrapped into ``Result.metadata``, everything else
   is a :class:`QueryError`.

Library Fetchers receive the per-source ``collector`` kwarg; external provider
Fetchers (OECD / EconDB) receive **no** extra kwargs because they forward
unknown kwargs straight to their HTTP clients.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.utils.errors import EmptyDataError

from openbb_finance.collector import SourceCollector
from openbb_finance.errors import ErrorDetail, ParameterValidationError, QueryError
from openbb_finance.redact import describe_exception

logger = logging.getLogger(__name__)


@dataclass
class Result:
    """Successful command output: typed records plus serializable metadata."""

    records: list[Data]
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dicts(self) -> list[dict[str, Any]]:
        return [record.model_dump(mode="json") for record in self.records]

    def to_df(self):
        """Records as a pandas DataFrame (one column per record field)."""
        import pandas as pd

        return pd.DataFrame(self.to_dicts())


def _as_parameter_error(exc: BaseException, *, source: str) -> ParameterValidationError:
    """Wrap any stage-1 failure as a redacted parameter error."""
    detail = describe_exception(exc, source=source)
    return ParameterValidationError(
        ErrorDetail(source=detail.source, category="parameter", message=detail.message), cause=exc
    )


def _as_query_error(exc: BaseException, *, source: str) -> QueryError:
    detail = describe_exception(exc, source=source)
    return QueryError(detail, cause=exc)


def _is_empty_data(exc: BaseException) -> bool:
    return isinstance(exc, EmptyDataError) or type(exc).__name__ == "EmptyDataError"


async def _extract(
    fetcher: type[Fetcher], query: Any, credentials: dict[str, str] | None, kwargs: dict[str, Any]
) -> Any:
    """Run the extractor: await async ones, offload sync ones to a worker thread."""
    extract = fetcher.extract_data
    if inspect.iscoroutinefunction(extract):
        return await extract(query=query, credentials=credentials, **kwargs)
    return await asyncio.to_thread(extract, query=query, credentials=credentials, **kwargs)


async def _transform(fetcher: type[Fetcher], query: Any, data: Any, kwargs: dict[str, Any]) -> Any:
    transform = fetcher.transform_data
    if inspect.iscoroutinefunction(transform):
        return await transform(query=query, data=data, **kwargs)
    return transform(query=query, data=data, **kwargs)


def _normalize_records(raw: Any, data_type: type[Data] | None) -> list[Data]:
    """Coerce a transform result into ``list[Data]``.

    Provider Fetchers already return ``list[Data]``; dict rows are validated
    against the Fetcher's data type so the output contract stays ``list[Data]``.
    A malformed record is a query error (stage 3).
    """
    if raw is None:
        return []
    if isinstance(raw, Data):
        raw = [raw]
    if not isinstance(raw, list):
        raise TypeError(f"transform_data must return a list, got {type(raw).__name__}")
    if not raw or data_type is None:
        return list(raw)
    return [row if isinstance(row, Data) else data_type.model_validate(row) for row in raw]


async def run_fetcher(
    fetcher: type[Fetcher],
    params: dict[str, Any],
    *,
    credentials: dict[str, str] | None = None,
    source: str,
    collector: SourceCollector | None = None,
    extra_kwargs: dict[str, Any] | None = None,
) -> Result:
    """Execute *fetcher* through the three classified stages and return a :class:`Result`.

    ``source`` labels errors (the command name for top-level calls, the
    provider name for nested calls). ``collector`` is forwarded only when the
    caller passes ``extra_kwargs`` explicitly — nested provider Fetchers must
    not receive it (they forward unknown kwargs to the HTTP client).
    """
    # Stage 1 — parameter validation: every failure here is a parameter error. The one
    # exception is a nested ``ParameterValidationError`` (already classified) which propagates as-is.
    try:
        query = fetcher.transform_query(params=_contract_int_params(fetcher, dict(params)))
        _contract_window(fetcher, query)
    except ParameterValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _as_parameter_error(exc, source=source) from exc

    kwargs = dict(extra_kwargs or {})
    # Stage 2 — extraction.
    try:
        data = await _extract(fetcher, query, credentials, kwargs)
    except (ParameterValidationError, QueryError):
        raise
    except Exception as exc:  # noqa: BLE001
        if _is_empty_data(exc):
            return Result(records=[], metadata={})
        raise _as_query_error(exc, source=source) from exc

    # Stage 3 — transformation.
    try:
        transformed = await _transform(fetcher, query, data, kwargs)
    except (ParameterValidationError, QueryError):
        raise
    except Exception as exc:  # noqa: BLE001
        if _is_empty_data(exc):
            return Result(records=[], metadata={})
        raise _as_query_error(exc, source=source) from exc

    metadata: dict[str, Any] = {}
    if isinstance(transformed, AnnotatedResult):
        metadata = dict(transformed.metadata or {})
        transformed = transformed.result
    try:
        records = _normalize_records(transformed, _data_type(fetcher))
    except Exception as exc:  # noqa: BLE001 — malformed records
        raise _as_query_error(exc, source=source) from exc
    # A fetcher that recorded a failed / partial source on the collector but returned rows (a later
    # page failed, malformed rows were dropped) keeps those rows: the recorded errors surface as
    # ``source_errors`` so the hole is reported with the result (the plan's partial-result rule).
    metadata = attach_collector_metadata(metadata, collector)
    return Result(records=records, metadata=metadata)


def _contract_int_params(fetcher: type[Fetcher], params: dict[str, Any]) -> dict[str, Any]:
    """The integer-parameter contract, applied on the raw params before pydantic coerces them: every
    ``int`` field of the command's QueryParams (``limit``, ``offset``, ``page``, ``year``, ``quarter``)
    must be a real ``int`` as given — ``True``, ``5.0`` and ``"5"`` are parameter errors on every entry
    point alike, before any upstream request."""
    for name, info in fetcher.query_params_type.model_fields.items():
        if name not in params or params[name] is None:
            continue
        annotation = info.annotation
        args = getattr(annotation, "__args__", ()) or (annotation,)
        if not (any(a is int for a in args) or annotation is int):
            continue
        value = params[name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer, got {value!r}")
    return params


def _contract_window(fetcher: type[Fetcher], query: Any) -> None:
    """The date-window contract a command *declares* (``window_rule``), applied to the **parsed**
    query — dates are ``date`` objects here whatever the caller passed (a midnight ``datetime``,
    ``"2025-12-31"``), so the comparison never sees mixed types. The rule follows the command's own
    semantics: a series refuses a reversed pair, an end too early for its look-back and a future-only
    start; a day calendar refuses only a reversed pair. A command without a rule is not judged."""
    rule = getattr(fetcher.query_params_type, "window_rule", None)
    if rule is None:
        return
    start = getattr(query, "start_date", None)
    end = getattr(query, "end_date", None)
    if rule["kind"] == "series":
        from openbb_finance.models._fmp import resolve_series_window
        from openbb_finance.models._windows import utc_today

        resolve_series_window(start, end, today=utc_today(), lookback=rule["lookback"])
    elif rule["kind"] == "day" and start is not None and end is not None and start > end:
        raise ValueError("start_date is after end_date")


def _data_type(fetcher: type[Fetcher]) -> type[Data] | None:
    try:
        return fetcher.data_type  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return None


def attach_collector_metadata(metadata: dict[str, Any], collector: SourceCollector | None) -> dict[str, Any]:
    """Add ``source_errors`` when the collector recorded any failed request."""
    if collector is None:
        return metadata
    merged = dict(metadata)
    errors = collector.source_errors
    if errors:
        merged["source_errors"] = errors
    return merged


# --------------------------------------------------------------------------- #
# Provider Fetcher bridge (OECD / EconDB)
# --------------------------------------------------------------------------- #


def provider_params(fetcher: type[Fetcher], params: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None``-valued optional params so provider defaults apply.

    Required fields (no default) are kept even when ``None`` so the provider's
    own validation reports them.
    """
    query_cls = fetcher.query_params_type
    kept: dict[str, Any] = {}
    for key, value in params.items():
        field_info = query_cls.model_fields.get(key)
        if field_info is None:
            kept[key] = value
            continue
        if value is None and not field_info.is_required():
            continue
        kept[key] = value
    return kept


async def run_provider_fetcher(
    fetcher: type[Fetcher],
    params: dict[str, Any],
    *,
    credentials: dict[str, str] | None,
    source: str,
    collector: SourceCollector | None = None,
    is_valid_empty: Callable[[QueryError], bool] | None = None,
) -> Result:
    """Run an external provider Fetcher through the same classified executor.

    No extra kwargs reach the provider (it would forward them to its HTTP
    client). Parameter errors raised by the provider's ``transform_query``
    propagate as parameter errors; a failed extraction is recorded on the
    collector (once) and raised as a query error. ``is_valid_empty`` lets the
    caller classify provider-specific "no observations" failures as a valid
    empty response (recorded as empty, still raised for the caller to handle).
    """
    try:
        return await run_fetcher(fetcher, provider_params(fetcher, params), credentials=credentials, source=source)
    except ParameterValidationError:
        raise  # validation happens before any request: nothing to record
    except QueryError as exc:
        if collector is not None:
            if is_valid_empty is not None and is_valid_empty(exc):
                collector.record_empty(source)
            else:
                collector.record_error(source, exc.__cause__ or exc)
        raise


# --------------------------------------------------------------------------- #
# Background event loop for the synchronous ``api.fetch``
# --------------------------------------------------------------------------- #


class _BackgroundLoop:
    """A resident event loop thread so per-loop cached clients are reused."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and not self._loop.is_closed():
                return self._loop
            loop = asyncio.new_event_loop()
            thread = threading.Thread(target=loop.run_forever, name="openbb-finance-loop", daemon=True)
            thread.start()
            self._loop = loop
            self._thread = thread
            return loop

    def run(self, coro):
        """Run *coro* on the resident loop from sync code (never the running loop)."""
        loop = self.loop()
        return asyncio.run_coroutine_threadsafe(coro, loop).result()


_background_loop = _BackgroundLoop()


def run_sync(coro):
    """Execute *coro* on the background loop and block for the result.

    Safe to call from a thread that already runs an event loop: the coroutine
    runs on its own loop, so the caller's loop is never blocked or re-entered.
    """
    return _background_loop.run(coro)
