"""Shared QueryParams base for list-returning commands.

``limit=None`` means: send no limit upstream and do not truncate locally.
Sort runs in ``transform_data`` through :mod:`openbb_finance.models._transforms`
so the library and the CLI apply identical semantics. Commands declare their
own ``sort_by`` with a ``Literal`` type so ``describe`` lists the choices.
"""

from __future__ import annotations

from typing import Literal

from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

SortDir = Literal["asc", "desc"]

LIMIT_DESCRIPTION = "Max records to return. None sends no limit upstream and does not truncate locally."
SORT_BY_DESCRIPTION = "Field to sort by locally (applied before limit)."
SORT_DIR_DESCRIPTION = "Sort direction for sort_by (applied locally, before limit). None values always sort last."


class ListQueryParams(QueryParams):
    """Base for list commands: ``limit`` plus a ``sort_dir``."""

    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)
