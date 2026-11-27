"""Per-source outcome collector.

Every public command's extraction path reports each source attempt to a
:class:`SourceCollector` so the caller can tell three states apart:

- **skipped before request** (source disabled, missing capability, invalid
  arguments for this source): nothing is recorded;
- **valid empty response**: recorded as ``empty`` (a success);
- **request failed**: recorded with a redacted :class:`ErrorDetail`.

The collector is passed as the ``collector`` kwarg to library Fetchers, which
forward it to adapters. Adapters record at the point where the request is made
and the exception is caught, because a Fetcher looking only at the return
value cannot distinguish an empty response from a swallowed failure.
Dashboard code calls Fetchers without a collector and keeps the existing
return conventions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openbb_core.provider.utils.errors import EmptyDataError

from openbb_finance.errors import ErrorDetail
from openbb_finance.redact import describe_exception
from openbb_finance.sources.base import EmptyResponseError, SourceSkippedError

#: Status recorded for a source that answered with a valid empty payload.
STATUS_EMPTY = "empty"
#: Status recorded for a source whose request failed.
STATUS_ERROR = "error"


@dataclass
class SourceCollector:
    """Collects per-source outcomes for one command execution."""

    #: Sources that answered successfully (with or without records).
    succeeded: list[str] = field(default_factory=list)
    #: Sources that answered with a valid empty payload.
    empty: list[str] = field(default_factory=list)
    #: Sources whose request failed, in attempt order.
    errors: list[ErrorDetail] = field(default_factory=list)
    #: The exception behind ``errors[-1]`` (identity check for de-duplication; not serialized).
    _last_exc: BaseException | None = field(default=None, repr=False, compare=False)

    def record_success(self, source: str) -> None:
        self.succeeded.append(source)

    def record_empty(self, source: str) -> None:
        self.empty.append(source)

    def record_error(self, source: str, exc: BaseException) -> ErrorDetail | None:
        """Record a failed request on *source*.

        Centralizes the plan's per-source semantics so every routed Fetcher
        behaves identically, whichever ``except`` clause it uses:

        - :class:`SourceSkippedError` (no request was made, e.g. missing API
          key) -> nothing recorded;
        - ``EmptyDataError`` / :class:`EmptyResponseError` (valid empty
          payload) -> recorded as empty;
        - anything else -> recorded as a failed request.

        Adapters that record per-request failures internally (e.g. AKShare's
        futures search) re-raise the last failure so routing can fall through;
        that re-raise must not produce a duplicate entry.
        """
        if isinstance(exc, SourceSkippedError):
            return None
        if isinstance(exc, (EmptyResponseError, EmptyDataError)) or type(exc).__name__ == "EmptyDataError":
            self.record_empty(source)
            return None
        if self.errors and self.errors[-1].source == source and self._last_exc is exc:
            return self.errors[-1]
        detail = describe_exception(exc, source=source)
        self.errors.append(detail)
        self._last_exc = exc
        return detail

    @property
    def source_errors(self) -> list[dict[str, Any]]:
        """Serializable ``metadata.source_errors`` list."""
        return [detail.as_dict() for detail in self.errors]
