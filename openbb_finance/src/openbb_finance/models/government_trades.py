"""Congressional trades from ConvexValue /fmp/stable/{senate,house}-{trades,latest}.

- ``chamber=senate`` (default) / ``house`` / ``all``.
- **With ``symbol``**: each chamber's ``*-trades`` endpoint (server-paginated, fixed request size).
- **Without ``symbol``**: each chamber's ``*-latest`` feed (fixed 250 rows per page, paginated).
  The ``*-trades`` endpoints answer 502 without a symbol (live, 2026-11-30), so this is the only
  working cross-market route.

Each chamber is paged on its own and every row carries its ``chamber``; the merged result is sorted
by the user's key and the global ``limit`` / ``offset`` is applied **once** to the merged list.
Because two independent streams are merged, ``chamber=all`` with a symbol uses the plan's
*global continuation* contract: without ``page``, ``limit=1..1000`` and ``offset=0..1000`` slice the
complete merged order (``_meta.page`` provided); with ``limit=None`` the per-symbol default applies
(merged result within budget, ``offset`` must be 0). A single chamber with a symbol keeps the
per-entity default-list contract (``limit=None`` reads everything).

An explicit ``page`` is the raw upstream page number, read from **every** selected chamber; the
metadata records that page, each chamber's request size and ``omitted_on_page`` (valid rows the
global ``limit`` dropped after the merge sort). Early stop is allowed only for the endpoint's own
order (disclosure date desc); a sort on ``transaction_date`` reads to the page end / budget.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.government_trades import GovernmentTradesData
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field, model_validator

from openbb_finance.commands import command
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, record_coverage
from openbb_finance.models._fmp import payload_rows
from openbb_finance.models._routed import collector_from
from openbb_finance.models._transforms import SortDir, blank_to_none, require_bounded_limit, require_non_negative_int
from openbb_finance.models._windows import parse_naive_datetime
from openbb_finance.sources import convexvalue as cv

Chamber = Literal["senate", "house", "all"]
CHAMBER_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "senate": ("senate",),
    "house": ("house",),
    "all": ("senate", "house"),
}
DEFAULT_LIMIT = paging.DEFAULT_CROSS_MARKET_LIMIT
MAX_LIMIT = paging.MAX_CROSS_MARKET_LIMIT
MAX_OFFSET = paging.MAX_OFFSET


class FinanceGovernmentTradesQueryParams(QueryParams):
    """Congressional trades query."""

    symbol: str | None = Field(default=None, description=QUERY_DESCRIPTIONS.get("symbol", ""))
    chamber: Chamber = Field(default="senate", description="senate (default), house, or all (both merged).")
    page: int | None = Field(
        default=None,
        ge=0,
        description="Raw upstream page number, read from each selected chamber; mutually exclusive with offset > 0.",
    )
    limit: int | None = Field(
        default=None,
        description=f"Max records after the merge sort. None (default): a per-symbol single-chamber list reads "
        f"everything; chamber=all without a symbol and the cross-market feeds force paging "
        f"(default {DEFAULT_LIMIT}, cap {MAX_LIMIT}).",
    )
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET, description="Rows to skip in the merged, sorted result.")
    sort_by: Literal["transaction_date", "disclosure_date", "symbol"] = Field(
        default="transaction_date", description="Sort field (local, applied to the merged list)."
    )
    sort_dir: SortDir = Field(default="desc", description="Sort direction (local).")

    @model_validator(mode="after")
    def _validate(self) -> FinanceGovernmentTradesQueryParams:
        if self.page is not None and self.offset:
            raise ValueError("page and offset are mutually exclusive")
        if self.limit is not None and self.symbol is None and self.limit < 1:
            raise ValueError("limit must be >= 1")
        return self


class FinanceGovernmentTradesData(GovernmentTradesData):
    """Congressional trade row (upstream fields retained as extensions)."""

    first_name: str | None = Field(default=None)
    office: str | None = Field(default=None)
    district: str | None = Field(default=None)
    owner: str | None = Field(default=None)
    asset_description: str | None = Field(default=None)
    asset_type: str | None = Field(default=None)
    transaction_type: str | None = Field(default=None)
    amount: str | None = Field(default=None, description="Disclosed amount range.")
    capital_gains_over_200_usd: bool | None = Field(default=None)
    disclosure_date: dateType | None = Field(default=None)
    link: str | None = Field(default=None, description="Source disclosure URL.")
    senate_id: str | None = Field(default=None)
    comment: str | None = Field(default=None)
    chamber: str | None = Field(default=None, description="senate or house (the stream the row came from).")


_CURRENT_CHAMBER: ContextVar[str | None] = ContextVar("openbb_finance_current_chamber", default=None)


def _normalize_trade_row(row: dict[str, Any]) -> dict[str, Any]:
    """Map FMP keys to the standard model's names (the alias generator would miss the acronyms)."""
    out = dict(row)
    chamber = _CURRENT_CHAMBER.get()
    if chamber is not None:
        out["chamber"] = chamber
    out["date"] = row.get("transactionDate")
    out["representative"] = row.get("lastName") or row.get("office")
    out["transaction_date"] = row.get("transactionDate")
    out["senate_id"] = row.get("senateID") or row.get("id")
    out["asset_description"] = row.get("assetDescription")
    out["asset_type"] = row.get("assetType")
    out["transaction_type"] = row.get("type")
    out["symbol"] = row.get("symbol") or row.get("ticker")
    gains = row.get("capitalGainsOver200USD")
    if gains is None or (isinstance(gains, str) and not gains.strip()):
        out["capital_gains_over_200_usd"] = None  # a missing flag is missing
    elif isinstance(gains, bool):
        out["capital_gains_over_200_usd"] = gains
    elif isinstance(gains, str) and gains.strip().lower() in {"true", "false", "1", "0", "yes", "no"}:
        out["capital_gains_over_200_usd"] = gains.strip().lower() in {"true", "1", "yes"}
    else:
        # An unrecognised value never becomes ``False`` (that is a statement about the disclosure):
        # the row is malformed at the shared per-row boundary.
        raise ValueError(f"capitalGainsOver200USD is not a flag: {gains!r}")
    out["disclosure_date"] = row.get("disclosureDate")
    out["disclosureDay"] = _disclosure_day(row)  # helper key for the whole-day early stop (never public)
    out["link"] = row.get("link")
    return out


def _disclosure_day(row: dict[str, Any]) -> dateType | None:
    parsed = parse_naive_datetime(str(row.get("disclosureDate") or ""))
    return parsed.date() if parsed else None


def _sort_value(row: dict[str, Any], sort_by: str) -> Any:
    if sort_by == "transaction_date":
        return row.get("transaction_date")
    if sort_by == "disclosure_date":
        return row.get("disclosure_date")
    return row.get("symbol")


def _sorted(rows: list[dict[str, Any]], sort_by: str, sort_dir: str) -> list[dict[str, Any]]:
    valued = [r for r in rows if _sort_value(r, sort_by) is not None]
    unvalued = [r for r in rows if _sort_value(r, sort_by) is None]
    valued.sort(key=lambda r: _sort_value(r, sort_by), reverse=(sort_dir == "desc"))
    return valued + unvalued


def _no_record_identity(row: dict[str, Any]) -> bool:
    """True when *nothing* identifies the record: no upstream id and no disclosure link. A row with an
    id but no link (or the reverse) is identified and de-duplicates through :func:`_identity`."""
    return paging._no_identity(row.get("senate_id") or row.get("senateID") or row.get("id")) and paging._no_identity(
        row.get("link")
    )


def _identity(row: dict[str, Any]) -> tuple[Any, ...]:
    """Two rows are the same trade only when every identifying field agrees.

    The upstream ``senateID`` / ``id`` names the *disclosure* (one filing may carry several trades),
    so it is one component of the key rather than a replacement for the rest: two trades that differ
    only in asset description or security type are different trades, while a page-boundary repeat
    (every field equal) still collapses. The names read here are the *normalized* ones (rows reach
    this through :func:`_normalize_trade_row`).
    """
    return (
        row.get("senate_id") or row.get("senateID") or row.get("id"),
        row.get("chamber"),
        row.get("symbol"),
        row.get("transactionDate") or row.get("transaction_date"),
        row.get("disclosureDate") or row.get("disclosure_date"),
        row.get("office"),
        row.get("amount"),
        row.get("transaction_type"),  # a purchase and a sale may share every other field
        row.get("owner"),  # a filer's own trade and the spouse's may share everything else
        row.get("asset_description") or row.get("assetDescription"),
        row.get("asset_type") or row.get("assetType"),
        row.get("link"),
    )


@command("government.trades", "国会交易披露（ConvexValue/FMP）：参议院 / 众议院 / 两院合并")
class FinanceGovernmentTradesFetcher(Fetcher[FinanceGovernmentTradesQueryParams, list[FinanceGovernmentTradesData]]):
    """Fetcher for ConvexValue/FMP congressional trades."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceGovernmentTradesQueryParams:
        params = dict(params)
        # A blank selector is the selector not being given: the routing, the forced-paging decision and
        # the limit validation below then all see the same (absent) symbol.
        params["symbol"] = blank_to_none(params.get("symbol"))
        chamber = params.get("chamber", "senate")
        has_symbol = params.get("symbol") is not None
        raw_limit = params.get("limit")
        explicit_page = params.get("page") is not None
        # Forced paging: without a security (the *-latest feeds) or an explicit page. With a security
        # the per-symbol list keeps the single-entity contract: limit=None (default) reads everything
        # within the budget — for chamber=all with offset 0 (the merged order is cut once by limit).
        forced = (not has_symbol) or explicit_page or (raw_limit is not None and chamber == "all")
        if forced:
            params["limit"] = require_bounded_limit(raw_limit, default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
        else:
            params["limit"] = _positive_or_none(raw_limit)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        if params.get("page") is not None:
            page = params["page"]
            if isinstance(page, bool) or not isinstance(page, int) or page < 0:
                raise ValueError(f"page must be a non-negative integer, got {page!r}")
            if params.get("offset"):
                raise ValueError("page and offset are mutually exclusive")
        if chamber == "all" and has_symbol and params["limit"] is None and params.get("offset"):
            raise ValueError("limit=None with chamber=all reads the merged list within the budget: offset must be 0")
        return FinanceGovernmentTradesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceGovernmentTradesQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverages = {c: SourceCoverage("convexvalue") for c in CHAMBER_ENDPOINTS[query.chamber]}
        with paging.cv_request_scope(need=None):
            rows, meta = await _read_trades(query, coverages)
        merged_coverage = _merge_coverages(coverages)
        paging.require_complete_or_raise(merged_coverage, source="convexvalue")  # same-source branches: all failed
        record_coverage(collector, merged_coverage, rows)
        meta.update(paging.coverage_metadata(merged_coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceGovernmentTradesQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceGovernmentTradesData]]:
        del kwargs
        records = [
            FinanceGovernmentTradesData.model_validate({k: v for k, v in row.items() if k != "disclosureDay"})
            for row in data
        ]
        meta = dict(getattr(data, "metadata", {}) or {})
        meta["returned"] = len(records)
        meta["sort_by"] = query.sort_by
        meta["sort_dir"] = query.sort_dir
        return AnnotatedResult(result=records, metadata=meta)


def _positive_or_none(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"limit must be a positive integer or None, got {value!r}")
    return value


def _merge_coverages(coverages: dict[str, SourceCoverage]) -> SourceCoverage:
    """One coverage entry per chamber stream, nested under ``chambers``; the top level aggregates."""
    merged = SourceCoverage("convexvalue")
    for coverage in coverages.values():
        merged.answered += coverage.answered
        merged.rows += coverage.rows
        merged.gaps.extend(coverage.gaps)
        merged.stopped = merged.stopped or coverage.stopped
        merged.stop_reason = merged.stop_reason or coverage.stop_reason
        merged.truncated = merged.truncated or coverage.truncated
    return merged


def _disclosure_day_complete(rows: list[dict[str, Any]], need: int, batch: list[dict[str, Any]]) -> bool:
    """True when the ``need`` newest kept rows are a proven prefix of the disclosure-desc order: the page
    that reaches the ``need``-th row carries an earlier disclosure day (a page that only shares the
    boundary day proves nothing; a short page is no proof either)."""
    if len(rows) < need:
        return False
    boundary = rows[need - 1].get("disclosureDay")
    last = batch[-1].get("disclosureDay")
    return isinstance(boundary, dateType) and isinstance(last, dateType) and last < boundary


async def _read_chamber_pages(
    fetch_chamber: Any,
    chamber: str,
    coverage: SourceCoverage,
    need: int | None,
    early_stop: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Automatic paging of one chamber: page 0 upward, filtered / de-duplicated locally, early-stopped only
    on the disclosure-desc order once the needed day is read whole.

    Returns the rows and whether the **prefix stop** fired (True) or the chain reached its verified
    empty page / was cut (False): only a prefix stop leaves the total unknown.
    """
    rows: list[dict[str, Any]] = []
    seen: set[Any] = set()
    first = not coverage.answered and not coverage.gaps
    previous: str | None = None
    stopped_at_prefix = False
    for page in range(paging.MAX_AUTO_PAGES + 1):
        batch = await paging._fetch_checked(fetch_chamber, page, coverage=coverage, scope=chamber, first=first)
        if batch is None:
            break
        if not batch:
            break
        fingerprint = paging._fingerprint(batch)
        if page and fingerprint == previous:
            paging._stalled(coverage, chamber, page)
            break
        previous = fingerprint
        for row in batch:
            k = _identity(row)
            if _no_record_identity(row):
                k = ("row", id(row))  # nothing names this record: never a repeat
            if k in seen:
                continue
            seen.add(k)
            rows.append(row)
        if early_stop and need is not None and _disclosure_day_complete(rows, need, batch):
            stopped_at_prefix = True
            break
        if page == paging.MAX_AUTO_PAGES:
            coverage.gap(f"{chamber}/page > {paging.MAX_AUTO_PAGES}", RuntimeError("page cap reached"))
            coverage.truncated = True
    return rows, stopped_at_prefix


async def _read_trades(
    query: FinanceGovernmentTradesQueryParams, coverages: dict[str, SourceCoverage]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    chambers = CHAMBER_ENDPOINTS[query.chamber]
    per_chamber: dict[str, list[dict[str, Any]]] = {}
    request_size: dict[str, int] = {}

    async def fetch_chamber(chamber: str, page: int) -> list[dict[str, Any]]:
        if query.symbol:
            endpoint, size = f"{chamber}-trades", paging.TRADES_PAGE_SIZE
            # An explicit page honours the caller's size (the endpoint's cap is the bound); automatic
            # paging reads the fixed 100-row request size from page 0.
            if query.page is not None and (query.limit or 0) <= paging.TRADES_PAGE_SIZE:
                size = query.limit
            payload = await cv.fetch_fmp(endpoint, symbol=query.symbol, page=page, limit=size)
        else:
            endpoint, size = f"{chamber}-latest", paging.LATEST_TRADES_PAGE_SIZE
            payload = await cv.fetch_fmp(endpoint, page=page, limit=size)
        request_size[chamber] = size
        token = _CURRENT_CHAMBER.set(chamber)
        try:
            return _rows(payload, endpoint)  # every valid row (mixed pages included) is normalized and tagged
        finally:
            _CURRENT_CHAMBER.reset(token)

    if query.page is not None:
        # An explicit page is one raw upstream page from every selected chamber. A chamber whose page
        # fails keeps its sibling's page (the failure is a gap on that chamber); the total is 0 only
        # when every selected chamber answered legitimately empty — a failed chamber leaves the total
        # unknown, never 0.
        empty_first_pages = True
        for chamber in chambers:
            coverage = coverages[chamber]
            answered = True
            try:
                batch = await paging.read_snapshot(
                    lambda c=chamber: fetch_chamber(c, query.page or 0), coverage=coverage, scope=chamber
                )
            except Exception:  # noqa: BLE001 — recorded on the chamber's coverage by read_snapshot
                batch, answered = [], False
            empty_first_pages = empty_first_pages and (answered and not batch)
            per_chamber[chamber] = batch
        merged = _merged(per_chamber, chambers)
        merged = _sorted(merged, query.sort_by, query.sort_dir)
        limit = query.limit or DEFAULT_LIMIT
        returned = min(len(merged), limit)
        meta: dict[str, Any] = {
            "returned": returned,
            "filtered": len(merged),
            "upstream_page": query.page,
            "chamber_page_size": dict(request_size),
            "omitted_on_page": max(0, len(merged) - limit),
            "page": {
                "offset": 0,
                "limit": limit,
                "returned": returned,
                "total": 0 if (empty_first_pages and query.page == 0) else None,
                "has_more": False,
            },
        }
        meta.update(paging.coverage_metadata(_merge_coverages(coverages)))
        return merged[:limit], meta

    need = None if query.limit is None else query.offset + query.limit
    early_stop = query.sort_by == "disclosure_date" and query.sort_dir == "desc"
    for chamber in chambers:
        coverage = coverages[chamber]
        per_chamber[chamber], stopped_at_prefix = await _read_chamber_pages(
            lambda p, c=chamber: fetch_chamber(c, p), chamber, coverage, need, early_stop
        )
        if stopped_at_prefix and not coverage.truncated:
            # The prefix stop fired before a verified end: rows after the boundary are unread.
            coverage.truncated = True
    merged = _merged(per_chamber, chambers)
    merged = _sorted(merged, query.sort_by, query.sort_dir)
    truncated = any(c.truncated for c in coverages.values())
    rows, meta = paging.slice_metadata(merged, offset=query.offset, limit=query.limit, truncated=truncated)
    meta["filtered"] = len(merged)
    meta["chamber_page_size"] = dict(request_size)
    meta.update(paging.coverage_metadata(_merge_coverages(coverages)))
    return rows, meta


def _merged(per_chamber: dict[str, list[dict[str, Any]]], chambers: tuple[str, ...]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for chamber in chambers:  # stable: senate first, then house
        for row in per_chamber[chamber]:
            k = _identity(row)
            if _no_record_identity(row):
                k = ("row", id(row))
            if k in seen:
                continue
            seen.add(k)
            merged.append(row)
    return merged


def _rows(payload: Any, endpoint: str) -> list[dict[str, Any]]:
    """A mixed page raises carrying its valid rows, normalized like a clean page's."""
    return payload_rows(payload, endpoint, strict=True, transform=_normalize_trade_row)


__all__ = ["FinanceGovernmentTradesData", "FinanceGovernmentTradesFetcher", "FinanceGovernmentTradesQueryParams"]
