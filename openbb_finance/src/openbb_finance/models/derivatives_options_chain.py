"""``derivatives.options.chain``: Schwab contract set + ConvexValue field enrichment.

Two mutually exclusive query modes: ``expiration`` (single day) or a DTE
window (``dte_min``/``dte_max``). Schwab is the ONLY contract-set source: a
missing/disabled source or a failed request raises ``QueryError``. CV only
fills missing/None fields on Schwab-matched contracts, so a CV failure is a
fallback route: Schwab rows are returned untouched and the CV error lands in
``metadata.source_errors``. Window and ATM information ride in metadata.

The pure query/normalization logic lives in :mod:`openbb_finance.options_chain`.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models.equity_options_chain import FinanceOptionsChainData, fetch_cv_chain_rows
from openbb_finance.options_chain import (
    DEFAULT_ATM,
    DEFAULT_LIMIT,
    DEFAULT_SORT_BY,
    DEFAULT_SORT_DIR,
    MAX_ATM,
    MIN_ATM,
    OptionsChainRequest,
    apply_cv_enrichment,
    build_cv_enrichment,
    build_options_chain_request,
    normalize_schwab_chain_records,
    resolve_reference_price,
    select_atm_strikes,
)
from openbb_finance.registry import build_default_registry

logger = logging.getLogger(__name__)


class FinanceDerivativesOptionsChainQueryParams(QueryParams):
    """Options chain query.

    Exactly one of two window modes: ``expiration`` (YYYY-MM-DD, today or
    later) or ``dte_min``/``dte_max`` (defaults 0/45, span <= 365).
    """

    symbol: str = Field(description="Underlying ticker, e.g. SPY.")
    expiration: str | None = Field(
        default=None,
        description="Single expiration YYYY-MM-DD (today UTC or later). Mutually exclusive with dte_min/dte_max.",
    )
    dte_min: int | None = Field(default=None, ge=0, description="DTE window start (inclusive); defaults to 0.")
    dte_max: int | None = Field(
        default=None, ge=0, description="DTE window end (inclusive); defaults to 45. Span <= 365."
    )
    atm: int = Field(
        default=DEFAULT_ATM,
        ge=MIN_ATM,
        le=MAX_ATM,
        description="Strike levels kept per expiration, nearest the underlying price (call/put share the set).",
    )
    option_type: Literal["call", "put"] | None = Field(
        default=None, description="Keep only calls or puts (after ATM selection)."
    )
    sort_by: Literal[
        "expiration",
        "strike",
        "open_interest",
        "volume",
        "implied_volatility",
        "delta",
        "bid",
        "ask",
        "vwap",
    ] = Field(default=DEFAULT_SORT_BY, description="Field to sort by locally (None values last).")
    sort_dir: Literal["asc", "desc"] = Field(default=DEFAULT_SORT_DIR, description="Sort direction.")
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=0,
        description="Rows to return after sorting. 0 returns all filtered contracts.",
    )

    @model_validator(mode="after")
    def _exclusive_window(self) -> FinanceDerivativesOptionsChainQueryParams:
        if self.expiration is not None and (self.dte_min is not None or self.dte_max is not None):
            raise ValueError("expiration is mutually exclusive with dte_min/dte_max; choose one query mode")
        return self


@command("derivatives.options.chain", "期权链：Schwab 唯一合约源 + ConvexValue 补空字段，含窗口/ATM 选择")
class FinanceDerivativesOptionsChainFetcher(
    Fetcher[FinanceDerivativesOptionsChainQueryParams, list[FinanceOptionsChainData]]
):
    """Fetcher for the Schwab-anchored options chain."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceDerivativesOptionsChainQueryParams:
        query = FinanceDerivativesOptionsChainQueryParams(**params)
        # Run the full window/atm/sort/limit validation before any network access.
        build_options_chain_request(
            symbol=query.symbol,
            expiration=query.expiration,
            dte_min=query.dte_min,
            dte_max=query.dte_max,
            atm=query.atm,
            option_type=query.option_type,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceDerivativesOptionsChainQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del credentials
        collector: SourceCollector | None = kwargs.get("collector")
        registry = kwargs.get("registry") or build_default_registry()
        request = build_options_chain_request(
            symbol=query.symbol,
            expiration=query.expiration,
            dte_min=query.dte_min,
            dte_max=query.dte_max,
            atm=query.atm,
            option_type=query.option_type,
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            limit=query.limit,
        )
        records, meta = await fetch_chain_with_enrichment(request, registry=registry, collector=collector)
        return {"records": records, "meta": meta, "request": request}

    @staticmethod
    def transform_data(
        query: FinanceDerivativesOptionsChainQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceOptionsChainData]]:
        del kwargs
        request: OptionsChainRequest = data["request"]
        records: list[dict[str, Any]] = data["records"]
        from openbb_finance.models._transforms import head, sort_records

        ordered = sort_records(records, sort_by=request.sort_by, sort_dir=request.sort_dir)
        limited = head(ordered, request.limit)
        meta: dict[str, Any] = {**data["meta"]}
        meta["filtered"] = len(ordered)
        meta["returned"] = len(limited)
        if len(limited) < len(ordered):
            meta["truncated"] = True
        meta["sort_by"] = request.sort_by
        meta["sort_dir"] = request.sort_dir
        meta["window"] = request.window.meta()
        meta["atm"] = request.atm
        return AnnotatedResult(result=[FinanceOptionsChainData.model_validate(row) for row in limited], metadata=meta)


async def fetch_chain_with_enrichment(
    request: OptionsChainRequest,
    *,
    registry: Any,
    collector: SourceCollector | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Schwab-anchored chain fetch + optional CV field enrichment.

    Returns ``(records_before_sort_limit, meta_extras)``. Schwab failures
    raise ``QueryError`` (single-source route); CV failures are recorded on
    the collector and reported through ``cv_enrichment="failed"``.
    """
    window = request.window
    schwab = registry.get("schwab")
    if schwab is None or not schwab.enabled:
        raise QueryError.from_source(
            "schwab",
            "schwab source is required for derivatives.options.chain but is disabled; "
            "set SCHWAB_API_BASE_URL (and optional SCHWAB_API_KEY)",
        )
    try:
        data = await schwab.fetch_options_chain(
            request.symbol,
            from_date=window.from_date,
            to_date=window.to_date,
            strike_count=request.atm,
        )
    except Exception as exc:
        if collector is not None:
            collector.record_error("schwab", exc)
        raise QueryError.from_exception(exc, source="schwab") from exc
    if collector is not None:
        (collector.record_empty if not data.get("records") else collector.record_success)("schwab")
    records = normalize_schwab_chain_records(data["records"], window=window)
    meta: dict[str, Any] = {
        "total": data["contract_count"],
        "sources_used": ["schwab"],
        "cv_enrichment": "skipped_empty",
    }
    if not records:
        # Empty chain or empty after the local date filter: a successful query
        # with no matching contracts; CV is never contacted.
        return [], meta

    cv_records, cv_status = await _cv_enrichment_records(request.symbol, collector)
    meta["cv_enrichment"] = cv_status
    if cv_status == "success":
        meta["sources_used"].append("convexvalue")
    enriched = apply_cv_enrichment(records, build_cv_enrichment(records, cv_records))

    reference = resolve_reference_price(enriched)
    if reference is None:
        raise QueryError.from_source(
            "schwab",
            f"options.chain data integrity error: no valid underlying_price in the "
            f"{window.from_date.isoformat()}..{window.to_date.isoformat()} window for {request.symbol}",
        )
    meta["atm_reference_price"] = reference
    selected = select_atm_strikes(enriched, atm=request.atm, reference_price=reference)
    if request.option_type:
        selected = [row for row in selected if row["option_type"] == request.option_type]
    return selected, meta


async def _cv_enrichment_records(symbol: str, collector: SourceCollector | None) -> tuple[list[dict[str, Any]], str]:
    """Best-effort CV field enrichment: ``(records, status)`` with status
    ``success`` / ``failed`` / ``disabled``.

    Any failure keeps the Schwab rows untouched and reports the error
    category in logs (never the upstream response body). CV is purely a
    field-filler here, so its failure never terminates the query. The request
    goes through the same plain function the CV Fetcher uses
    (:func:`fetch_cv_chain_rows`), so the collector sees the same per-source
    outcome; enrichment reads the raw flattened rows.
    """
    if not _cv_api_key():
        return [], "disabled"
    try:
        rows = (await fetch_cv_chain_rows(symbol, collector))["records"]
    except Exception as exc:  # noqa: BLE001 — enrichment must never kill the query
        logger.warning("options.chain CV enrichment failed; keeping Schwab records category=%s", type(exc).__name__)
        if collector is not None and not any(detail.source == "convexvalue" for detail in collector.errors):
            # The nested Fetcher's adapter normally records the outcome itself; record here only
            # when it did not (e.g. a replaced extractor), so source_errors lists the failed request once.
            collector.record_error("convexvalue", exc)
        return [], "failed"
    return rows, "success"


def _cv_api_key() -> str:
    """Resolve the ConvexValue API key without raising (env var first, then config)."""
    import os

    key = os.environ.get("CV_API_KEY", "").strip()
    if not key:
        from openbb_finance.config import get_source_config

        key = (get_source_config("convexvalue").api_key or "").strip()
    return key
