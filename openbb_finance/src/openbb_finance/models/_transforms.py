"""Shared limit/sort helpers applied in ``transform_data``.

The CLI used to apply limit/sort locally after the Fetcher returned; now these
are QueryParams fields and every command runs the same helpers here, so the
library and the CLI produce identical records.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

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


def sort_rows_standard(
    rows: list[dict[str, Any]], model: Any, sort_by: str, sort_dir: SortDir = "asc"
) -> list[dict[str, Any]]:
    """Sort raw provider rows by a **standard** field name with ``None`` always last.

    The sort key is read through ``model`` (the row validated and dumped with its standard names), so
    an upstream camelCase or aliased key (``dateAdded`` -> ``date_added``, ``freeFloat`` ->
    ``free_float``) sorts on the normalized value, and numbers compare numerically instead of as text.
    ``bool`` sorts after numbers; anything else compares as text. Rows the model cannot validate sort
    last among the ``None`` group (they are still returned; validation reports them later).
    """
    if not sort_by:
        return rows

    def key(row: dict[str, Any]) -> tuple[int, int, Any]:
        try:
            value = model.model_validate(row).model_dump().get(sort_by)
        except Exception:  # noqa: BLE001 — an invalid row sorts last, the caller decides its fate
            return (2, 0, "")
        if value is None:
            return (1, 0, "")
        if isinstance(value, bool):
            return (0, 1, str(value))
        if isinstance(value, (int, float)):
            return (0, 0, value)
        return (0, 1, str(value))

    ordered = sorted(rows, key=key, reverse=(sort_dir == "desc"))
    # ``reverse`` would put the None group first for desc: re-split so None stays last either way.
    valued = [r for r in ordered if key(r)[0] == 0]
    rest = [r for r in ordered if key(r)[0] != 0]
    return valued + rest


def require_bounded_limit(value: Any, *, default: int, maximum: int) -> int:
    """``limit`` for a paged command: a real integer in ``[1, maximum]``, or the default.

    ``None`` (omitted, or explicitly passed) takes ``default``: the cap can never be lifted, so a
    JSON batch query cannot ask for "everything". Runs on the raw params in ``transform_query``
    because pydantic would coerce ``True`` to 1 and ``"5"`` to 5 before the model sees them.
    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"limit must be a positive integer, got {value!r}")
    if value > maximum:
        raise ValueError(f"limit must be <= {maximum}, got {value}")
    return value


def require_non_negative_int(value: Any, *, name: str) -> int:
    """``offset`` must be a real non-negative integer (a bool is rejected like for ``limit``)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    return value


def page_window(total: int, *, offset: int, limit: int | None) -> tuple[int, int]:
    """The slice ``[start, end)`` of a *total*-row result for ``offset``/``limit``.

    ``limit=None`` reads to the end. ``offset`` past the end is an empty window, never an error.
    """
    start = min(offset, total)
    end = total if limit is None else min(total, start + limit)
    return start, end


def page_metadata(
    total: int,
    start: int,
    end: int,
    *,
    offset: int,
    limit: int | None,
    max_offset: int | None = None,
    truncated: bool = False,
) -> dict[str, Any]:
    """``_meta.page``: where this answer sits in the full result and whether more rows follow.

    ``has_more`` means "a next page exists **and can be requested**": with ``max_offset`` (the
    command's offset bound) a row beyond ``max_offset + limit`` sits past every page the validator
    accepts, so it is reported as no-more instead of pointing at a request that would be refused.

    ``truncated`` (the read stopped at a request budget or a page cap) means rows exist upstream
    that were never read: ``total`` becomes ``None`` and one more page is possible **only** when
    its offset is still inside the validator's bound.
    """
    more = end < total
    if truncated:
        more = True
        total = None  # the full count is unknown without reading further
    if more and max_offset is not None and offset + (limit or 0) > max_offset:
        more = False  # every remaining row sits past the reachable offsets
    return {"offset": offset, "limit": limit, "returned": end - start, "total": total, "has_more": more}


def require_positive_int_or_none(value: Any, *, name: str) -> int | None:
    """``limit`` must be a real positive integer or None.

    Pydantic coerces ``True`` to ``1`` (and ``"5"`` to ``5``); a JSON batch
    query must not be able to send a boolean upstream, so the check runs in
    ``transform_query`` and fails as a parameter error before any request.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer or None, got {value!r}")
    return value


_CONTAINERS = (dict, list, tuple, set)


def _allows_container(annotation: Any) -> bool:
    """True when *annotation* may legitimately hold an object/array."""
    if annotation is Any:
        return True
    args = get_args(annotation)
    if not args:
        return annotation in (dict, list)
    return any(_allows_container(arg) for arg in args)


def record_fields(model: type, row: dict[str, Any]) -> dict[str, Any]:
    """Fields of *model* taken from *row*, keeping the row's ``_meta`` (e.g. ``duplicates``).

    A provider cell that arrived as an object/array where the model declares a
    scalar reads as missing (``None``; ``""`` for a required text field): one
    malformed cell must not fail the whole command. The adapters coerce their
    own cells first — this is the last line of defence at the model boundary.
    """
    fields: dict[str, Any] = {}
    for name, field in model.model_fields.items():
        value = row.get(name)
        if isinstance(value, _CONTAINERS) and not _allows_container(field.annotation):
            value = None
        if value is None and field.annotation is str:
            value = ""  # a required text field (e.g. world-news url): empty means "absent"
        fields[name] = value
    if row.get("_meta"):
        fields["_meta"] = dict(row["_meta"])
    return fields


def truncate_metadata(records_before: list[Any], records_after: list[Any], **extra: Any) -> dict[str, Any]:
    """``returned``/``filtered``/``truncated`` metadata shared by list commands."""
    meta: dict[str, Any] = {"returned": len(records_after), "filtered": len(records_before), **extra}
    if len(records_after) < len(records_before):
        meta["truncated"] = True
    return meta


def blank_to_none(value: Any) -> Any:
    """A blank selector (``""``, ``"   ``) is the selector not being given: normalized to ``None`` so
    every later check (has-symbol routing, forced paging, cross-market limit) sees one truth."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


#: Standard fields whose value is a NAME (a legal, display or institution name): an identity rule
#: may accept a row that merely carries one of their keys, leaving the value's well-typedness to
#: the model. Identifier fields (CIK, symbol, dates) never appear here.
NAME_ALIASED_FIELDS = frozenset({"name", "legal_name", "holder_name", "investor_name"})
