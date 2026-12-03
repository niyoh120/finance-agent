"""ETF search: Eastmoney (default ``mode=search``) or the explicit ``mode=directory`` over the CV ``etf-list``.

``mode=search`` keeps the single-source Eastmoney route (the plan: the plain ETF search is unchanged).
``mode=directory`` fetches the ConvexValue ``etf-list`` snapshot once (17k rows live), filters locally on
the keyword (substring on symbol or name; empty = whole directory), sorts by symbol then name and pages
with ``offset``/``limit`` (``limit=None`` = to the end).
"""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.etf_search import EtfSearchData, EtfSearchQueryParams
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models import _directory
from openbb_finance.models._routed import SINGLE, collector_from, first_source_with_data, resolve_registry
from openbb_finance.models._transforms import require_non_negative_int, require_positive_int_or_none


class FinanceEtfSearchQueryParams(EtfSearchQueryParams):
    """ETF search query."""

    mode: Literal["search", "directory"] = Field(
        default="search",
        description="search (default: Eastmoney) or directory (the whole ConvexValue etf-list snapshot filtered "
        "locally, sorted by symbol then name).",
    )
    limit: int | None = Field(
        default=None,
        description="Max records. directory: after the symbol/name sort (None = to the end); search: applied to the "
        "source's order.",
    )
    offset: int = Field(
        default=0, ge=0, description="Rows to skip (directory: after sorting; search: within the source's order)."
    )


class FinanceEtfSearchData(EtfSearchData):
    """Finance ETF search data."""

    source: str | None = Field(default=None, description="Selected data source.")


@command("etf.search", "ETF 搜索（单源：eastmoney；mode=directory 读取 CV ETF 目录）")
class FinanceEtfSearchFetcher(Fetcher[FinanceEtfSearchQueryParams, list[FinanceEtfSearchData]]):
    """Fetcher for ETF search data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfSearchQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceEtfSearchQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfSearchQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> Any:
        del credentials
        registry = resolve_registry(kwargs)
        collector = collector_from(kwargs)
        if query.mode == "directory":
            return await _read_directory(registry, query, collector)
        rows = await first_source_with_data(
            registry.ordered_by_names(["eastmoney"]),
            "fetch_etf_search",
            query.query or "",
            collector=collector,
            mode=SINGLE,
        )
        return list(rows)[query.offset : None if query.limit is None else query.offset + query.limit]

    @staticmethod
    def transform_data(
        query: FinanceEtfSearchQueryParams,
        data: Any,
        **kwargs: Any,
    ) -> Any:
        del kwargs
        if isinstance(data, dict):
            records = [FinanceEtfSearchData.model_validate(item) for item in data["rows"]]
            return AnnotatedResult(result=records, metadata=dict(data["meta"]))
        return [FinanceEtfSearchData.model_validate(item) for item in data]


async def _read_directory(registry: Any, query: FinanceEtfSearchQueryParams, collector: Any) -> dict[str, Any]:
    from openbb_finance.errors import QueryError

    source = next((s for s in registry.ordered_by_names(["convexvalue"]) if hasattr(s, "fetch_directory")), None)
    if source is None:
        raise QueryError.from_source(
            "convexvalue", "convexvalue is not enabled; mode=directory needs it (configure the API key)"
        )
    try:
        snapshot, coverage_meta = await _directory.read_directory_snapshot(source, "etf", collector=collector)
    except Exception as exc:  # noqa: BLE001
        raise QueryError.from_exception(exc, source="convexvalue") from exc
    rows = _directory.filter_directory(snapshot, query.query, is_symbol=False)
    page_rows, meta = _directory.slice_directory(
        rows, offset=query.offset, limit=query.limit, complete=not coverage_meta.get("truncated")
    )
    meta.update(coverage_meta)  # a snapshot with malformed rows says so (coverage + truncated + total unknown)
    return {"rows": page_rows, "meta": meta}


__all__ = ["FinanceEtfSearchData", "FinanceEtfSearchFetcher", "FinanceEtfSearchQueryParams"]
