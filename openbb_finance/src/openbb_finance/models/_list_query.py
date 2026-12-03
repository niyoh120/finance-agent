"""Shared QueryParams base for list-returning commands.

``limit=None`` means: send no limit upstream and do not truncate locally.
Sort runs in ``transform_data`` through :mod:`openbb_finance.models._transforms`
so the library and the CLI apply identical semantics. Commands declare their
own ``sort_by`` with a ``Literal`` type so ``describe`` lists the choices.
"""

from __future__ import annotations

from typing import Any, Literal

from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

SortDir = Literal["asc", "desc"]

LIMIT_DESCRIPTION = "Max records to return. None sends no limit upstream and does not truncate locally."
#: The single-entity list contract for ``offset`` (the plan: 默认单实体列表分支接受 offset=0): declared on
#: every single-entity list so the CLI signature, ``api.describe`` and the executor agree — ``0`` means
#: "no skip" and is the only accepted value; anything else is a parameter error before any request.
SINGLE_ENTITY_OFFSET_DESCRIPTION = (
    "Accepted as 0 (no skip) for this single-entity list; the command does not page by offset."
)
SINGLE_ENTITY_OFFSET_FIELD = dict(default=0, ge=0, le=0, strict=True, description=SINGLE_ENTITY_OFFSET_DESCRIPTION)
SORT_BY_DESCRIPTION = "Field to sort by locally (applied before limit)."
SORT_DIR_DESCRIPTION = "Sort direction for sort_by (applied locally, before limit). None values always sort last."


class ListQueryParams(QueryParams):
    """Base for list commands: ``limit`` plus a ``sort_dir``."""

    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


# --------------------------------------------------------------------------- #
# Date-window rules (the executor applies the rule a command declares, before any request)
# --------------------------------------------------------------------------- #


def series_window_rule(lookback_days: int) -> dict[str, Any]:
    """A dated *series*: both dates -> a closed interval (reversed = parameter error); a lone
    ``end_date`` looks back *lookback_days* (an end too early for it is a parameter error); a lone
    ``start_date`` reads to UTC today (a future start is a parameter error: no closed window exists)."""
    return {"kind": "series", "lookback": lookback_days}


def day_window_rule() -> dict[str, Any]:
    """A *calendar / snapshot by day*: a lone ``start_date`` means that day (the command fills the
    end itself); only a reversed pair is a parameter error. A future day is a legitimate query."""
    return {"kind": "day"}


# Declared on a QueryParams class as ``window_rule: ClassVar[dict] = series_window_rule(90)``;
# absent = the command is not judged by the executor's window contract.
