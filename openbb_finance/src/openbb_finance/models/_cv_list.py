"""Shared extraction/transform helpers for ConvexValue/FMP list commands.

Every CV list command (statements, estimates, insider, government, filings,
holdings) follows the same shape: one FMP endpoint, no upstream limit unless
the caller sets one, local sort + head-truncate, ``returned``/``filtered``/
``truncated`` metadata, and per-source collector bookkeeping. Keeping those
steps here means each Fetcher only declares its endpoint and parameter mapping.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data

from openbb_finance.collector import SourceCollector
from openbb_finance.models._coverage import SourceCoverage
from openbb_finance.models._transforms import head, sort_records, truncate_metadata


async def fetch_fmp_collected(
    endpoint: str,
    collector: SourceCollector | None,
    *transform: Callable[[dict[str, Any]], dict[str, Any]],
    coverage: SourceCoverage | None = None,
    **params: Any,
) -> list[dict[str, Any]]:
    """One CV list request for the legacy single-read fetchers (statements, estimates, ETF holdings):
    the same path as :func:`openbb_finance.models._fmp.cv_rows_snapshot` — through the snapshot driver,
    with the caller's coverage when it has one (the caller then records it at result time) or a
    private one recorded here by the shared recorder."""
    from openbb_finance.models._coverage import SourceCoverage as _Coverage
    from openbb_finance.models._coverage import record_coverage
    from openbb_finance.models._fmp import cv_rows
    from openbb_finance.models._fmp_paging import read_snapshot

    coverage = coverage if coverage is not None else _Coverage("convexvalue")
    rows = await read_snapshot(
        lambda: cv_rows(endpoint, collector, *transform, **params), coverage=coverage, scope=endpoint
    )
    # Recorded here, once, whatever coverage object was used: the caller only publishes it.
    record_coverage(collector, coverage, rows)
    return rows


def finalize_list(
    data: list[dict[str, Any]],
    data_cls: type[Data],
    *,
    sort_by: str | None,
    sort_dir: str,
    limit: int | None,
    **extra_meta: Any,
) -> AnnotatedResult[list[Data]]:
    """Validate, sort (None last), head-truncate to *limit*, and attach list metadata.

    Records are validated *before* sorting so ``sort_by`` sees the model's field
    names (HTTP rows use aliases such as ``filingDate``/``date``).
    """
    records = [data_cls.model_validate(row) for row in data]
    rows = sort_records(records, sort_by=sort_by, sort_dir=sort_dir)
    limited = head(rows, limit)
    meta = truncate_metadata(rows, limited, **extra_meta)
    if sort_by:
        meta["sort_by"] = sort_by
        meta["sort_dir"] = sort_dir
    return AnnotatedResult(result=limited, metadata=meta)
