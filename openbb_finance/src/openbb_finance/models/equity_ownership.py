"""Institutional ownership from ConvexValue /fmp/stable/institutional-ownership/*.

Commands: ``equity.ownership.institutional``, ``equity.ownership.holders``,
``equity.ownership.form-13f``, ``equity.ownership.filings``.

| command | CV path | meaning |
|---|---|---|
| ``institutional`` | ``symbol-positions-summary`` | per-stock totals (investors, 13F shares, positions, put/call) |
| ``holders`` | ``extract-analytics/holder`` | per-holder analytics of one stock (server-paginated, 100/page) |
| ``form-13f`` | ``extract`` | one institution's holdings for a period (server-paginated, 30/page) |
| ``filings`` | ``latest`` (default) / ``dates`` | 13F-HR filing list; ``dates`` per CIK; ``latest`` allows no ticker |

``year`` / ``quarter`` select the **fiscal period** (calendar). ``institutional`` / ``holders``
accept only a COMPLETE year+quarter (a half-specified one is a parameter error; both missing reads
the most recent ended quarter — the summary/extract endpoints answered 502 for one, live 2026-11-30).
``form-13f`` accepts a complete period, a lone year, a lone quarter, or none — any missing part is
resolved through the CIK's date directory (its latest matching entry). ``filings`` takes its period
only with ``dates=True`` (the same directory, filtered along the given dimension — a lone year keeps
its quarters); the ``latest`` feed has no period filter and accepts no year/quarter.
"""

from __future__ import annotations

import json as _json
import re
from collections.abc import Callable
from datetime import date as dateType
from datetime import datetime, timezone
from datetime import datetime as datetimeType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.company_filings import CompanyFilingsData
from openbb_core.provider.standard_models.equity_ownership import EquityOwnershipData
from openbb_core.provider.standard_models.form_13FHR import Form13FHRData
from openbb_core.provider.standard_models.institutional_ownership import InstitutionalOwnershipData
from pydantic import Field, TypeAdapter, ValidationError, field_validator, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models import _fmp
from openbb_finance.models import _fmp_paging as paging
from openbb_finance.models._coverage import (
    ExtractedRows,
    SourceCoverage,
    extracted_page,
    extraction_metadata,
    record_coverage,
)
from openbb_finance.models._fmp import (
    LIMIT_DESCRIPTION,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
    MalformedDirectoryError,
    cv_rows,
    field_check,
    merge_aliases,
    model_keys,
    read_period_directory,
    require_period_params,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._routed import collector_from
from openbb_finance.models._transforms import (
    SortDir,
    require_bounded_limit,
    require_non_negative_int,
    sort_rows_standard,
)
from openbb_finance.models._windows import utc_instant
from openbb_finance.sources import convexvalue as cv

DEFAULT_LIMIT = paging.DEFAULT_CROSS_MARKET_LIMIT
MAX_LIMIT = paging.MAX_CROSS_MARKET_LIMIT
MAX_OFFSET = paging.MAX_OFFSET


def latest_ended_quarter(now: datetime | None = None) -> tuple[int, int]:
    """The most recent UTC calendar quarter that has **ended** (on 2026-11-30 -> 2026 Q3)."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    year, quarter = current.year, (current.month - 1) // 3 + 1
    if current.month in (1, 2, 3):  # Q1 just started: the ended quarter is Q4 of last year
        return year - 1, 4
    return year, quarter - 1


#: Sentinel: a lone year or quarter — resolved through the dates directory, never guessed.
_HALF_SPECIFIED = ("half", 0)


def resolve_period(year: int | None, quarter: int | None) -> tuple[int, int] | None:
    """``None`` when both are missing (the caller takes the latest ended quarter); a half-specified period is
    resolved by :func:`resolve_period_from_directory` through ``institutional-ownership/dates``."""
    if year is None and quarter is None:
        return None
    if year is None or quarter is None:
        return _HALF_SPECIFIED
    return year, quarter


async def resolve_period_from_directory(
    cik: str, year: int | None, quarter: int | None, coverage: SourceCoverage, collector: SourceCollector | None
) -> tuple[int, int]:
    """Resolve a 13F period against ``institutional-ownership/dates`` for *cik* through the shared
    :class:`PeriodDirectory` reader: the latest entry matching the given dimension(s). A directory
    with nothing valid is a reported failure; no match is a ``LookupError`` the caller turns into an
    empty success (the lookup is auxiliary: its success never stands in for the main data)."""
    directory = await read_period_directory(
        lambda: cv_rows("institutional-ownership/dates", collector, cik=cik),
        coverage=coverage,  # the *caller's* directory coverage: its gaps are re-attached to the main result
        scope="institutional-ownership/dates",
    )
    directory.require_usable()
    latest = directory.latest(year=year, quarter=quarter)
    if latest is None:
        raise LookupError(
            f"no 13F period {('in ' + str(year)) if year is not None else ''}"
            f"{' quarter ' + str(quarter) if quarter is not None else ''} for CIK {cik}".replace("  ", " ")
        )
    return latest


#: Upstream markers of a genuinely missing percentage (printed as text): a legitimate ``None``.
_PERCENT_MISSING = frozenset({"", "NA", "N/A", "-", "--"})


def _is_percent_missing(value: Any) -> bool:
    """The one missing-value predicate for percentages — used by the model validator (``_percent``)
    and by the alias merge alike, so the two never disagree on what "absent" means."""
    return value is None or (isinstance(value, str) and value.strip().upper() in _PERCENT_MISSING)


def _percent(value: Any) -> Any:
    """Upstream percentages are points (``66.49``); the standard models document normalized fractions.

    ``0`` stays ``0.0``; an explicit ``None`` or a supported missing marker is ``None`` (a legitimate
    absence); anything else that will not parse — a list, an object, ``"garbage"`` text, a bool —
    raises, and the row is malformed at the shared per-row boundary (never a silent ``None``)."""
    if _is_percent_missing(value):
        return None
    if isinstance(value, bool):
        raise ValueError(f"percentage is a bool: {value!r}")
    try:
        return float(value) / 100.0
    except (TypeError, ValueError) as exc:
        raise ValueError(f"percentage is not a number: {value!r}") from exc


# --------------------------------------------------------------------------- #
# equity.ownership.institutional
# --------------------------------------------------------------------------- #


class FinanceInstitutionalOwnershipQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    year: int | None = Field(
        default=None,
        ge=1993,
        description="Calendar year of the 13F period. Give quarter too; both omitted = the latest ended UTC "
        "quarter. A lone year or quarter is a parameter error (the upstream rejects a half-specified period).",
    )
    quarter: int | None = Field(default=None, ge=1, le=4, description="Calendar quarter 1-4. Give year too.")

    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)

    @model_validator(mode="after")
    def _period(self):
        period = resolve_period(self.year, self.quarter)
        if period is _HALF_SPECIFIED:
            # Keyed on a stock: there is no institution CIK to resolve a lone year / quarter against the
            # dates directory, so a half-specified period is a parameter error (the plan's rule).
            raise ValueError("year and quarter must be given together")
        return self


class FinanceInstitutionalOwnershipData(InstitutionalOwnershipData):
    """Per-stock institutional ownership totals for one 13F period."""

    __alias_dict__ = {
        "symbol": "symbol",
        "period_ending": "date",
        "cik": "cik",
        "ownership_percent": "ownershipPercent",
        "last_ownership_percent": "lastOwnershipPercent",
        "ownership_percent_change": "changeInOwnershipPercentage",
    }

    date: dateType | None = Field(default=None, description="End of the 13F reporting period (standard model key).")
    period_ending: dateType | None = Field(default=None, description="End of the 13F reporting period.")
    symbol: str | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)
    investors_holding: int | None = Field(default=None)
    last_investors_holding: int | None = Field(default=None)
    investors_holding_change: int | None = Field(default=None)
    number_of_13f_shares: int | float | None = Field(default=None)
    last_number_of_13f_shares: int | float | None = Field(default=None)
    number_of_13f_shares_change: int | float | None = Field(default=None)
    total_invested: int | float | None = Field(default=None)
    last_total_invested: int | float | None = Field(default=None)
    total_invested_change: int | float | None = Field(default=None)
    ownership_percent: float | None = Field(
        default=None, description="Institutional ownership as a normalized fraction."
    )
    last_ownership_percent: float | None = Field(default=None)
    ownership_percent_change: float | None = Field(default=None)
    new_positions: int | None = Field(default=None)
    last_new_positions: int | None = Field(default=None)
    new_positions_change: int | None = Field(default=None)
    increased_positions: int | None = Field(default=None)
    last_increased_positions: int | None = Field(default=None)
    increased_positions_change: int | None = Field(default=None)
    closed_positions: int | None = Field(default=None)
    last_closed_positions: int | None = Field(default=None)
    closed_positions_change: int | None = Field(default=None)
    reduced_positions: int | None = Field(default=None)
    last_reduced_positions: int | None = Field(default=None)
    reduced_positions_change: int | None = Field(default=None)
    total_calls: int | None = Field(default=None)
    last_total_calls: int | None = Field(default=None)
    total_calls_change: int | None = Field(default=None)
    total_puts: int | None = Field(default=None)
    last_total_puts: int | None = Field(default=None)
    total_puts_change: int | None = Field(default=None)
    put_call_ratio: float | None = Field(default=None)
    last_put_call_ratio: float | None = Field(default=None)
    put_call_ratio_change: float | None = Field(default=None)

    @field_validator(
        "ownership_percent", "last_ownership_percent", "ownership_percent_change", mode="before", check_fields=False
    )
    @classmethod
    def _norm(cls, value: Any) -> Any:
        return _percent(value)

    ownership_points_change: float | None = Field(
        default=None,
        description="Absolute change in ownership over the period in percentage points "
        "(upstream ``changeInOwnership``; distinct from ``ownership_percent_change``, the relative change).",
    )


@command("equity.ownership.institutional", "机构持仓汇总（ConvexValue/FMP symbol-positions-summary）")
class FinanceInstitutionalOwnershipFetcher(
    Fetcher[FinanceInstitutionalOwnershipQueryParams, list[FinanceInstitutionalOwnershipData]]
):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceInstitutionalOwnershipQueryParams:
        from openbb_finance.models._transforms import require_positive_int_or_none

        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceInstitutionalOwnershipQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceInstitutionalOwnershipQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        year, quarter = resolve_period(query.year, query.quarter) or latest_ended_quarter()
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        rows = await paging.read_snapshot(
            lambda: cv_rows(
                "institutional-ownership/symbol-positions-summary",
                collector,
                _positions_row,  # the upstream's ``ownership`` is the model's ``ownershipPercent``
                symbol=query.symbol,
                year=year,
                quarter=quarter,
            ),
            coverage=coverage,
            scope="institutional-ownership/symbol-positions-summary",
        )
        _fail_if_nothing(coverage, rows)
        return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceInstitutionalOwnershipQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceInstitutionalOwnershipData]]:
        del kwargs
        records = [FinanceInstitutionalOwnershipData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# equity.ownership.holders
# --------------------------------------------------------------------------- #


class FinanceHoldersQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    year: int | None = Field(
        default=None,
        ge=1,
        description="Calendar year of the 13F period. Give quarter too; both omitted = the latest ended UTC "
        "quarter. A lone year or quarter is a parameter error (the upstream rejects a half-specified period).",
    )
    quarter: int | None = Field(default=None, ge=1, le=4, description="Calendar quarter 1-4. Give year too.")

    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Max records after paging; default {DEFAULT_LIMIT}, cap {MAX_LIMIT}.",
    )
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET, description="Rows to skip.")
    sort_by: Literal["filing_date", "symbol", "shares_number", "market_value"] = Field(
        default="filing_date", description=SORT_BY_DESCRIPTION
    )
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)

    @model_validator(mode="after")
    def _period(self):
        period = resolve_period(self.year, self.quarter)
        if period is _HALF_SPECIFIED:
            # Keyed on a stock: there is no institution CIK to resolve a lone year / quarter against the
            # dates directory, so a half-specified period is a parameter error (the plan's rule).
            raise ValueError("year and quarter must be given together")
        return self


class FinanceHoldersData(EquityOwnershipData):
    """Per-holder analytics of one stock for one 13F period."""

    __alias_dict__ = {
        "security_type": "typeOfSecurity",
        "sic_industry": "industryTitle",
        "weight_previous": "lastWeight",
        "weight_change": "changeInWeight",
        "weight_change_percent": "changeInWeightPercentage",
        "market_value_previous": "lastMarketValue",
        "market_value_change": "changeInMarketValue",
        "market_value_change_percent": "changeInMarketValuePercentage",
        "shares_previous": "lastSharesNumber",
        "shares_change": "changeInSharesNumber",
        "shares_change_percent": "changeInSharesNumberPercentage",
        "ownership_previous": "lastOwnership",
        "ownership_change": "changeInOwnership",
        "ownership_change_percent": "changeInOwnershipPercentage",
        "performance_percent": "performancePercentage",
        "performance_previous": "lastPerformance",
        "performance_change": "changeInPerformance",
        "filing_date": "filingDate",
        "period_ending": "periodEnding",
        "investor_name": "investorName",
        "holder_name": "holderName",
    }

    investor_name: str | None = Field(default=None, description="Investing entity (the holder).")
    date: dateType | None = Field(default=None, description="End of the 13F reporting period (standard model key).")
    period_ending: dateType | None = Field(default=None, description="End of the 13F reporting period.")
    filing_date: dateType | None = Field(default=None)
    symbol: str | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)
    security_name: str | None = Field(default=None)
    holder_name: str | None = Field(default=None, description="Holder name when the upstream prints one.")
    security_type: str | None = Field(default=None)
    security_cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    shares_type: str | None = Field(default=None)
    put_call_share: str | None = Field(default=None)
    investment_discretion: str | None = Field(default=None)
    sic_industry: str | None = Field(default=None)
    weight: float | None = Field(default=None, description="Weight in the holder's portfolio (normalized fraction).")
    weight_previous: float | None = Field(default=None)
    weight_change: float | None = Field(default=None)
    weight_change_percent: float | None = Field(default=None)
    market_value: int | float | None = Field(default=None)
    market_value_previous: int | float | None = Field(default=None)
    market_value_change: int | float | None = Field(default=None)
    market_value_change_percent: float | None = Field(default=None)
    shares_number: int | float | None = Field(default=None)
    shares_previous: int | float | None = Field(default=None)
    shares_change: int | float | None = Field(default=None)
    shares_change_percent: float | None = Field(default=None)
    quarter_end_price: float | None = Field(default=None)
    avg_price_paid: float | None = Field(default=None)
    is_new: bool | None = Field(default=None)
    is_sold_out: bool | None = Field(default=None)
    ownership: float | None = Field(default=None, description="Ownership stake (normalized fraction); 0 is kept.")
    ownership_previous: float | None = Field(default=None)
    ownership_change: float | None = Field(default=None)
    ownership_change_percent: float | None = Field(default=None)
    holding_period: int | None = Field(default=None)
    first_added: dateType | None = Field(default=None)
    performance: float | None = Field(default=None)
    performance_percent: float | None = Field(default=None)
    performance_previous: float | None = Field(default=None)
    performance_change: float | None = Field(default=None)
    is_counted_for_performance: bool | None = Field(default=None)

    @field_validator(
        "weight",
        "weight_previous",
        "weight_change",
        "weight_change_percent",
        "market_value_change_percent",
        "shares_change_percent",
        "ownership",
        "ownership_previous",
        "ownership_change",
        "ownership_change_percent",
        "performance_percent",
        mode="before",
        check_fields=False,
    )
    @classmethod
    def _norm(cls, value: Any) -> Any:
        return _percent(value)


def _positions_row(row: dict[str, Any]) -> dict[str, Any]:
    """``symbol-positions-summary`` row -> the model's alias keys: the upstream prints ``ownership``
    where the model validates ``ownershipPercent`` (and ``lastOwnership`` / ``changeInOwnership``
    likewise); mapped here so the model's percentage validator judges them (a list / object / garbage
    text is a malformed row, never a silent ``None``)."""
    # Every group of upstream keys that names one fact is merged into the model's alias key through
    # the shared merge: each raw value is type-checked first (a list / object / bool where a number
    # belongs is a malformed row whatever alias it arrived under), then the values must agree, then
    # one key survives — so no alias is ever left behind as an unvalidated extra.
    model = FinanceInstitutionalOwnershipData
    # Each group's accepted keys = every name the model would answer to (model_keys) plus the
    # upstream names the model does not know; the model's missing markers are applied before the
    # numeric check, so a legitimate "N/A" is an absence, never a malformed number.
    out = dict(row)
    for field, extra, target in (
        ("ownership_percent", ("ownership",), "ownershipPercent"),
        ("last_ownership_percent", ("lastOwnership",), "lastOwnershipPercent"),
        ("ownership_percent_change", (), "ownershipPercentChange"),
        ("ownership_points_change", ("changeInOwnership",), "ownershipPointsChange"),
    ):
        keys = tuple(dict.fromkeys(model_keys(model, field) + extra))
        out = merge_aliases(out, target, keys, check=_number, missing=_PERCENT_MISSING)
    return out


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"number expected, got {type(value).__name__}: {value!r}")
    return float(value)  # ValueError -> malformed


#: Upstream names the holders model does not know (one per standard field), merged alongside the
#: model's own keys so a printed alias never survives as an unvalidated extra.
_HOLDERS_UPSTREAM: dict[str, tuple[str, ...]] = {
    "weight": ("weightPercentage",),
    "holder_name": ("holder",),  # the analytics feed's own key for the holder's name
    "investor_name": ("name",),
    "security_name": ("nameOfSecurity",),
    "security_cusip": ("cusip",),
    "sic_industry": ("industryTitle",),
}

#: The holders fields whose model validator normalizes percentage points -> fractions; the merge
#: only type-checks their raw value and leaves the conversion to the model.
_HOLDERS_PERCENT_FIELDS = frozenset(
    {
        "weight",
        "weight_previous",
        "weight_change",
        "weight_change_percent",
        "market_value_change_percent",
        "shares_change_percent",
        "ownership",
        "ownership_previous",
        "ownership_change",
        "ownership_change_percent",
        "performance_percent",
    }
)
#: Date fields: a date (ISO text) or a missing marker; anything else is a malformed value.
_HOLDERS_DATE_FIELDS = frozenset({"period_ending", "filing_date", "date"})


#: The spellings an upstream class field may print for "no class" (an empty cell, or the feed's
#: missing markers) — anything else a model enum judges.
_ABSENT_CLASS = frozenset({None, "", "NA", "N/A", "-", "--"})

_date_adapter = TypeAdapter(dateType)


_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:[0-5]\d(?::[0-5]\d(?:\.\d+)?)?)(Z|z|[+-]\d{2}:[0-5]\d)?$")


def _accept_stamp(value: Any) -> Any:
    """A filing acceptance stamp validates in full and normalizes to UTC: the same aware instant
    feeds the public record and the same-day sort, and a malformed stamp is a malformed row
    (never a silent null that slips into a complete total). The grammar is explicit — ``T`` or a
    space separator, two-digit minutes and seconds, an offset whose minute part stays below 60 —
    because ``fromisoformat`` alone would accept an arbitrary separator and roll ``+01:99`` over."""
    text = str(value).strip()
    match = _STAMP_RE.match(text)
    if match is None:
        raise ValueError(f"acceptance stamp does not parse: {value!r}")
    date_part, time_part, offset = match.groups()
    if offset in ("Z", "z"):
        offset = "+00:00"
    try:
        parsed = datetimeType.fromisoformat(f"{date_part}T{time_part}{offset or ''}")
    except ValueError as exc:  # an out-of-range day / hour (the grammar alone cannot check those)
        raise ValueError(f"acceptance stamp does not parse: {value!r}") from exc
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _date_text(value: Any) -> Any:
    """A date printed as text is validated in full (``2025-06-30garbage`` or an impossible time
    dies — never truncated into a valid-looking day) and normalized to its calendar-day ISO, so
    equivalent spellings compare equal inside an alias group and across pages."""
    if isinstance(value, (list, dict, bool)):
        raise ValueError(f"date expected, got {type(value).__name__}: {value!r}")
    if isinstance(value, str):
        text = value.strip()
        try:
            return dateType.fromisoformat(text).isoformat()
        except ValueError:
            pass
        # ``datetime.fromisoformat`` accepts any single character as the date/time separator, which
        # would wave a malformed print (``2025-06-30X00:00:00``) through as a valid day. The
        # separator must be ``T`` or one space — the two spellings the standard model accepts.
        parts = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](.+)$", text)
        if parts is None:
            raise ValueError(f"date does not parse: {value!r}")
        try:
            return datetimeType.fromisoformat(parts.group(1) + "T" + parts.group(2)).date().isoformat()
        except ValueError as exc:
            raise ValueError(f"date does not parse: {value!r}") from exc
    # A number or a date object validates through the standard date type itself (pydantic's own
    # numeric rules: a millisecond value parses, a garbage number dies) and normalizes to its ISO
    # day, so every spelling compares equal inside an alias group and across pages.
    try:
        return _date_adapter.validate_python(value).isoformat()
    except ValidationError as exc:
        raise ValueError(f"date does not parse: {value!r}") from exc


def holders_row(row: dict[str, Any]) -> dict[str, Any]:
    """``extract-analytics/holder`` row -> the model's validation-alias keys.

    Every standard field of the holders model is one alias group: the model's own keys plus the
    upstream names it does not know, merged through :func:`merge_aliases` (each raw value
    type-checked first — a percentage a number, a date an ISO text, anything a scalar — conflicts
    refused, one key surviving under the model's validation alias). Key order in the JSON can no
    longer decide which value wins; the model's validators do the points -> fractions conversion.
    """
    model = FinanceHoldersData
    out = dict(row)
    for field in model.model_fields:
        keys = tuple(dict.fromkeys(model_keys(model, field) + _HOLDERS_UPSTREAM.get(field, ())))
        # the model validates under its validation_alias (camel) when it has one, else the name
        info = model.model_fields[field]
        target = info.validation_alias if isinstance(info.validation_alias, str) else field
        if field in _HOLDERS_PERCENT_FIELDS:
            check: Callable[[Any], Any] = _number
        elif field in _HOLDERS_DATE_FIELDS:
            check = _date_text
        else:
            check = field_check(model, field)
        out = merge_aliases(out, target, keys, check=check, missing=_PERCENT_MISSING)
    # ``investorName`` and ``holderName`` name one institution (the model derives two standard
    # fields from it). Both were validated by the loop above; a missing holderName is backfilled
    # from the validated investorName so neither standard field leaves the other empty.
    if out.get("holderName") in (None, "") and out.get("investorName") not in (None, ""):
        out["holderName"] = out["investorName"]
    # The period is one fact: the analytics ``date`` and an explicit reporting period must agree,
    # and whichever arrived fills both keys, so the model's two date fields and the dedup key all
    # carry the same validated day (a row printed only ``periodEnding`` keeps a standard ``date``).
    # Both spellings are folded to their calendar day first — ``2025-06-30`` and its datetime
    # spelling are one day, on the same row and across pages.
    day, period = out.get("date"), out.get("periodEnding")

    def _day(value: Any) -> str:
        # The merge normalized every candidate to an ISO day already; a full parse here re-checks
        # it and keeps an unparseable value a malformed row.
        return dateType.fromisoformat(str(value)).isoformat()

    if day is not None and period is not None:
        if _day(day) != _day(period):
            raise ValueError(f"conflicting periods: {day!r} vs {period!r}")
        out["date"] = out["periodEnding"] = _day(day)
    elif period is not None:
        out["date"] = out["periodEnding"] = _day(period)
    elif day is not None:
        out["date"] = out["periodEnding"] = _day(day)
    # After normalization the row must still name a holder: every identity candidate (the CIK and
    # both name fields, stored under the model's validation aliases) was a missing marker -> null.
    # Raising here makes the row a malformed row at the shared per-row boundary (a mixed page keeps
    # its good rows and reports the gap; a page of nothing valid fails the request).
    if out.get("cik") in (None, "") and out.get("holderName") in (None, "") and out.get("investorName") in (None, ""):
        raise ValueError("the holders row names no holder (CIK and every name field are missing)")
    return out


def _sort_rows(
    rows: list[dict[str, Any]], sort_by: str, sort_dir: str, model: Any, *, aliases: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Sort on the **standard** field of *model* (the row validated and dumped with its standard names).

    ``aliases`` maps a caller-facing sort name onto the field that carries it for this record type (the
    holders analytics sort on their own ``market_value`` / ``shares_number``; the 13F positions on
    ``value`` / ``principal_amount``); everything else sorts on the standard field itself.
    """
    field = (aliases or {}).get(sort_by, sort_by)

    def tiebreak(row: dict[str, Any]) -> tuple[Any, ...]:
        """The COMPLETE validated record breaks ties on the primary field: records with equal
        sort values order deterministically by their canonical serialized content — upstream
        page order and JSON key order can never decide a slice."""
        return (_canonical_record_key(model, row),)

    # ties resolve deterministically FIRST; the stable primary sort on top keeps that order
    # within equal primary values and owns the direction and the None-last rule
    return sort_rows_standard(sorted(rows, key=tiebreak), model, field, sort_dir)


def _holders_identity(r: dict[str, Any]) -> tuple[Any, ...]:
    """One holders row = institution (CIK, else a real name) x period x stock. The keys are the
    *normalized* fields of :func:`holders_row` — the same values the model carries, so a row can
    never be deduped away by a key its own validation does not carry. With no CIK the name fields
    both count (different spellings of one institution stay distinct; the same name is one row);
    :func:`holders_row` has already rejected a row with no real holder left after normalization.
    """
    from openbb_finance.models._fmp import normalized_identity

    # One institution = its CIK, else its normalized name (either standard name field). The key
    # tags the kind of identifier, so a CIK text equal to an institution's name can never merge a
    # CIK-bearing holder with a CIK-less one.
    if r.get("cik") in (None, ""):
        institution = (
            "name",
            normalized_identity(
                FinanceHoldersData,
                {"holder_name": r.get("holderName"), "investor_name": r.get("investorName")},
                ("holder_name", "investor_name"),
            )[0],
        )
    else:
        institution = ("cik", normalized_identity(FinanceHoldersData, {"cik": r.get("cik")}, ("cik",))[0])
    stock = normalized_identity(FinanceHoldersData, {"symbol": r.get("symbol")}, ("symbol",))[0]
    return (institution, stock, r.get("date"))


def _canonical_record_key(model: Any, row: dict[str, Any]) -> str:
    """The record's canonical serialized value: every published field (nested objects included,
    their keys sorted recursively) in one stable string. Upstream key order can never decide a
    dedup or a tie (F167/F169/F172)."""
    try:
        dumped = model.model_validate(row).model_dump(mode="json")
    except Exception:  # noqa: BLE001 — a row the model cannot validate keys on its printed text
        return _json.dumps(row, default=str, sort_keys=True)
    return _json.dumps(dumped, sort_keys=True)


def _form13f_identity(r: dict[str, Any]) -> tuple[Any, ...]:
    """One record = the COMPLETE normalized record: the whole row validates through the model and
    the key is its full serialized value. openbb-fmp semantics — a repeated page collapses
    (byte-identical records), and a row differing in ANY published field (the voting splits'
    alias spellings, the ``otherManager`` extension, the filing links and dates included) is its
    own record: nothing public is read before validation, so alias-keyed and extension fields
    take part like every other (F167/F169)."""
    return (_canonical_record_key(FinanceForm13FData, r),)


async def _paged(
    coverage: SourceCoverage,
    fetch_page: Any,
    scope: str,
    query: Any,
    *,
    identity: Any,
    model: Any,
    aliases: dict[str, str] | None = None,
    fallbacks: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read the offset window and dedup with ``identity(row)``. ``fallbacks`` names standard
    fields the query fixes for every row it dispatches (the holders feed may omit the queried
    ``symbol`` on some pages): the identity reads the row value first, the query value when the
    row omits it — so one institution on two pages cannot count twice through a missing default."""
    if fallbacks:

        def identity_with_fallbacks(r: dict[str, Any]) -> tuple[Any, ...]:
            filled = {k: r.get(k) if r.get(k) not in (None, "") else v for k, v in fallbacks.items()}
            # The query value and the row value follow the same symbol rule (symbols are upper-case
            # text): ``aapl`` in the query beside ``AAPL`` in a row is one stock, never two keys.
            if "symbol" in filled and filled["symbol"] not in (None, ""):
                filled["symbol"] = str(filled["symbol"]).strip().upper()
            return identity({**r, **filled})

        key = identity_with_fallbacks
    else:
        key = identity
    rows = await paging.read_offset_window(
        fetch_page,
        coverage=coverage,
        scope=scope,
        key=key,
    )
    rows = _sort_rows(rows, query.sort_by, query.sort_dir, model, aliases=aliases)
    page_rows, meta = paging.slice_metadata(rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated)
    meta["filtered"] = len(rows)
    meta.update(paging.coverage_metadata(coverage))
    return page_rows, meta


# Raw identity keys whose standard field carries further model-declared aliases (F118): a row
# printed only ``holder`` (the analytics feed's key) or only ``name`` is identified by the shared
# row boundary too.
_fmp._STANDARD_BY_RAW[FinanceHoldersData] = {"holder": "holder_name", "name": "investor_name"}


@command("equity.ownership.holders", "机构持有人分析（ConvexValue/FMP extract-analytics/holder，分页）")
class FinanceHoldersFetcher(Fetcher[FinanceHoldersQueryParams, list[FinanceHoldersData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceHoldersQueryParams:
        params = dict(params)
        params["limit"] = require_bounded_limit(params.get("limit"), default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        return FinanceHoldersQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceHoldersQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            period = resolve_period(query.year, query.quarter)
            if period is None:
                year, quarter = latest_ended_quarter()
            else:
                # A lone year or quarter is a parameter error here: the holder analytics key on a stock, and
                # the 13F dates directory is per institution (no CIK to resolve it against).
                if period is _HALF_SPECIFIED or period[0] == "half":
                    raise ValueError("year and quarter must be given together")
                year, quarter = period

            async def fetch_page(page: int) -> list[dict[str, Any]]:
                from openbb_finance.models._fmp import payload_rows

                # The transform runs inside the shape check, so a mixed page's kept rows are mapped
                # exactly like a clean page's (weight percentage -> fraction etc.).
                payload = await cv.fetch_fmp(
                    "institutional-ownership/extract-analytics/holder",
                    symbol=query.symbol,
                    year=year,
                    quarter=quarter,
                    page=page,
                    limit=paging.SEC_ENTITY_PAGE_SIZE,
                )
                return payload_rows(
                    payload, "institutional-ownership/extract-analytics/holder", strict=True, transform=holders_row
                )

            rows, meta = await _paged(
                coverage,
                fetch_page,
                "institutional-ownership/extract-analytics/holder",
                query,
                identity=_holders_identity,
                model=FinanceHoldersData,
                fallbacks={"symbol": query.symbol},
            )
        _fail_if_nothing(coverage, rows)
        record_coverage(collector, coverage, rows)
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceHoldersQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceHoldersData]]:
        del kwargs
        records = [FinanceHoldersData.model_validate(row) for row in data]
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


# --------------------------------------------------------------------------- #
# equity.ownership.form-13f
# --------------------------------------------------------------------------- #


class FinanceForm13FQueryParams(QueryParams):
    cik: str = Field(description="Institution CIK (leading zeros kept).")
    year: int | None = Field(
        default=None,
        ge=1,
        description="Calendar year of the 13F period. Alone: the latest quarter of that year in the institution's "
        "dates directory. Both omitted: the latest period in that directory.",
    )
    quarter: int | None = Field(
        default=None, ge=1, le=4, description="Calendar quarter 1-4. Alone: the latest year with that quarter."
    )

    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Max records after paging; default {DEFAULT_LIMIT}, cap {MAX_LIMIT}.",
    )
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET, description="Rows to skip.")
    sort_by: Literal["symbol", "value", "shares"] = Field(default="symbol", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="asc", description=SORT_DIR_DESCRIPTION)

    @model_validator(mode="after")
    def _period(self):
        resolve_period(self.year, self.quarter)
        return self


class FinanceForm13FData(Form13FHRData):
    """One holding of one 13F-HR filing, adapted from the CV extract row."""

    period_ending: dateType | None = Field(default=None, description="End of the reporting period.")
    issuer: str | None = Field(default=None, description="Name of the issuer (``nameOfIssuer``).")
    cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    asset_class: str | None = Field(default=None, description="Title of the asset class (``titleOfClass``).")
    voting_authority_sole: int | None = Field(default=None)
    voting_authority_shared: int | None = Field(default=None)
    voting_authority_none: int | None = Field(default=None)
    security_type: Literal["SH", "PRN"] | None = Field(
        default=None, description="``sharesType``: SH shares / PRN principal."
    )
    option_type: Literal["call", "put"] | None = Field(
        default=None, description="``putCallShare``: call / put / '' for shares."
    )
    investment_discretion: str | None = Field(default=None)
    principal_amount: int | float | None = Field(
        default=None, description="``shares``: shares or principal amount (by security_type)."
    )
    value: int | float | None = Field(default=None, description="Fair market value in USD.")
    symbol: str | None = Field(default=None)
    title_of_class: str | None = Field(default=None, description="``titleOfClass``.")
    filing_date: dateType | None = Field(default=None)
    accepted_date: datetime | None = Field(default=None)
    filing_url: str | None = Field(default=None, description="Filing index page (``link``).")
    document_url: str | None = Field(default=None, description="Main document (``finalLink``).")
    institution_cik: str | None = Field(default=None)
    institution_name: str | None = Field(default=None)


def _form13f_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["issuer"] = row.get("nameOfIssuer")
    out["cusip"] = row.get("securityCusip")
    out["investment_discretion"] = row.get("investmentDiscretion")
    out["principal_amount"] = row.get("shares")
    out["value"] = row.get("value")
    out["period_ending"] = _date_text(row["date"]) if row.get("date") not in (None, "") else None
    out.pop("date", None)  # consumed into the standard field (one period key, one normalized day)
    out["filing_date"] = None if row.get("filingDate") in (None, "") else _date_text(row["filingDate"])
    out.pop("filingDate", None)  # consumed into the standard field (one model-recognized key)
    out["accepted_date"] = row.get("acceptedDate")
    out["filing_url"] = row.get("link")
    out["document_url"] = row.get("finalLink")
    # The extension CIK field is text (like the model's own ``cik``): an upstream number becomes
    # its text spelling, so both spellings validate to and dedup on the same value.
    out["institution_cik"] = None if row.get("cik") in (None, "") else str(row["cik"])
    out["institution_name"] = row.get("name")
    # The co-manager id is text (a number becomes its spelling): hashable for the dedup key, a
    # container or a bool is a malformed print.
    om = row.get("otherManager")
    if isinstance(om, (list, dict, bool)):
        raise ValueError(f"otherManager is not an id: {om!r}")
    om = str(om).strip() if om not in (None, "") else ""
    out["otherManager"] = om or None  # a whitespace-only id is an absence, like null
    # the security's title (COM / PF / ...) is part of the published line: two filings may print
    # equal lines and only their filing context (the page's own identity fields) tells them apart
    out["asset_class"] = row.get("titleOfClass")
    # Only the empty spellings are an absence; any other text stays a value for the model's enum
    # (an unknown class is a malformed row, never a silent null), and a non-text scalar dies here.
    # The three voting splits are one alias group each: every printed spelling is type-checked
    # (a number or a missing marker), conflicts refused, one value kept under the model's alias —
    # never a silent extra beside it.
    for alias, feeds in (
        ("votingAuthoritySole", ("votingSole", "voting_authority_sole")),
        ("votingAuthorityShared", ("votingShared", "voting_authority_shared")),
        ("votingAuthorityNone", ("votingNone", "voting_authority_none")),
    ):
        out = merge_aliases(out, alias, (alias, *feeds), check=_number, missing=_PERCENT_MISSING)
    put_call = row.get("putCallShare")
    if put_call in _ABSENT_CLASS:
        out["option_type"] = None
    elif isinstance(put_call, str):
        out["option_type"] = {"call": "call", "put": "put"}.get(put_call.strip().lower()) or put_call.strip().lower()
    else:
        raise ValueError(f"putCallShare is not a class: {put_call!r}")
    st = row.get("sharesType")
    if st in _ABSENT_CLASS:
        out["security_type"] = None
    elif isinstance(st, str):
        out["security_type"] = st.strip().upper() or None
    else:
        raise ValueError(f"sharesType is not a class: {st!r}")
    return out


def _empty_period_result(
    query: Any, exc: LookupError, directory_coverage: SourceCoverage, collector: SourceCollector | None
) -> ExtractedRows:
    """No period matched the directory: an empty success — with the caller's offset, the directory's
    gaps (a mixed directory may have hidden the match) and the collector's record of them. A
    directory that dropped entries cannot prove the absence, so that case is a reported failure."""
    record_coverage(collector, directory_coverage, [])
    meta: dict[str, Any] = {"filtered": 0, "truncated": bool(directory_coverage.gaps)}
    meta.update(paging.coverage_metadata(directory_coverage))
    if directory_coverage.gaps:
        raise QueryError.from_exception(
            RuntimeError(f"{exc}; the dates directory was incomplete (malformed entries)"), source="convexvalue"
        ) from exc
    meta["page"] = {
        "offset": query.offset,
        "limit": query.limit,
        "returned": 0,
        "total": 0,
        "has_more": False,
    }
    meta["note"] = str(exc)
    return ExtractedRows([], meta)


@command("equity.ownership.form-13f", "13F-HR 持仓明细（ConvexValue/FMP extract，按机构 CIK 与期次分页）")
class FinanceForm13FFetcher(Fetcher[FinanceForm13FQueryParams, list[FinanceForm13FData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceForm13FQueryParams:
        params = dict(params)
        params["limit"] = require_bounded_limit(params.get("limit"), default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        # The period is validated before any request (the plan: 非法组合在网络请求前返回参数错误): a
        # complete, valid pair is read directly; a lone dimension goes to the dates directory.
        require_period_params(params)
        return FinanceForm13FQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceForm13FQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        # The period directory is a lookup: its coverage is tracked separately so a successful lookup
        # never masks a failed main fetch (the plan's auxiliary-query rule).
        directory_coverage = SourceCoverage("convexvalue")
        period = resolve_period(query.year, query.quarter)
        if period is None:
            # No period at all: the institution's dates directory picks the latest match (the plan: 缺任
            # 一项时查一次日期目录) — the natural-quarter guess never substitutes for the directory.
            with paging.cv_request_scope(need=None):
                try:
                    year, quarter = await resolve_period_from_directory(
                        query.cik, None, None, directory_coverage, collector
                    )
                except MalformedDirectoryError as exc:
                    # A malformed directory (no valid period entry) is a reported failure.
                    record_coverage(collector, coverage, [])
                    raise QueryError.from_exception(exc, source="convexvalue") from exc
                except LookupError as exc:
                    return _empty_period_result(query, exc, directory_coverage, collector)
        elif period is _HALF_SPECIFIED:
            # A lone year or quarter is resolved through the institution's dates directory: the latest
            # entry along the given dimension (never a guess). No match is an empty success.
            with paging.cv_request_scope(need=None):
                try:
                    year, quarter = await resolve_period_from_directory(
                        query.cik, query.year, query.quarter, directory_coverage, collector
                    )
                except MalformedDirectoryError as exc:
                    # A malformed directory (no valid period entry) is a reported failure.
                    record_coverage(collector, coverage, [])
                    raise QueryError.from_exception(exc, source="convexvalue") from exc
                except LookupError as exc:
                    return _empty_period_result(query, exc, directory_coverage, collector)
        else:
            year, quarter = period
        # The directory's own causes (a mixed directory dropped entries) travel as context behind the
        # main read's; the main read alone decides zero-answered failure.
        directory_gaps = list(directory_coverage.gaps)
        directory_incomplete = bool(directory_coverage.gaps)
        with paging.cv_request_scope(need=None):

            async def fetch_page(page: int) -> list[dict[str, Any]]:
                # The raw payload is validated here (not through cv_rows) so a mixed page's malformed
                # rows reach *this command's* coverage as a named gap, next to the kept holdings.
                from openbb_finance.models._fmp import payload_rows

                async def fetch() -> list[dict[str, Any]]:
                    payload = await cv.fetch_fmp(
                        "institutional-ownership/extract",
                        cik=query.cik,
                        year=year,
                        quarter=quarter,
                        page=page,
                        limit=paging.EXTRACT_PAGE_SIZE,
                    )
                    # The transform runs inside the shape check, so the rows a mixed page carries
                    # (ConvexValueMixedRows.rows) are normalized exactly like a clean page's.
                    return payload_rows(payload, "institutional-ownership/extract", strict=True, transform=_form13f_row)

                # A mixed page raises ConvexValueMixedRows from here and read_offset_window's
                # _fetch_checked records it once (valid answer + named gap), like every other paged branch.
                return await fetch()

            rows, meta = await _paged(
                coverage,
                fetch_page,
                "institutional-ownership/extract",
                query,
                identity=_form13f_identity,
                model=FinanceForm13FData,
                aliases={"shares": "principal_amount"},
            )
        # Only the main extract decides zero-answered failure: its own gaps come first, so the
        # failure names the main request; the directory's causes are attached as context after them.
        coverage.gaps.extend(directory_gaps)
        _fail_if_nothing(coverage, rows)
        record_coverage(collector, coverage, rows)
        if directory_incomplete:
            meta["page"]["total"] = None  # the lookup lost entries: the institution's total is unknown
        meta.update(paging.coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceForm13FQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceForm13FData]]:
        del kwargs
        records = [FinanceForm13FData.model_validate(row) for row in data]
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


# --------------------------------------------------------------------------- #
# equity.ownership.filings
# --------------------------------------------------------------------------- #


class FinanceOwnershipFilingsQueryParams(QueryParams):
    symbol: str | None = Field(
        default=None, description="Institution ticker. Optional: the latest feed lists institutions without one."
    )
    cik: str | None = Field(
        default=None, description="Institution CIK; with dates=True reads that CIK's filing-date directory."
    )
    dates: bool = Field(
        default=False, description="True: the filing-date directory (needs cik); False: the latest 13F-HR filings feed."
    )
    year: int | None = Field(
        default=None,
        description="Filing period year (directory only; pick the latest match along the given dimension).",
    )
    quarter: int | None = Field(default=None, ge=1, le=4, description="Filing period quarter (directory only).")
    limit: int = Field(
        default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description=f"Max records; default {DEFAULT_LIMIT}, cap {MAX_LIMIT}."
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Rows to skip. Latest feed (server-paginated): 0..1000. Directory (dates=True): any "
        "non-negative offset — the directory is a snapshot sliced locally.",
    )

    @model_validator(mode="after")
    def _validate(self) -> FinanceOwnershipFilingsQueryParams:
        # Decided *after* pydantic coerced the inputs (``dates="false"`` is False here, where a
        # transform_query check on the raw string would read it as true).
        if self.dates and not self.cik:
            raise ValueError("dates=True requires cik")
        if self.symbol and self.cik and not self.dates:
            raise ValueError("symbol and cik are mutually exclusive")
        if self.quarter is not None and not 1 <= self.quarter <= 4:
            raise ValueError("quarter must be 1..4")
        if not self.dates and self.offset > MAX_OFFSET:
            # The server-paginated latest feed takes the server's offset bound; the dates directory is
            # a local snapshot and slices at any non-negative offset.
            raise ValueError(f"offset must be <= {MAX_OFFSET} for the latest feed")
        # The period parameters belong to the directory mode only: the latest feed has no period
        # filter (an accepted-and-ignored parameter would silently widen the request).
        if not self.dates and (self.year is not None or self.quarter is not None):
            raise ValueError("year/quarter select a filing period and need dates=True (the CIK's directory)")

        # The symbol names an institution and exists on the latest feed; the directory reads one CIK.
        if self.dates and self.symbol:
            raise ValueError("symbol selects the latest feed; the directory reads one cik")
        return self


class FinanceFiling13FData(CompanyFilingsData):
    """One 13F-HR filing (the ``institutional-ownership/latest`` feed, or a ``dates`` directory entry).

    Modelled on the standard **filings list** record (``CompanyFilingsData``: filing date, report type,
    report URL) with the 13F registry identifiers as extensions — a filing list has no holding fields,
    so none of ``Form13FHRData``'s position columns are exposed here.
    """

    __alias_dict__ = {
        "filing_date": "filingDate",
        "report_type": "formType",
        "report_url": "finalLink",
    }

    # A ``dates`` directory entry names the period only: the two required list fields become optional.
    filing_date: dateType | None = Field(
        default=None, description="The date of the filing (null on a directory entry)."
    )
    report_url: str | None = Field(default=None, description="URL to the actual report (null on a directory entry).")
    period_ending: dateType | None = Field(
        default=None, description="The 13F period the filing reports on (the record's ``date``)."
    )
    accepted_date: datetime | None = Field(
        default=None, description="Filing acceptance stamp (offset-free read as UTC)."
    )
    cik: str | None = Field(default=None, coerce_numbers_to_str=True, description="Institution CIK.")
    symbol: str | None = Field(default=None, description="Institution ticker; null when the institution has none.")
    name: str | None = Field(default=None, description="Institution name.")
    filing_url: str | None = Field(default=None, description="Filing index page (``link``).")
    year: int | None = Field(
        default=None, description="Filing period year (dates=True directory entries; null on the latest feed)."
    )
    quarter: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description="Filing period quarter (dates=True directory entries; null on the latest feed).",
    )

    @field_validator("report_url", mode="before", check_fields=False)
    @classmethod
    def _optional_url(cls, value: Any) -> Any:
        return value or None

    @field_validator("accepted_date", mode="before", check_fields=False)
    @classmethod
    def convert_date(cls, v: Any) -> Any:
        """Keep the full instant: the parent's converter would cut ``accepted_date`` to a date."""
        return utc_instant(v)


def _filing_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["period_ending"] = _date_text(row["date"]) if row.get("date") not in (None, "") else None
    out.pop("date", None)  # consumed into the standard field (one period key, one normalized day)
    out["filing_date"] = None if row.get("filingDate") in (None, "") else _date_text(row["filingDate"])
    out.pop("filingDate", None)  # consumed into the standard field (one model-recognized key)
    # The acceptance instant validates in full and normalizes to UTC here (one value for the
    # public record and the sort): a malformed stamp is a malformed row, never a silent null.
    out["accepted_date"] = None if row.get("acceptedDate") in (None, "") else _accept_stamp(row["acceptedDate"])
    out.pop("acceptedDate", None)  # consumed into the standard field (one model-recognized key)
    out["filing_url"] = row.get("link")
    return out


@command("equity.ownership.filings", "13F-HR 申报列表（ConvexValue/FMP latest / dates，机构可无股票代码）")
class FinanceOwnershipFilingsFetcher(Fetcher[FinanceOwnershipFilingsQueryParams, list[FinanceFiling13FData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceOwnershipFilingsQueryParams:
        params = dict(params)
        params["limit"] = require_bounded_limit(params.get("limit"), default=DEFAULT_LIMIT, maximum=MAX_LIMIT)
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        require_period_params(params)
        return FinanceOwnershipFilingsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceOwnershipFilingsQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            if query.dates:
                # The directory is read whole and judged period by period through the shared reader
                # (valid / malformed / empty told apart, the dropped entries named on coverage).
                directory = await read_period_directory(
                    lambda: cv_rows("institutional-ownership/dates", collector, cik=query.cik),
                    coverage=coverage,
                    scope="institutional-ownership/dates",
                    row_schema=FinanceFiling13FData,  # each entry is rendered as a filing record...
                    row_transform=_filing_row,  # ...and judged as that record
                )
                directory.require_usable()
                rows = list(directory.rendered)
                if query.year is not None or query.quarter is not None:
                    # Filter along the given dimension(s): a full period is exact, a lone year keeps its quarters.
                    rows = [
                        r
                        for r in rows
                        if (query.year is None or int(r.get("year") or 0) == query.year)
                        and (query.quarter is None or int(r.get("quarter") or 0) == query.quarter)
                    ]
                rows.sort(key=lambda r: str(r.get("period_ending") or ""), reverse=True)
                _fail_if_nothing(coverage, rows)
                # One snapshot: ``has_more`` follows the rows in hand; malformed entries dropped from
                # the page make the directory's total unknown (not "more rows exist").
                page_rows, meta = paging.slice_metadata(
                    rows, offset=query.offset, limit=query.limit, truncated=False, max_offset=None
                )
                if coverage.gaps:
                    meta["page"]["total"] = None
                meta["filtered"] = len(rows)
                meta["truncated"] = coverage.truncated
                meta.update(paging.coverage_metadata(coverage))
                record_coverage(collector, coverage, rows)
                return ExtractedRows(page_rows, meta)

            fixed = {"symbol": query.symbol} if query.symbol else ({"cik": query.cik} if query.cik else {})

            async def fetch_page(page: int) -> list[dict[str, Any]]:
                from openbb_finance.models._fmp import payload_rows

                payload = await cv.fetch_fmp(
                    "institutional-ownership/latest", **fixed, page=page, limit=paging.SEC_ENTITY_PAGE_SIZE
                )
                return payload_rows(payload, "institutional-ownership/latest", strict=True, transform=_filing_row)

            # Pass-through like openbb-fmp: one upstream row is one record. A repeat page
            # (the identical fingerprint twice) is a stall the reader already refuses; rows are
            # never re-shaped or merged — the sort and the offset slice alone order them.
            rows = await paging.read_offset_window(
                fetch_page,
                coverage=coverage,
                scope="institutional-ownership/latest",
            )

        # The sort reads the fields the ROW carries at this point (model validation maps the
        # aliases only after the slice): ``finalLink`` is the row's report link spelling,
        # ``filing_url`` the transform's mapping of ``link`` — compared separately, since a row
        # may print either without the other. Newest filing day first, the accepted instant
        # breaks same-day ties, every printed value follows so two distinct records never share
        # a key; the aware instant stringifies monotonically (ISO, fixed width, UTC).
        def record_tiebreak(row: dict[str, Any]) -> tuple[Any, ...]:
            """The COMPLETE validated record breaks any tie the primary fields leave (the model's
            accepted spellings — ``reportUrl``, ``accessionNumber`` — included): upstream page
            order and JSON key order can never decide which record a slice returns."""
            return (_canonical_record_key(FinanceFiling13FData, row),)

        rows.sort(key=record_tiebreak)  # a stable sort: the primary order above is preserved
        rows.sort(
            key=lambda r: (
                str(r.get("filing_date") or ""),
                str(r.get("accepted_date") or ""),
                str(r.get("finalLink") or ""),
                str(r.get("filing_url") or ""),
                str(r.get("cik") or ""),
                str(r.get("period_ending") or ""),
                str(r.get("formType") or ""),
                str(r.get("name") or ""),
                str(r.get("symbol") or ""),
            ),
            reverse=True,
        )
        page_rows, meta = paging.slice_metadata(
            rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated
        )
        if coverage.gaps:
            meta["page"]["total"] = None  # dropped or failed rows: the feed's total is unknown
        meta["filtered"] = len(rows)
        meta.update(paging.coverage_metadata(coverage))
        _fail_if_nothing(coverage, rows)
        record_coverage(collector, coverage, rows)
        return ExtractedRows(page_rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceOwnershipFilingsQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceFiling13FData]]:
        del kwargs
        # ``link`` is the raw spelling ``filing_url`` carries: consumed, never a public extra key
        records = [
            FinanceFiling13FData.model_validate({k: v for k, v in row.items() if k not in ("_doc", "link")})
            for row in data
        ]
        return AnnotatedResult(result=records, metadata=extraction_metadata(data))


# --------------------------------------------------------------------------- #
# shared helpers (imported late to keep the module's command classes together)
# --------------------------------------------------------------------------- #


def _fail_if_nothing(coverage: SourceCoverage, rows: list[Any]) -> None:
    if coverage.answered == 0 and coverage.gaps:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source="convexvalue")
    del rows


__all__ = [
    "FinanceForm13FData",
    "FinanceForm13FFetcher",
    "FinanceForm13FQueryParams",
    "FinanceFiling13FData",
    "FinanceHoldersData",
    "FinanceHoldersFetcher",
    "FinanceHoldersQueryParams",
    "FinanceInstitutionalOwnershipData",
    "FinanceInstitutionalOwnershipFetcher",
    "FinanceInstitutionalOwnershipQueryParams",
    "FinanceOwnershipFilingsFetcher",
    "FinanceOwnershipFilingsQueryParams",
]
