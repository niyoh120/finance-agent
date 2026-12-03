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

from openbb_finance.collector import ErrorDetail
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


def extracted_page(
    rows: list[Any],
    limit: int | None,
    coverage: SourceCoverage | None = None,
    *,
    collector: Any = None,
    **extra: Any,
) -> ExtractedRows:
    """The extraction-stage page of a single-entity list — the one exit every single-entity read
    goes through: the caller's ``limit`` applied after the caller's sort, the list-count contract
    (``returned`` / ``filtered`` / ``truncated`` = the local cut *or* the coverage's own truncation)
    computed the same way for every command, and the coverage mirrored onto *collector* here (once
    per gap; idempotent), so no caller can forget it and none needs to do it itself."""
    from openbb_finance.models import _fmp_paging as paging

    page = rows if limit is None else rows[:limit]
    meta: dict[str, Any] = dict(extra)
    if limit is not None:
        # This exit sliced: it owns the list-count contract.
        meta.update({"returned": len(page), "filtered": len(rows)})
        meta["truncated"] = len(page) < len(rows)
    # With ``limit=None`` the caller's ``finalize_list`` slices and counts in transform_data; only the
    # coverage's own truncation travels from here (merged, never overriding the local count).
    meta["truncated"] = meta.get("truncated", False) or bool(coverage is not None and coverage.truncated)
    if coverage is not None:
        meta.update(paging.coverage_metadata(coverage))
        record_coverage(collector, coverage, page)
    return ExtractedRows(page, meta)


def extraction_metadata(data: Any, *, into: dict[str, Any] | None = None) -> dict[str, Any]:
    """The extraction stage's metadata (carried by an ``ExtractedRows``), optionally merged into *into*.

    ``truncated`` is the union: a truncation the local slice computed (``limit`` cut rows) and one the
    extraction computed (a gap, a budget) are both true statements about the result, so neither
    overrides the other. Every other key is taken from the extraction when present.
    """
    meta = dict(getattr(data, "metadata", {}) or {})
    if into is None:
        return meta
    truncated = into.get("truncated") or meta.get("truncated")
    into.update(meta)
    if truncated is not None:
        into["truncated"] = truncated
    return into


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
        if self.notes:
            # Why a chain may have stopped short, kept as information (the status stays ``complete``):
            # e.g. business days without an observation that may be holidays.
            out["notes"] = [
                {"scope": note.scope, "category": note.category, "message": note.message} for note in self.notes
            ]
        return out


def summarize(coverages: list[SourceCoverage]) -> list[dict[str, Any]]:
    """Coverage entries of every source that was actually requested."""
    return [coverage.as_dict() for coverage in coverages if coverage.answered or coverage.gaps]


def is_fatal(exc: BaseException) -> bool:
    """True when no further request to the same source can succeed in this command."""
    if isinstance(exc, SourceStoppedError):
        return True
    return isinstance(exc, SourceHttpError) and exc.fatal


def record_coverage(collector: Any, coverage: SourceCoverage, rows: list[Any], *, source: str = "convexvalue") -> None:
    """Mirror a command's CV coverage onto the collector — the single place that does so.

    Every CV-backed fetcher's coverage reaches the collector here (never inline). A read with no
    valid answer and gaps is the first gap's error; otherwise success / empty for the rows, then one
    error per named gap. **Idempotent per gap**: a coverage may be mirrored again after it grew (the
    read's gaps were recorded by the snapshot path, an expansion's are new) — each gap object is
    reported once, so a two-stage read+expansion with two holes yields two ``source_errors``, not three.
    The gap carries its own redacted category, kept as is.
    """
    if collector is None:
        return
    if coverage.answered == 0 and coverage.gaps:
        _record_gap(collector, source, coverage.gaps[0])
        return
    (collector.record_success if rows else collector.record_empty)(source)
    for gap in coverage.gaps:
        _record_gap(collector, source, gap)


_RECORDED: set[int] = set()


def _record_gap(collector: Any, source: str, gap: Any) -> None:
    if getattr(gap, "_recorded", False) or id(gap) in _RECORDED:
        return
    collector.errors.append(ErrorDetail(source=source, category=gap.category, message=gap.message))
    try:
        gap._recorded = True  # type: ignore[attr-defined]
    except AttributeError:  # a frozen / slotted gap: identity in a side set
        _RECORDED.add(id(gap))
