"""Public error model for ``openbb_finance``.

Two exception classes cover every failure a caller can observe:

- :class:`ParameterValidationError` — the request was rejected before any
  upstream request was made (stage 1: ``transform_query`` / QueryParams
  validation, including nested provider Fetchers whose ``transform_query``
  rejects the request).
- :class:`QueryError` — everything that goes wrong afterwards (stage 2
  extraction failures, upstream HTTP errors, record validation in stage 3).

``EmptyDataError`` and "no records" are **successes** with empty records, so
they never surface as exceptions. Both classes expose only a sanitized
``{source, category, message}`` payload through ``str()``; the original
exception is attached as ``__cause__`` for local debugging.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ErrorDetail:
    """Serializable, redacted description of one failure."""

    source: str
    category: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"source": self.source, "category": self.category, "message": self.message}


def _format(detail: ErrorDetail) -> str:
    return f"[{detail.source}] {detail.category}: {detail.message}"


class FinanceError(Exception):
    """Base class for both public error types."""

    detail: ErrorDetail

    def __init__(self, detail: ErrorDetail, *, cause: BaseException | None = None) -> None:
        self.detail = detail
        super().__init__(_format(detail))
        if cause is not None:
            self.__cause__ = cause

    @classmethod
    def from_source(cls, source: str, message: str) -> FinanceError:
        """Build an error from a plain message (redacted) attributed to *source*."""
        from openbb_finance.redact import redact_text

        return cls(ErrorDetail(source=source, category="upstream", message=redact_text(message)))

    @classmethod
    def from_exception(cls, exc: BaseException, *, source: str) -> FinanceError:
        """Build an error from an exception (redacted) attributed to *source*."""
        from openbb_finance.redact import describe_exception

        return cls(describe_exception(exc, source=source), cause=exc)


class ParameterValidationError(FinanceError):
    """The request was rejected before any upstream request was made."""


class QueryError(FinanceError):
    """An upstream request or the returned records failed after validation passed."""
