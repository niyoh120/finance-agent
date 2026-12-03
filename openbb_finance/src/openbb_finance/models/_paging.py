"""Paging drivers for multi-request sources.

Adapters expose a *single-request* coroutine (one page / one window). The
drivers here loop it, record every answered or failed request on the
source's :class:`~openbb_finance.models._coverage.SourceCoverage` and stop a
source as soon as the upstream proves the remaining requests pointless
(401/402/429, or a first-page outage that survived the adapter's retries).

Two shapes cover news and both calendars:

- :func:`read_pages` — one window, pages ``0..N`` until an empty page (the
  FMP calendars); the date segments of a window are looped by the caller;
- :func:`read_newspages` — the FMP news feeds (newest first, ``page`` capped)
  with *window-narrowing recovery* (see :func:`split_window`).

Nothing here raises for a partial failure: rows fetched before the failure
are returned and the gap is described on the coverage object. ``failed``
(= zero answered requests) is left to the routed Fetcher, which turns it into
a ``QueryError`` only for an explicitly single-source route.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from openbb_finance.models._coverage import SourceCoverage, is_fatal
from openbb_finance.models._windows import date_range_key


def _is_outage(exc: BaseException) -> bool:
    from openbb_finance.sources.base import SourceHttpError

    return isinstance(exc, SourceHttpError) and exc.status_code in (502, 503, 504)


#: The request budget of the command currently running, so the HTTP layer can charge **every**
#: attempt it makes (a 5xx retry costs a request too, and a logical page must not hide three
#: wire-level calls). ``None`` outside a paged command (a single-shot endpoint has no budget).
ACTIVE_BUDGET: ContextVar[Any] = ContextVar("openbb_finance_active_budget", default=None)
#: Set when a fatal answer stopped the source: no further wire-level request may be dispatched,
#: including a retry that was already waiting out its backoff.
ACTIVE_STOPPED: ContextVar[StoppedFlag | None] = ContextVar("openbb_finance_active_stopped", default=None)


def stop_active() -> None:
    """Mark the running command's source as stopped (all tasks of the command see it)."""
    flag = ACTIVE_STOPPED.get()
    if flag is not None:
        flag.stopped = True


def is_stopped() -> bool:
    flag = ACTIVE_STOPPED.get()
    return flag is not None and flag.stopped


class RequestBudgetSpent(RuntimeError):
    """The command's request budget is spent: nothing was dispatched."""


def ensure_cv_scope() -> None:
    """Guarantee the running command has a wire-level budget and a stop flag (created on its first CV request).

    Commands that page explicitly open :func:`cv_request_scope`; a command whose CV requests are
    single shots or date segments (treasury rates, economic indicators, reference snapshots) would
    otherwise dispatch without a bound. The scope is installed in the context of the first
    requesting task, so every later request of the same command — retries and sibling segments
    included — charges the same budget and reads the same stop flag. ``api.afetch`` resets it.
    """
    if ACTIVE_BUDGET.get() is None:
        ACTIVE_BUDGET.set(RowBudget(need=None))
    if ACTIVE_STOPPED.get() is None:
        ACTIVE_STOPPED.set(StoppedFlag())


def reset_cv_scope() -> None:
    """Drop a scope installed by :func:`ensure_cv_scope` once the command returned."""
    ACTIVE_BUDGET.set(None)
    ACTIVE_STOPPED.set(None)


@contextmanager
def command_scope(need: int | None = None) -> Iterator[RowBudget]:
    """One command invocation's shared budget + stop flag, at **any** entry point.

    ``api.afetch`` opens this for every command (the business entry owns the scope). A bare-transport
    caller (dashboard, scripts) that drives ``cv.fetch_fmp`` directly gets the same protection per
    call: each ``fetch_fmp`` without an enclosing scope installs a one-request scope for itself, so
    a 429 it suffers can never leak a stop flag into a later, unrelated call (review F18).
    """
    budget = RowBudget(need=need)
    budget_token = ACTIVE_BUDGET.set(budget)
    stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
    try:
        yield budget
    finally:
        ACTIVE_STOPPED.reset(stopped_token)
        ACTIVE_BUDGET.reset(budget_token)


def charge_active() -> None:
    """Reserve one request from the running command's budget, or raise :class:`RequestBudgetSpent`.

    This is the **single** charging point: every source adapter calls it immediately before its
    HTTP dispatch (so a 5xx retry costs a second request) and nowhere else charges. A budget of
    ``n`` therefore allows exactly ``n`` dispatches. A refused dispatch marks the budget
    ``interrupted``: the read really was cut short (not merely finished on its last unit).
    """
    budget = ACTIVE_BUDGET.get()
    if budget is None:
        return
    if budget.exhausted:
        budget.interrupted = True
        raise RequestBudgetSpent("request budget exhausted")
    budget.charge()


class StoppedFlag:
    """A mutable stop flag shared by **every task** of one command.

    A ``ContextVar`` value copied into a child task does not see a sibling's ``set``; the box is
    shared by reference, so a 429 in one lookup is visible to a retry already waiting in another.
    """

    __slots__ = ("stopped",)

    def __init__(self) -> None:
        self.stopped = False


@contextmanager
def cv_request_scope(need: int | None = None) -> Iterator[RowBudget | None]:
    """Install the wire-level budget and the shared stop flag for one ConvexValue-backed command.

    Every CV command runs inside this scope: ``cv._post`` charges each dispatch (retries included)
    against the yielded budget and a 401/402/429 sets the stop flag every branch reads
    before dispatching. When a command scope is **already** installed (``api.afetch`` opens one for
    the whole invocation), this yields it unchanged: the command's auxiliary lookups and its main
    requests share one budget, so a 1-lookup + 400-page read caps at 400 dispatches in total.
    """
    budget = ACTIVE_BUDGET.get()
    if budget is not None:
        yield budget  # an outer command scope owns the wire budget: auxiliary + main share it
        return
    budget = RowBudget(need=need)
    budget_token = ACTIVE_BUDGET.set(budget)
    stopped_token = ACTIVE_STOPPED.set(StoppedFlag())
    try:
        yield budget
    finally:
        ACTIVE_STOPPED.reset(stopped_token)
        ACTIVE_BUDGET.reset(budget_token)


#: Upper bound on upstream page requests a single command invocation may issue, whatever the
#: date span, ``offset`` or sort key. A window that needs more stops with a visible gap (the rows
#: read so far are returned) instead of paging without end. The default page sizes never reach it.
MAX_PAGE_REQUESTS = 400


@dataclass
class RowBudget:
    """What one invocation may read upstream: sorted rows for the caller's page, and requests overall.

    Segments are read in date order; once ``need`` rows that can enter the result are in hand the
    later segments cannot affect ``[0, need)`` and are skipped. Only rows that survive the
    caller's filters count: a filter that discards rows after reading (symbol, country, the UTC
    window) must run before the count, or the page would be cut short. ``requests`` bounds the
    whole invocation independently of ``offset`` and the date span; when it is spent the read
    stops with ``exhausted`` set (the caller reports it as a gap and keeps the rows read).
    """

    need: int | None
    truncated: bool = False
    requests: int = MAX_PAGE_REQUESTS
    spent: int = 0
    exhausted: bool = False
    #: Set only when a read was **actually refused or cut** (not when the last unit was used).
    interrupted: bool = False

    def satisfied(self, rows: int) -> bool:
        return self.need is not None and rows >= self.need

    def charge(self, pages: int = 1) -> None:
        """Account ``pages`` upstream requests; set ``exhausted`` once the budget is spent."""
        if self.exhausted:
            return
        self.spent += pages
        if self.spent >= self.requests:
            self.exhausted = True

    @property
    def remaining(self) -> int | None:
        """Requests left, or ``None`` when the budget is not the limiting factor."""
        return None if self.requests <= 0 else max(0, self.requests - self.spent)


async def read_pages(
    fetch_page: Callable[[int], Awaitable[list[dict[str, Any]]]],
    *,
    coverage: SourceCoverage,
    max_pages: int,
    scope: str,
    paginates: bool = True,
    budget: "RowBudget | None" = None,
) -> list[dict[str, Any]]:
    """Read ``page=0..`` until a **verified end**: an empty page, or — for an endpoint that does not paginate —
    a page identical to the previous one.

    The FMP calendars do not document a fixed page size (one day answered 145
    rows on page 0 and the next day 4000), so a non-empty page — short or
    full — is consumed and the chain continues. ``earnings-calendar`` paginates
    and ends with an empty page: a page identical to the previous one is NOT
    an end there (the target can sit behind the repeat), so the chain stops
    with a gap naming the repeat. ``economic-calendar`` ignores ``page``
    entirely (``paginates=False``) and answers every request with the same
    rows: the repeat is the real end. A failure ends the chain with its page
    number recorded; a fatal failure (401/402/429) or a first-page outage
    stops the source.
    """
    rows: list[dict[str, Any]] = []
    first = not coverage.answered and not coverage.gaps
    previous_fingerprint: str | None = None
    for page in range(max_pages + 1):
        if budget is not None:
            if budget.exhausted:
                coverage.gap(f"{scope}/page {page}", RuntimeError("request budget exhausted before the last page"))
                budget.truncated = True
                break
            if ACTIVE_BUDGET.get() is None:
                budget.charge()  # no wire-level charging under this driver: one page = one request
        try:
            batch = await fetch_page(page)
        except RequestBudgetSpent as exc:
            # Raised *before* the dispatch: nothing reached the upstream, the rows read are a prefix.
            coverage.gap(f"{scope}/page {page}", exc)
            if budget is not None:
                budget.truncated = True
            break
        except Exception as exc:  # noqa: BLE001 — classified below
            page_scope = f"{scope}/page {page}"
            if is_fatal(exc) or (first and page == 0 and _is_outage(exc)):
                coverage.stop(exc, page_scope)
                if budget is not None and (rows or page > 0):
                    budget.truncated = True  # a continuation was refused: rows upstream were not read
            else:
                coverage.gap(page_scope, exc)
                if budget is not None and rows:
                    budget.truncated = True  # a continuation failed: rows exist upstream that were not read
            break
        coverage.ok(len(batch))
        if not batch:
            break
        fingerprint = _page_fingerprint(batch)
        if fingerprint == previous_fingerprint:
            if paginates:
                coverage.gap(
                    f"{scope}/page {page}",
                    RuntimeError(f"page {page} repeats page {page - 1}: stopped, later rows not fetched"),
                )
                if budget is not None:
                    budget.truncated = True  # the repeat ended the chain before its real end
            break
        previous_fingerprint = fingerprint
        rows.extend(batch)
        if page == max_pages:
            coverage.gap(f"{scope}/page > {max_pages}", RuntimeError("page cap reached before the last page"))
            if budget is not None:
                budget.truncated = True  # more rows exist upstream: the caller reports has_more
    return rows


def _row_in_window(row: dict[str, Any], start: date, end: date) -> bool:
    """True when the row's publication instant (any offset) falls on the UTC days ``[start, end]``.

    A row with no instant (or an unparseable one) is not in the window: the caller's final filter
    drops it, so it must not fill the row cap either (that would stop the chain before a real row).
    """
    moment = row.get("date") or row.get("publishedDate") or row.get("datetime")
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(moment, datetime):
        return False
    try:
        day = moment.astimezone(timezone.utc).date()
    except ValueError:
        return False
    return start <= day <= end


def _page_fingerprint(batch: list[dict[str, Any]]) -> str:
    """Ordered content identity of a page (bookkeeping keys ignored)."""
    import hashlib
    import json

    payload = json.dumps(
        [{k: str(v) for k, v in row.items() if k != "_meta"} for row in batch], sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()  # noqa: S324 - identity, not security


# --------------------------------------------------------------------------- #
# FMP news feeds: window narrowing recovery
# --------------------------------------------------------------------------- #


#: Fewest days a narrowed news window may have (the upstream is asked per day
#: at the last step; a failure there is a real upstream gap).
MIN_NEWS_WINDOW_DAYS = 1
#: Consecutive pages that fail to move the oldest row before a chain is
#: treated as a stalled cursor (and the window is narrowed instead).
STALLED_PAGES_LIMIT = 3


@dataclass
class NewsBudget:
    """Recovery budget shared by every source of one news command."""

    narrowings: int = 4
    #: Date windows that stayed uncovered, reported in ``coverage`` by the caller.
    uncovered: list[str] = field(default_factory=list)
    #: Identity the caller's merge collapses (``None`` = count rows, not articles). The cap counts
    #: distinct identities inside the window, so a duplicate or a dateless row never fills a page.
    identity: Callable[[dict[str, Any]], Any] | None = None
    #: Row cap of one source, ``None`` (the default) = no row cap. A union can rarely use one: the
    #: merge keeps the higher-priority source's row for a duplicate and re-sorts on *its* instant,
    #: so "the newest k of this source" is not "the rows this source contributes to the page".
    #: The request budget below is what bounds the read.
    max_rows: int | None = None
    #: Set when a cap or the request budget stopped a chain that had more rows (``has_more``).
    capped: bool = False
    #: Upstream page requests this source may issue for the whole command (narrowing included).
    requests: int = MAX_PAGE_REQUESTS
    spent: int = 0
    exhausted: bool = False
    #: Set only when a read was **actually refused or cut** (not when the last unit was used).
    interrupted: bool = False

    def reached(self, rows: int) -> bool:
        return self.max_rows is not None and rows >= self.max_rows

    def charge(self, pages: int = 1) -> None:
        if self.exhausted:
            return
        self.spent += pages
        if self.spent >= self.requests:
            self.exhausted = True


def earliest_instant(rows: list[dict[str, Any]]) -> datetime | None:
    """Oldest publication instant of *rows* (UTC), ``None`` when there is none."""
    best: datetime | None = None
    for row in rows:
        moment = row.get("date")
        if not isinstance(moment, datetime):
            continue
        moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
        if best is None or moment < best:
            best = moment
    return best


class _MixedPage(list):
    """A page whose malformed rows were reported as a gap; already counted as answered."""


def _cv_mixed() -> type[BaseException]:
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    return ConvexValueMixedRows


async def read_newspages(
    fetch_page: Callable[[date, date, int], Awaitable[list[dict[str, Any]]]],
    *,
    start: date,
    end: date,
    coverage: SourceCoverage,
    max_pages: int,
    budget: NewsBudget,
) -> list[dict[str, Any]]:
    """Read an FMP news feed (newest first, ``page`` capped) for the UTC window ``[start, end]``.

    One window is paged from ``0``. Its chain ends at an empty page (the real
    end: nothing older exists) or when the oldest row seen is **strictly
    before** the window's lower bound at 00:00 UTC (the inclusive lower bound
    is then fully read). A non-empty short page is consumed and the chain
    continues, so a valid record after it stays visible.

    Two ends of a chain call for *window narrowing* (the plan's rule): the
    page cap was reached, or the cursor stalled on repeated pages — both
    after progress in the same window and with the lower bound still
    uncovered. The dates ``[start, oldest_day_seen]`` are then split in two
    and each half is restarted from page 0, inside the original window only.
    Any other failure (a deep page error, an outage, a fatal answer) ends the
    chain: the chain's cause is noted and the dates the recovery could not
    cover are recorded as the real gap, so ``partial`` always means "dates
    are missing" and a fully recovered window is ``complete``.

    Every split costs one unit of the shared *budget*; recovery stops when
    the budget is exhausted, a one-day window still fails, or a window repeats
    (cursor stalled). A fatal upstream answer (401/402/429) or an outage on
    page 0 of the *first* window stops the source: no narrowed request is
    derived from it.
    """
    rows: list[dict[str, Any]] = []
    pending: list[tuple[date, date]] = [(start, end)]
    seen_windows: set[tuple[date, date]] = set()
    while pending:
        w_start, w_end = pending.pop(0)
        if budget.exhausted:
            _report_uncovered(coverage, budget, w_start, w_end, "skipped: request budget exhausted")
            budget.interrupted = True  # these dates were never read
            continue
        if coverage.stopped:
            _report_uncovered(coverage, budget, w_start, w_end, f"skipped: {coverage.stop_reason}")
            budget.interrupted = True  # these dates were never read
            continue
        if (w_start, w_end) in seen_windows:
            _report_uncovered(coverage, budget, w_start, w_end, "window repeated (cursor stalled)")
            continue
        seen_windows.add((w_start, w_end))
        progress = await _read_news_window(fetch_page, w_start, w_end, coverage, max_pages, budget=budget)
        rows = merge_pages(rows, progress.rows)
        if coverage.stopped:
            # The stop itself is already a recorded gap: what is missing is the *state* — the read was
            # cut mid-window, so the caller must not publish a definite total for it.
            budget.interrupted = True
            continue
        if progress.covered:
            # The chain reached its end or the lower bound: whatever it noted on the way
            # (a recovered page-cap, a narrowed failure) is no longer a missing date.
            coverage.retract_notes()
            continue
        if progress.narrowable and progress.oldest is not None:
            # Uncovered = the window's lower bound up to and including the oldest row's
            # day (the feed is newest-first, so that day may still have earlier rows the
            # chain never reached). Overlap with fetched rows is harmless: exact repeats
            # are merged by merge_pages. Never outside the window itself.
            missing_end = min(progress.oldest.astimezone(timezone.utc).date(), w_end)
            if missing_end < w_start:
                coverage.retract_notes()
                continue
            plan = split_window(w_start, missing_end) or [(w_start, missing_end)]
            if all(window in seen_windows for window in plan):
                coverage.commit_notes()  # keep the page-level cause (scope + redacted reason) ...
                _report_uncovered(coverage, budget, w_start, missing_end, "minimum window still incomplete")
                continue
            if budget.narrowings <= 0:
                coverage.commit_notes()
                _report_uncovered(coverage, budget, w_start, missing_end, "narrowing budget exhausted")
                continue
            budget.narrowings -= 1
            pending = [*plan, *pending]
            continue
        # Not narrowable: the chain's failure is the gap. Its own note already describes
        # the page; make it a gap unless the dates were covered by another window.
        if budget.capped:
            coverage.retract_notes()  # the row cap, not a failure: the caller reports has_more
            continue
        if not progress.reaches_before(w_start):
            coverage.commit_notes()  # ... and the dates it left unread, both reported
            # The feed is newest-first: everything **newer** than the oldest row read is covered, so the
            # gap is the window's lower part up to that row's day (which may still hide earlier articles).
            unread_end = progress.oldest.astimezone(timezone.utc).date() if progress.oldest else w_end
            _report_uncovered(coverage, budget, w_start, min(w_end, unread_end), progress.reason or "chain ended early")
        else:
            coverage.retract_notes()  # another window covered these dates: the failure left no hole
    return rows


@dataclass
class _WindowProgress:
    rows: list[dict[str, Any]]
    covered: bool
    oldest: datetime | None
    #: The chain may be narrowed: the page cap or a cursor stall after progress, lower bound uncovered.
    narrowable: bool = False
    #: Why the chain ended short (for the final gap message).
    reason: str | None = None

    def reaches_before(self, start: date) -> bool:
        """True when the rows read already cross the window's **inclusive lower bound**.

        The bound is an instant (``start`` at 00:00 UTC), never a calendar day:
        a chain that stopped at midday of ``start`` still left that morning's
        articles unread, so it does not cover the window and a failure on the
        way is a real gap, not a recovered one.
        """
        if self.oldest is None:
            return False
        return self.oldest.astimezone(timezone.utc) < datetime.combine(start, time.min, tzinfo=timezone.utc)


async def _read_news_window(
    fetch_page: Callable[[date, date, int], Awaitable[list[dict[str, Any]]]],
    start: date,
    end: date,
    coverage: SourceCoverage,
    max_pages: int,
    **kwargs: Any,
) -> _WindowProgress:
    label = date_range_key(start, end)
    lower = datetime.combine(start, time.min, tzinfo=timezone.utc)
    rows: list[dict[str, Any]] = []
    first_window = not coverage.answered and not coverage.gaps
    stalled_pages = 0
    budget: NewsBudget | None = kwargs.get("budget")
    for page in range(max_pages + 1):
        if is_stopped():
            coverage.gap(f"{label}/page {page}", RuntimeError(f"skipped: {coverage.stop_reason or 'source stopped'}"))
            return _WindowProgress(rows, covered=False, oldest=earliest_instant(rows), reason="source stopped")
        if budget is not None:
            if budget.exhausted:
                coverage.gap(f"{label}/page {page}", RuntimeError("request budget exhausted before the last page"))
                budget.capped = True  # the caller reports has_more, never a silent truncation
                budget.interrupted = True
                return _WindowProgress(rows, covered=False, oldest=earliest_instant(rows), reason="request budget")
            if ACTIVE_BUDGET.get() is None:
                budget.charge()  # no wire-level charging under this driver: one page = one request
        try:
            batch = await fetch_page(start, end, page)
        except RequestBudgetSpent as exc:
            coverage.gap(f"{label}/page {page}", exc)
            if budget is not None:
                budget.interrupted = True
            return _WindowProgress(rows, covered=False, oldest=earliest_instant(rows), reason="request budget")
        except _cv_mixed() as exc:
            # A mixed page is a valid answer: its good rows are merged and the malformed ones are a gap
            # on this page (the plan: mixed pages keep the valid records and report the hole).
            coverage.ok(len(exc.rows))
            coverage.gap(f"{label}/page {page}", exc)
            batch = _MixedPage(exc.rows)
        except Exception as exc:  # noqa: BLE001 — classified below
            scope = f"{label}/page {page}"
            if is_fatal(exc) or (page == 0 and first_window and _is_outage(exc)):
                coverage.stop(exc, scope)  # records the gap once and stops the source
            else:
                coverage.note(scope, exc)  # a cause; a gap only if the dates stay uncovered
            # A request failure is never narrowed (the plan narrows only on the page cap or a
            # cursor stall): the uncovered dates are decided by the caller.
            return _WindowProgress(
                rows, covered=False, oldest=earliest_instant(rows), reason=f"request failed at page {page}"
            )
        if not isinstance(batch, _MixedPage):
            coverage.ok(len(batch))
        if not batch:
            return _WindowProgress(rows, covered=True, oldest=earliest_instant(rows))
        before_rows = len(rows)
        rows = merge_pages(rows, batch)
        oldest = earliest_instant(rows)
        # The cap counts rows that can enter the caller's page: inside the window (the feed may answer
        # rows outside the requested days), dated (a dateless row sorts last) and distinct under the
        # caller's merge identity (a duplicate collapses into one). Anything else must not fill a page.
        counted: set[Any] = set()
        in_window = 0
        for row in rows:
            if not _row_in_window(row, start, end):
                continue
            key = budget.identity(row) if budget is not None and budget.identity is not None else id(row)
            if key is None or (isinstance(key, list) and not key):
                # No identity (a world-news row without a usable URL): the merge keeps such rows
                # individually, so each one counts — collapsing them onto one key would over-read.
                key = ("row", id(row))
            elif isinstance(key, list):
                key = tuple(key)
            if key in counted:
                continue
            counted.add(key)
            in_window += 1
        if oldest is not None and oldest < lower:
            # The lower bound is proven read: the window is complete, so the row cap is irrelevant
            # (checking the cap first would report "has_more" for a chain that already ended).
            return _WindowProgress(rows, covered=True, oldest=oldest)
        if budget is not None and budget.reached(in_window):
            # The caller's page cannot reach rows older than the newest ``max_rows`` of this source:
            # stop here instead of paging to the window's lower bound (reported as ``has_more``).
            # On the last allowed page the chain cannot continue anyway, so the page stays covered
            # (the caller's window is satisfied) and no narrowing request follows.
            budget.capped = True
            at_cap = page >= max_pages
            return _WindowProgress(rows, covered=at_cap, oldest=oldest, reason="row cap reached for this page")
        if len(rows) == before_rows:
            # Nothing new: the page repeated rows already read (or was all duplicates). A page that
            # adds records at an unchanged timestamp is progress — a burst can hold many articles
            # in the same second, and stopping there would drop the ones on the next page.
            stalled_pages += 1
            if stalled_pages >= STALLED_PAGES_LIMIT:
                # Pages keep repeating the same rows: the feed will not go further back for
                # this window. Like the page cap, this is the plan's signal to narrow.
                return _WindowProgress(
                    rows,
                    covered=False,
                    oldest=oldest,
                    narrowable=bool(rows),
                    reason=f"cursor stalled at page {page}: oldest row did not move",
                )
        else:
            stalled_pages = 0
        if page == max_pages:
            return _WindowProgress(
                rows,
                covered=False,
                oldest=oldest,
                narrowable=True,
                reason=f"page cap ({max_pages}) reached before covering the window",
            )
    return _WindowProgress(rows, covered=False, oldest=earliest_instant(rows), reason="chain ended early")


def _report_uncovered(coverage: SourceCoverage, budget: NewsBudget, start: date, end: date, reason: str) -> None:
    label = date_range_key(start, end)
    coverage.gap(label, RuntimeError(f"dates not covered: {reason}"))
    if label not in budget.uncovered:
        budget.uncovered.append(label)


def split_window(start: date, end: date) -> list[tuple[date, date]]:
    """Halve ``[start, end]``; ``[]`` when it is already a single day."""
    span = (end - start).days + 1
    if span <= MIN_NEWS_WINDOW_DAYS:
        return []
    half = span // 2
    return [(start, start + timedelta(days=half - 1)), (start + timedelta(days=half), end)]


def merge_pages(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Concatenate, dropping **exact** repeats across pages (every field equal, ``_meta`` ignored).

    Only a whole-content match is a repeat: two records of one source that share
    title, time and URL but differ in publisher or text are different records
    (a provider id or the full row tells them apart; the URL-based identity is
    applied later, at the cross-source merge, to valid http(s) links only).
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in [*left, *right]:
        key = _page_fingerprint([row])
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out
