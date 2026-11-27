"""Shared extraction/transform helpers for ConvexValue/FMP list commands.

Every CV list command (statements, estimates, insider, government, filings,
holdings) follows the same shape: one FMP endpoint, no upstream limit unless
the caller sets one, local sort + head-truncate, ``returned``/``filtered``/
``truncated`` metadata, and per-source collector bookkeeping. Keeping those
steps here means each Fetcher only declares its endpoint and parameter mapping.
"""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data

from openbb_finance.collector import SourceCollector
from openbb_finance.models._transforms import head, sort_records, truncate_metadata
from openbb_finance.sources import convexvalue as cv


async def fetch_fmp_collected(endpoint: str, collector: SourceCollector | None, **params: Any) -> list[dict[str, Any]]:
    """Call ``cv.fetch_fmp`` and record the outcome on *collector* when present."""
    try:
        rows = await cv.fetch_fmp(endpoint, **params)
    except Exception as exc:
        if collector is not None:
            collector.record_error("convexvalue", exc)
        raise
    if collector is not None:
        (collector.record_empty if not rows else collector.record_success)("convexvalue")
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
