"""Per-source coverage bookkeeping for multi-request routes.

News and calendar commands ask each source several times (pages, date
segments, regions). The collector in :mod:`openbb_finance.collector` records
*whether* a request failed; it cannot say *which part* of the requested
window is missing. :class:`SourceCoverage` fills that gap:

- ``ok(scope)`` marks one request (page or segment) as answered — an empty
  page counts, because the upstream told us there is nothing there;
- ``gap(scope, exc)`` marks one request as failed and remembers why;
- :meth:`status` turns the tallies into the command-level outcome:

  ``complete``  every request answered (possibly all empty),
  ``partial``   some requests answered, some failed,
  ``failed``    no request answered at all.

The routed Fetchers map these onto the public contract: ``failed`` on a
single-source route raises ``QueryError``; ``partial`` returns the rows that
were fetched plus a redacted coverage report; ``complete`` is a plain success.

A source is *stopped* after a fatal upstream answer (401/402/429 or an outage
that survived the adapter's retries): its remaining scopes are recorded as
gaps without being requested.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openbb_finance.redact import describe_exception
from openbb_finance.sources.base import SourceHttpError, SourceStoppedError

STATUS_COMPLETE = "complete"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"


class ExtractedRows(list):
    """A list of extracted rows carrying command metadata to ``transform_data``.

    ``transform_data`` returns ``AnnotatedResult(result=..., metadata=...)`` so
    the executor surfaces the metadata; the extraction stage hands the
    coverage report over with this list subclass (``extraction_metadata``).
    """

    def __init__(self, rows: list[Any], metadata: dict[str, Any]) -> None:
        super().__init__(rows)
        self.metadata = dict(metadata)


def extraction_metadata(data: Any) -> dict[str, Any]:
    return dict(getattr(data, "metadata", {}) or {})


@dataclass
class _Gap:
    scope: str
    message: str
    category: str


@dataclass
class SourceCoverage:
    """Tallies of answered / failed requests for one source of one command."""

    source: str
    answered: int = 0
    rows: int = 0
    gaps: list[_Gap] = field(default_factory=list)
    #: Set once the upstream proved the remaining requests cannot succeed.
    stopped: bool = False
    stop_reason: str | None = None
    #: Set when the caller's paging cap stopped a chain that had more rows: the rows read are
    #: complete for ``[0, offset + limit)`` but the total is unknown and ``has_more`` is True.
    #: A cap, never a failure: it is reported through ``page`` metadata, not as a gap.
    truncated: bool = False
    #: Why a news chain stopped short of its lower bound *before* window
    #: narrowing ran. These are causes, not gaps: the caller retracts them
    #: when the narrowed windows cover the dates, and records the dates that
    #: stay uncovered as real gaps (``partial`` must mean "data is missing").
    notes: list[_Gap] = field(default_factory=list)

    # -- recording --------------------------------------------------------

    def ok(self, rows: int = 0) -> None:
        self.answered += 1
        self.rows += rows

    def note(self, scope: str, exc: BaseException) -> None:
        """Remember why a chain stopped short; ``retract_notes`` turns it into a gap only if dates stay uncovered."""
        detail = describe_exception(exc, source=self.source)
        self.notes.append(_Gap(scope=scope, message=detail.message, category=detail.category))

    def retract_notes(self) -> None:
        """The recovery succeeded for every date the notes referred to."""
        self.notes.clear()

    def commit_notes(self) -> None:
        """The recovery could not fill the dates: the causes become gaps, in request order."""
        committed = [_Gap(scope=note.scope, message=note.message, category=note.category) for note in self.notes]
        self.notes.clear()
        self.gaps[0:0] = committed

    def gap(self, scope: str, exc: BaseException) -> None:
        detail = describe_exception(exc, source=self.source)
        self.gaps.append(_Gap(scope=scope, message=detail.message, category=detail.category))

    def stop(self, exc: BaseException, scope: str) -> None:
        """Mark the source stopped; the failure at *scope* is recorded exactly once."""
        self.stopped = True
        self.stop_reason = describe_exception(exc, source=self.source).message
        if not any(gap.scope == scope for gap in self.gaps):
            self.gap(scope, exc)

    # -- outcome ----------------------------------------------------------

    @property
    def status(self) -> str:
        if self.answered == 0:
            return STATUS_FAILED
        return STATUS_PARTIAL if self.gaps else STATUS_COMPLETE

    def as_dict(self) -> dict[str, Any]:
        """Serializable ``coverage`` entry (redacted: messages only)."""
        out: dict[str, Any] = {
            "source": self.source,
            "status": self.status,
            "requests": self.answered,
            "rows": self.rows,
        }
        if self.gaps:
            out["gaps"] = [{"scope": gap.scope, "category": gap.category, "message": gap.message} for gap in self.gaps]
        return out


def summarize(coverages: list[SourceCoverage]) -> list[dict[str, Any]]:
    """Coverage entries of every source that was actually requested."""
    return [coverage.as_dict() for coverage in coverages if coverage.answered or coverage.gaps]


def is_fatal(exc: BaseException) -> bool:
    """True when no further request to the same source can succeed in this command."""
    if isinstance(exc, SourceStoppedError):
        return True
    return isinstance(exc, SourceHttpError) and exc.fatal
