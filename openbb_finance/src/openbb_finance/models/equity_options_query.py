"""Free-form SQL against the ConvexValue options_snapshots DuckDB table.

CV's /query endpoint enforces `only SELECT and WITH queries are allowed`
server-side (DDL/DML/DESCRIBE are rejected with HTTP 400), so we pass SQL
straight through without a local allowlist. Use this for cross-contract
aggregations that /chains (single-symbol, per-contract) and /screen
(cross-symbol filtering without aggregation) cannot express: GEX/DEX
rankings, term structure, market-wide PCR, max pain, OI concentration.

Each result row becomes one ``Data`` record whose columns are the SQL output
(dynamic schema); server counts and truncation flags ride in metadata. Empty
strings are meaningful values here (an expression can produce them on
purpose) and are preserved by the CLI envelope.
"""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.sources import convexvalue as cv


class FinanceOptionsQueryQueryParams(QueryParams):
    """Read-only SQL query against options_snapshots."""

    sql: str = Field(
        description=(
            "Read-only SELECT or WITH query against the options_snapshots table. DDL/DML are rejected server-side."
        )
    )
    max_rows: int = Field(default=5000, ge=1, le=50000, description="Result row cap (server-side).")


class FinanceOptionsQueryData(Data):
    """One row of a /query result; columns are dynamic (depend on SQL)."""

    model_config = {"extra": "allow"}


@command(
    "derivatives.options.query",
    "期权自由 SQL 聚合查询（ConvexValue /query，DuckDB 只读）；每个结果行一条记录，列为动态列",
    dynamic_schema=True,
    keep_empty_strings=True,
)
class FinanceOptionsQueryFetcher(Fetcher[FinanceOptionsQueryQueryParams, list[FinanceOptionsQueryData]]):
    """Fetcher for ConvexValue /query (one dynamic-column record per row)."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceOptionsQueryQueryParams:
        return FinanceOptionsQueryQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceOptionsQueryQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del credentials
        collector: SourceCollector | None = kwargs.get("collector")
        try:
            raw = await cv.fetch_query(query.sql, max_rows=query.max_rows)
        except Exception as exc:
            if collector is not None:
                collector.record_error("convexvalue", exc)
            raise
        if collector is not None:
            (collector.record_empty if not raw.get("rows") else collector.record_success)("convexvalue")
        return raw

    @staticmethod
    def transform_data(
        query: FinanceOptionsQueryQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceOptionsQueryData]]:
        del query, kwargs
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise cv.ConvexValueError("ConvexValue query returned unexpected response shape")
        rows: list[Any] = data["rows"]
        # Every result row must be an object; anything else is a malformed response (query failure),
        # never silently dropped (the row count in metadata must match the records).
        bad = [row for row in rows if not isinstance(row, dict)]
        if bad:
            raise cv.ConvexValueError(f"ConvexValue query returned {len(bad)} malformed row(s)")
        records = [FinanceOptionsQueryData.model_validate(row) for row in rows]
        meta = {
            "returned": len(records),
            "row_count": int(data.get("row_count", len(rows))),
            "truncated": bool(data.get("truncated", False)),
            "elapsed_ms": data.get("elapsed_ms"),
        }
        return AnnotatedResult(result=records, metadata=meta)
