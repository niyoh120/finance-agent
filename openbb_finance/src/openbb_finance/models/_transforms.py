"""Shared limit/sort helpers applied in ``transform_data``.

The CLI used to apply limit/sort locally after the Fetcher returned; now these
are QueryParams fields and every command runs the same helpers here, so the
library and the CLI produce identical records.
"""

from __future__ import annotations

from typing import Any, Literal

SortDir = Literal["asc", "desc"]


def tail(records: list[Any], limit: int | None) -> list[Any]:
    """Keep the newest *limit* rows (end of list); ``None`` keeps everything."""
    if limit is None:
        return records
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
    return records[-limit:]


def head(records: list[Any], limit: int | None) -> list[Any]:
    """Keep the first *limit* rows; ``None`` keeps everything."""
    if limit is None:
        return records
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
    return records[:limit]


def _field(record: Any, key: str) -> Any:
    """Read ``key`` from a dict or a pydantic ``Data`` record (``None`` when absent)."""
    if isinstance(record, dict):
        return record.get(key)
    return getattr(record, key, None)


def sort_records(
    records: list[Any],
    *,
    sort_by: str | None,
    sort_dir: SortDir = "asc",
) -> list[Any]:
    """Sort by ``sort_by`` with ``None`` always last, regardless of direction."""
    if not sort_by:
        return records
    with_value = [record for record in records if _field(record, sort_by) is not None]
    without_value = [record for record in records if _field(record, sort_by) is None]
    with_value.sort(key=lambda record: _field(record, sort_by), reverse=(sort_dir == "desc"))
    return with_value + without_value


def truncate_metadata(records_before: list[Any], records_after: list[Any], **extra: Any) -> dict[str, Any]:
    """``returned``/``filtered``/``truncated`` metadata shared by list commands."""
    meta: dict[str, Any] = {"returned": len(records_after), "filtered": len(records_before), **extra}
    if len(records_after) < len(records_before):
        meta["truncated"] = True
    return meta
