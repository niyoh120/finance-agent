"""Shared pieces for the ConvexValue/FMP fundamental, reference and snapshot commands (the 29 new ones).

Most new commands follow one of three shapes:

- :func:`cv_rows` — one CV endpoint, one request, ``finalize_list`` semantics (validate, sort on the
  resolved field with ``None`` last, truncate to ``limit``, ``returned/filtered/truncated`` metadata);
- :func:`read_segments` — a dated series split into <=N-day closed segments (``day_segments``), read in date
  order, de-duplicated by date, with the window resolved on UTC days;
- the paging drivers in :mod:`openbb_finance.models._fmp_paging` for the server-paginated lists.

The ``Data`` subclasses inherit OpenBB's standard models and add the FMP-specific fields as typed
extensions, so ``describe`` lists every field with its meaning. ``TTM`` variants strip the upstream
``TTM`` suffix so the same field names validate (``fiscal_period`` = ``TTM``, no period end).
"""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable
from datetime import date as dateType
from datetime import timedelta
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.models._coverage import SourceCoverage
from openbb_finance.models._cv_list import fetch_fmp_collected, finalize_list
from openbb_finance.models._list_query import LIMIT_DESCRIPTION, SORT_BY_DESCRIPTION, SORT_DIR_DESCRIPTION
from openbb_finance.models._paging import RequestBudgetSpent
from openbb_finance.sources import convexvalue as cv

__all__ = [
    "LIMIT_DESCRIPTION",
    "SORT_BY_DESCRIPTION",
    "SORT_DIR_DESCRIPTION",
    "camel_to_snake",
    "cv_rows",
    "read_segments",
    "resolve_series_window",
    "fetch_fmp_collected",
    "finalize_list",
    "payload_rows",
    "strip_suffix",
]

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ACRONYM_BOUNDARY = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")


def camel_to_snake(name: str) -> str:
    """``netIncomePerEBTTTM`` -> ``net_income_per_ebt_ttm`` (acronyms split before the last capital)."""
    return _ACRONYM_BOUNDARY.sub("_", _CAMEL_BOUNDARY.sub("_", name)).lower()


def strip_suffix(row: dict[str, Any], suffix: str) -> dict[str, Any]:
    """Return a copy with ``<key><suffix>`` keys renamed to the snake_case of ``<key>``.

    Used for the ``*-ttm`` endpoints (``ratios-ttm``, ``key-metrics-ttm``): every metric arrives as
    ``xxxTTM``; the suffix is dropped and the camelCase key mapped onto the standard field name so the
    annual/quarter model validates. Keys that already are the standard snake_case stay as they are.
    """
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            out[camel_to_snake(key[: -len(suffix)])] = value
        else:
            out[key] = value
    return out


#: Keys whose presence marks a row as an FMP error object rather than a record.
_ERROR_KEYS = frozenset({"Error Message", "error-message", "errorMessage"})


class MalformedDirectoryError(ValueError):
    """A period directory answered but carries no usable entry: a reported failure, never an empty success."""


# --------------------------------------------------------------------------- #
# Row schemas: per-endpoint model validation applied before a page counts as success
# --------------------------------------------------------------------------- #
#
# A row schema is the standard ``Data`` model a record of that endpoint is validated into. It is
# checked row by row at the shape-check stage: a row the model cannot validate (``date="2026-01-99"``,
# ``name=42``, ``epsActual="abc"``, ``content=null``) is a malformed row and goes through the
# mixed-page mechanism, so the valid rows of the same page are kept and the hole is named. This
# replaces "validate the whole page at modelling time", where one bad value failed the page (the
# plan: 识别字段与类型先校验再记成功). The model's own ``validation_alias`` names the upstream keys
# (camelCase), so the schema never drifts from the model. Keyed by CV path prefix, longest match
# first (the same lookup as ``identifying_fields``).
ROW_SCHEMAS: dict[str, type] = {}


class DirectoryRow(BaseModel):
    """A directory entry (``stock-list`` / ``etf-list`` / ``index-list``): the symbol is the record and
    must be text; the name is text when present."""

    symbol: str
    name: Optional[str] = None
    companyName: Optional[str] = None
    exchange: Optional[str] = None
    exchangeShortName: Optional[str] = None
    currency: Optional[str] = None
    type: Optional[str] = None


#: Header / identifying keys of a statement row (text, dates, flags): everything else is a metric.
_STATEMENT_TEXT_KEYS = frozenset(
    {
        "symbol",
        "cik",
        "date",
        "period",
        "fiscalYear",
        "fiscal_period",
        "fiscal_year",
        "period_ending",
        "reportedCurrency",
        "reported_currency",
        "fillingDate",
        "filing_date",
        "acceptedDate",
        "accepted_date",
        "calendarQuarter",
        "calendarYear",
        "finalizedLink",
        "finalLink",
        "link",
        "source",
        "currency",
    }
)


class ReportedHeader(BaseModel):
    """The standard header of an as-reported record (the standard model's fields, restricted to the
    header keys): what the row schema judges. Dynamic columns are judged separately — never through
    the model's aliases, which a dynamic column name (``periodEnding``) may collide with."""

    model_config = ConfigDict(extra="ignore")

    period_ending: Optional[dateType] = None
    fiscal_period: Optional[str] = None
    fiscal_year: Optional[int] = None
    symbol: Optional[str] = None
    reported_currency: Optional[str] = None
    cik: Optional[str] = None


class StatementRow(BaseModel):
    """A financial statement row (TTM or period): the header keys are text, every other key is a
    metric column and must be a number or null — a metric printed as text (``"bad"``) names no figure
    and the row is malformed."""

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def _metrics_are_numbers(self) -> StatementRow:
        import math

        for key, value in self.__pydantic_extra__.items():
            if key in _STATEMENT_TEXT_KEYS or key.startswith("_"):
                continue
            if isinstance(value, bool) or not (value is None or isinstance(value, (int, float))):
                raise ValueError(f"metric {key!r} is not a number: {value!r}")
            if value is not None and not math.isfinite(value):
                raise ValueError(f"metric {key!r} is not finite: {value!r}")
        return self


class TranscriptRow(BaseModel):
    """A transcript record: the body is the record. A missing or non-text ``content`` names no record."""

    symbol: Optional[str] = None
    content: str
    year: Optional[int] = None
    quarter: Optional[str] = None
    period: Optional[str] = None
    date: Optional[dateType] = None


def strict_period(row: dict[str, Any], year_key: str, quarter_key: str) -> tuple[int, int] | None:
    """The (year, quarter) a directory entry names, or ``None`` when it names none.

    Strict integers only (a bool, a float, a numeric string or a blank is not a period — ``int()``
    would silently turn ``2026.8`` into 2026 and ``True`` into 1), the year positive and the quarter
    1-4. Shared by every period-directory resolver (13F dates, transcript dates, N-PORT dates) so
    an invalid entry can never be dispatched upstream.
    """
    year_value, quarter_value = row.get(year_key), row.get(quarter_key)
    if isinstance(year_value, bool) or isinstance(quarter_value, bool):
        return None
    if not isinstance(year_value, (int, str)) or not isinstance(quarter_value, (int, str)):
        return None
    try:
        y, q = int(year_value), int(quarter_value)
    except (TypeError, ValueError):
        return None
    if y < 1 or not 1 <= q <= 4:
        return None
    return y, q


def require_period_params(params: dict[str, Any], *, year_key: str = "year", quarter_key: str = "quarter") -> None:
    """Validate caller-supplied period parameters *before* pydantic coerces them (True -> 1, "2025" -> 2025):
    a year is a positive integer, a quarter one of 1-4. Shared by every command taking a period
    (13F, transcript, N-PORT) so an invalid one is a parameter error on every entry point."""
    year, quarter = params.get(year_key), params.get(quarter_key)
    if year is not None and (isinstance(year, bool) or not isinstance(year, int) or year < 1):
        raise ValueError(f"year must be a positive integer, got {year!r}")
    if quarter is not None and (
        isinstance(quarter, bool) or not isinstance(quarter, int) or quarter not in (1, 2, 3, 4)
    ):
        raise ValueError(f"quarter must be one of 1-4, got {quarter!r}")


def model_keys(model: type, field: str) -> tuple[str, ...]:
    """Every key the model would accept for *field*: its name, its ``__alias_dict__`` upstream name
    and its ``validation_alias`` — the full set a row may carry, so a merge can account for all of
    them (a standard name left in the row would otherwise survive as an extra and win at
    serialization over the alias the model picked for the attribute)."""
    info = model.model_fields.get(field)  # type: ignore[union-attr]
    if info is None:
        return (field,)
    alias_dict: dict[str, str] = getattr(model, "__alias_dict__", {}) or {}
    validation = info.validation_alias if isinstance(info.validation_alias, str) else None
    keys = [field, alias_dict.get(field), validation]
    return tuple(dict.fromkeys(k for k in keys if k))


def merge_aliases(
    row: dict[str, Any],
    target: str,
    sources: tuple[str, ...],
    *,
    check: Callable[[Any], Any] | None = None,
    missing: frozenset[Any] | None = None,
) -> dict[str, Any]:
    """Merge every key in *sources* (all naming one fact) into the single key *target*.

    The one place where "several keys, one standard field" is handled, so the model attribute and
    the serialized output can never disagree. Per key, in order: a value that is ``None`` or a
    *missing* marker (checked first — the model's own missing-value rule) is an absence; otherwise
    *check* validates the raw value (a bool field refuses ``1`` and ``0`` — never through a set,
    where ``True == 1`` would hide it) and returns the normalized value; the kept values must all
    agree (value and type), or the row is malformed (``ValueError``). Every accepted key is removed
    from the returned row; *target* is set when a value survived.
    """
    out = dict(row)
    kept: list[Any] = []
    for key in sources:
        if key not in out:
            continue
        value = out.pop(key)
        if value is None or (missing is not None and isinstance(value, str) and value.strip().upper() in missing):
            continue
        kept.append(check(value) if check is not None else value)
    first = kept[0] if kept else None
    for other in kept[1:]:
        if other != first or type(other) is not type(first):
            raise ValueError(f"conflicting values for {target}: {sources} -> {kept}")
    if kept:
        out[target] = first
    return out


def _number_or_text(value: Any) -> Any:
    """A scalar (number, text, bool, None) is taken as printed; a container is a malformed value."""
    if isinstance(value, (list, dict)):
        raise ValueError(f"scalar expected, got {type(value).__name__}: {value!r}")
    return value


def field_check(model: type, field: str) -> Callable[[Any], Any] | None:
    """The raw-value check for *field* of *model*, chosen from the field's declared annotation: a
    container-typed field (``list`` / ``dict``) takes any value (the model validates its items); a
    scalar-typed field refuses containers; a bool-typed field refuses non-bools. Numeric coercion
    (points -> fractions, text -> number) is left to the model's own validators."""
    info = model.model_fields.get(field)  # type: ignore[union-attr]
    if info is None:
        return _number_or_text
    annotation = str(info.annotation)
    if "list" in annotation or "dict" in annotation or "Sequence" in annotation:
        return None
    if "bool" in annotation:
        return _bool_flag
    if ("float" in annotation or "int" in annotation) and "bool" not in annotation:

        def _numeric(value: Any) -> Any:
            # A bool, a container, garbage text or a non-finite number under a numeric field dies
            # here — before any derived value could overwrite it and mask the malformed print
            # (F110: validate, then select; the wire cannot carry inf/nan either).
            if isinstance(value, (bool, list, dict)):
                raise ValueError(f"number expected, got {type(value).__name__}: {value!r}")
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"number expected, got {value!r}") from exc
            if not math.isfinite(number):
                raise ValueError(f"number is not finite: {value!r}")
            return value

        return _numeric
    return _number_or_text


def _bool_flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"flag is not a bool: {value!r}")
    return value


def _has_non_finite(value: Any) -> bool:
    """Whether any float inside *value* (nested in lists / dicts, the validated record's extras) is
    inf or nan: the JSON wire cannot carry it and the CLI / batch emit strict JSON."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_has_non_finite(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_non_finite(v) for v in value)
    return False


def check_row_schema(row: dict[str, Any], schema: type) -> str | None:
    """Return the first offending field of *row* under *schema* (the standard ``Data`` model), or
    ``None`` when the row validates — the single per-row boundary every CV list read goes through.

    Three judgements, in the order that leaves no representation a way through:

    1. **before the model coerces** — a ``bool`` under a numeric field is a malformed value (pydantic
       would turn ``True`` into ``1.0`` and print a financial figure); the model's own bool fields
       are left alone, and so are numeric strings (``"1.5"`` is a printed figure);
    2. **the model validates** — aliases resolved (``eps`` -> basic_earnings_per_share), types
       coerced, required fields present (a fetcher that fills a field itself normalizes *before*
       this check, so a missing one here is genuinely missing) — any error is a malformed row;
    3. **after the model** — every float the record will carry, nested containers and ``extra``
       columns included, must be finite.
    """
    alias_dict: dict[str, str] = getattr(schema, "__alias_dict__", {}) or {}  # Core's upstream-name map
    for name, info in schema.model_fields.items():  # type: ignore[union-attr]
        annotation = str(info.annotation)
        if "float" not in annotation and "int" not in annotation or "bool" in annotation:
            continue
        keys = {name, alias_dict.get(name), info.validation_alias if isinstance(info.validation_alias, str) else None}
        for key in keys:
            if key is not None and isinstance(row.get(key), bool):
                return key
    try:
        record = schema.model_validate(row)
    except ValidationError as exc:
        for detail in exc.errors():
            loc = detail.get("loc") or ()
            return ".".join(str(part) for part in loc) or "row"
        return None
    except Exception as exc:  # noqa: BLE001 — a validator raised (e.g. OverflowError on a date): the row is malformed
        return f"row ({type(exc).__name__})"
    for name in schema.model_fields:  # type: ignore[union-attr]
        if _has_non_finite(getattr(record, name, None)):
            return name
    for key, value in (getattr(record, "__pydantic_extra__", None) or {}).items():
        if _has_non_finite(value):
            return key
    return None


def row_schema(endpoint: str) -> type | None:
    """The row schema for *endpoint*: an exact entry wins; otherwise the longest matching prefix whose
    last character is ``/`` or whose match ends at a path boundary (so ``earning-call-transcript`` never
    claims ``earning-call-transcript-dates``). ``None`` when no schema is declared."""
    if endpoint in ROW_SCHEMAS:
        return ROW_SCHEMAS[endpoint]
    best: str | None = None
    for prefix in ROW_SCHEMAS:
        if not endpoint.startswith(prefix):
            continue
        boundary = prefix.endswith("/") or len(endpoint) == len(prefix) or endpoint[len(prefix)] == "/"
        if boundary and (best is None or len(prefix) > len(best)):
            best = prefix
    return ROW_SCHEMAS[best] if best else None


#: The identifying fields of each CV list endpoint: a row with none of them names no record at all
#: and is a malformed row (the plan: 识别字段与类型先校验再记成功). Existence only — the *types*
#: are checked against the endpoint's ``ROW_SCHEMAS`` model. Keyed by path prefix, longest match
#: first; a row that carries any one of the listed fields (non-empty) is identified.
#: Raw identifying key -> the standard field the endpoint's row schema declares for it (empty when
#: the raw key is already the standard name); ``identity_keys`` extends the raw keys with the
#: schema's aliases of that field, so a row printed only under a model-accepted name is identified.
#: Filled in by the model modules themselves (after their class definitions, avoiding a circular
#: import): raw identifying key -> the schema's standard field with additional declared aliases.
_STANDARD_BY_RAW: dict[type, dict[str, str]] = {}

KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "sec-filings-search/": ("link", "acceptedDate", "filingDate", "formType"),
    "sec-filings-financials": ("link", "acceptedDate", "filingDate", "formType"),
    "sec-filings-8k": ("link", "acceptedDate", "filingDate", "formType"),
    "senate-trades": ("transactionDate", "disclosureDate", "link", "senateID"),
    "house-trades": ("transactionDate", "disclosureDate", "link"),
    "senate-latest": ("transactionDate", "disclosureDate", "link", "senateID"),
    "house-latest": ("transactionDate", "disclosureDate", "link"),
    "insider-trading/search": ("filingDate", "transactionDate", "link", "reportingCik"),
    "insider-trading/latest": ("filingDate", "transactionDate", "link", "reportingCik"),
    "insider-trading/statistics": ("symbol", "cik"),
    "insider-trading/reporting-name": ("reportingCik", "cik", "reportingName", "name"),
    "search-symbol": ("symbol",),
    "search-name": ("symbol", "name", "companyName"),
    "stock-list": ("symbol",),
    "etf-list": ("symbol",),
    "index-list": ("symbol",),
    "economic-indicators": ("date", "name", "value"),
    "economic-calendar": ("date", "event"),
    "earnings-calendar": ("date", "symbol"),
    "earnings": ("date", "symbol"),
    "earning-call-transcript": ("symbol", "content", "transcript"),
    "earning-call-transcript-dates": ("fiscalYear", "quarter"),
    "key-metrics": ("symbol", "date", "period"),
    "ratios": ("symbol", "date", "period"),
    "income-statement": ("symbol", "date", "period"),
    "balance-sheet-statement": ("symbol", "date", "period"),
    "cash-flow-statement": ("symbol", "date", "period"),
    "treasury-rates": ("date",),
    "market-risk-premium": ("date", "country"),
    "historical-market-capitalization": ("symbol", "date"),
    "market-capitalization": ("symbol", "date"),
    "historical-employee-count": ("symbol", "date", "employeeCount"),
    "employee-count": ("symbol", "date", "employeeCount"),
    "shares-float": ("symbol",),
    "institutional-ownership/extract-analytics/holder": (
        "holder",
        "cik",
        "name",
        "investorName",
        "holderName",
    ),  # ``holder`` maps onto ``holder_name`` inside holders_row
    "institutional-ownership/extract": ("nameOfIssuer", "securityCusip", "cusip", "name", "sym", "symbol"),
    "institutional-ownership/latest": ("filingDate", "date", "cik", "nameOfIssuer"),
    "institutional-ownership/dates": ("year", "quarter", "date"),
    "institutional-ownership/symbol-positions-summary": ("symbol", "cik", "date", "year"),
    "institutional-ownership/": ("symbol", "cik", "cusip", "name", "date", "year"),
    "analyst-estimates": ("symbol", "date", "estimatedRevenueAvg", "estimatedEpsAvg"),
    "etf/": ("symbol", "code", "country", "name", "sector", "industry"),
    "funds/": ("symbol", "cik", "date", "year"),
    "profile": ("symbol", "cik"),
    "sec-profile": ("cik", "registrantName", "symbol", "name"),  # a registry entry names an entity
    "stock-peers": ("symbol",),
    "key-executives": ("symbol", "name", "title"),
    "governance-executive-compensation": ("symbol", "name", "title", "year"),
    "revenue-geographic-segmentation": ("symbol", "date"),
    "revenue-product-segmentation": ("symbol", "date"),
    "news/": ("publishedDate", "title", "url"),
    "fmp-articles": ("date", "title", "link"),
    "sp500-constituent": ("symbol",),
    "nasdaq-constituent": ("symbol",),
    "dowjones-constituent": ("symbol",),
    "historical-sp500-constituent": ("symbol", "date"),
    "historical-nasdaq-constituent": ("symbol", "date"),
    "historical-dowjones-constituent": ("symbol", "date"),
    "search-cik": ("symbol", "cik"),
    "search-cusip": ("symbol", "cusip"),
    "search-isin": ("symbol", "isin"),
    "search-exchange-variants": ("symbol",),
}
#: Endpoints whose rows need *every* standard header key of a statement (the as-reported endpoints
#: carry ``date`` / ``period`` / ``fiscalYear`` + the dynamic ``data`` object): a row missing any of
#: them names no statement and is malformed.
_AS_REPORTED_KEYS = ("date", "period", "fiscalYear", "data")
#: Endpoints where the identifying fields are *all* required (the as-reported headers; the macro
#: observation, whose ``date`` names the record: a value without a date is not an observation).
_ALL_REQUIRED_ENDPOINTS = frozenset(
    {
        "income-statement-as-reported",
        "balance-sheet-statement-as-reported",
        "cash-flow-statement-as-reported",
        "financial-statement-full-as-reported",
        "economic-indicators",
    }
)
#: The all-required endpoints whose identification is simply "every identifying field present" (no
#: ``data`` object): the generic existence check applied to every field.
_PLAIN_ALL_REQUIRED = frozenset({"economic-indicators"})


def identifying_fields(endpoint: str) -> tuple[str, ...] | None:
    """The identifying fields for *endpoint* (longest matching prefix), or ``None`` when unknown."""
    if endpoint.endswith("-as-reported") or endpoint == "financial-statement-full-as-reported":
        return _AS_REPORTED_KEYS
    best: str | None = None
    for prefix in KEY_FIELDS:
        if endpoint.startswith(prefix) and (best is None or len(prefix) > len(best)):
            best = prefix
    return KEY_FIELDS[best] if best else None


def identity_keys(endpoint: str, schema: type | None) -> tuple[str, ...]:
    """The raw keys a row may be identified by for *endpoint*: the endpoint's own fields, each
    extended with the aliases *schema* declares for the same standard field (so a row printed only
    under a name the model accepts — ``legalName`` for ``legal_name`` — is identified too). The
    raw key stays first: the transform still owns its value and can move or drop it."""
    fields = identifying_fields(endpoint)
    if fields is None:
        return ()
    keys: list[str] = []
    for field_key in fields:
        keys.append(field_key)
        if schema is not None:
            standard = _STANDARD_BY_RAW.get(schema, {}).get(field_key)
            if standard is not None:
                keys.extend(k for k in model_keys(schema, standard) if k not in keys)
    return tuple(keys)


def _is_identified(row: dict[str, Any], fields: tuple[str, ...]) -> bool:
    """A row is identified when at least one identifying field is non-empty. (Whether the values are
    well-typed is decided by the endpoint's ``ROW_SCHEMAS`` model, see ``check_row_schema``.)"""
    return any(row.get(name) not in (None, "") for name in fields)


def name_key_groups(schema: type | None) -> tuple[tuple[str, ...], ...]:
    """The per-field groups of *name* keys for *endpoint*: aliases of a standard name / legal-name
    field the endpoint's identity declares (never an identifier key like a CIK, a symbol or a
    date). Used beside :func:`identity_keys` — an identifier key must carry a non-empty value, a
    name key only needs to be *carried* for the row to count as identified (the model then
    validates the name's value)."""
    from openbb_finance.models._transforms import NAME_ALIASED_FIELDS

    if schema is None:
        return ()
    groups = []
    for standard in _STANDARD_BY_RAW.get(schema, {}).values():
        if standard not in NAME_ALIASED_FIELDS or standard not in schema.model_fields:
            continue
        keys = tuple(k for k in model_keys(schema, standard) if k not in [g for grp in groups for g in grp])
        if keys:
            groups.append(keys)
    return tuple(groups)


def _is_carried(row: dict[str, Any], groups: tuple[tuple[str, ...], ...]) -> bool:
    """A row *carries* a group when one of its keys is present (even null): the value's
    well-typedness is the model's call, its absence is the shape check's."""
    return any(any(n in row for n in group) for group in groups)


def normalized_identity(model: type, row: dict[str, Any], fields: tuple[str, ...]) -> tuple[Any, ...]:
    """The identifying values of *row* under *model*: each standard field the *fields* name is
    validated (its aliases resolved, types coerced — ``"2026-01-15"`` and its datetime spelling
    become one ``date``; a CIK stays text, its leading zeros kept), so two spellings of one value
    dedup to the same key instead of double-counting a page. Fields absent from the model keep
    their raw value (the transform already normalized them)."""
    values: list[Any] = []
    for name in fields:
        info = model.model_fields.get(name)
        if info is None or name not in row:
            values.append(row.get(name))
        else:
            try:
                values.append(model.model_validate({name: row[name]}).__dict__[name])
            except ValidationError:
                values.append(row[name])
    return tuple(values)


def payload_rows(
    payload: Any,
    endpoint: str,
    *,
    strict: bool = False,
    transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    require: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Validate the CV list page before anything counts as success (the plan's CV list rule).

    Every row goes through the *same* three judgements inside one boundary, so a value that fails
    any one of them is a malformed row and nothing else is affected:

    1. **existence** — a dict carrying at least one identifying field (``KEY_FIELDS``, or *require*);
       the as-reported statements additionally need every header key and an object ``data``;
    2. **normalization** — *transform*, when given, exactly as the fetcher would apply it: an exception
       it raises (a date that overflows, a figure that will not parse) marks the row malformed instead
       of failing the page; a fetcher that fills a required field itself does it here, so the field is
       present when judged;
    3. **type** — the endpoint's ``ROW_SCHEMAS`` model validates the normalized row *completely*:
       required fields present, no bool under a numeric field before coercion, every float finite
       after it (see :func:`check_row_schema`).

    A non-list, an FMP error object, or a page with no valid row left is a failed request
    (:class:`ConvexValuePayloadError`). A page mixing valid and malformed rows keeps its valid rows;
    with ``strict=True`` that case raises :class:`ConvexValueMixedRows` carrying them.
    """
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows, ConvexValuePayloadError

    if not isinstance(payload, list):
        raise ConvexValuePayloadError(f"FMP endpoint {endpoint} returned {type(payload).__name__} instead of a list")
    dicts = [row for row in payload if isinstance(row, dict)]
    # An FMP error object inside the list is a payload failure for the whole page (the plan: 列表内
    # 错误对象按失败处理), never a legitimate empty answer.
    errors = [row for row in dicts if row.keys() & _ERROR_KEYS]
    if errors:
        message = str(errors[0].get("Error Message") or errors[0].get("error-message") or errors[0].get("errorMessage"))
        raise ConvexValuePayloadError(f"FMP endpoint {endpoint} answered with an error object: {message[:120]}")
    required_fields = require if require is not None else identifying_fields(endpoint)
    schema = row_schema(endpoint)
    fields = required_fields if require is not None else identity_keys(endpoint, schema)
    all_required = endpoint in _ALL_REQUIRED_ENDPOINTS
    name_groups = () if require is not None else name_key_groups(schema)
    # The plain all-required endpoints name their keys directly (the standard names): every key the
    # schema declares for them counts as present (the transform moves values between those keys).
    key_groups = None
    if all_required and endpoint in _PLAIN_ALL_REQUIRED and schema is not None:
        key_groups = tuple(
            tuple(dict.fromkeys(model_keys(schema, n))) if n in schema.model_fields else (n,) for n in required_fields
        )
    good: list[dict[str, Any]] = []
    bad = len(payload) - len(dicts)
    for raw in dicts:
        if fields is not None:
            if all_required:
                if endpoint in _PLAIN_ALL_REQUIRED:
                    # present (a null is the row transform's call, not absence)
                    identified = all(any(n in raw for n in group) for group in key_groups)
                else:
                    identified = all(raw.get(n) not in (None, "") for n in fields[:3]) and isinstance(
                        raw.get("data"), dict
                    )
                if not identified:
                    bad += 1
                    continue
            elif not (_is_identified(raw, fields) or _is_carried(raw, name_groups)):
                bad += 1
                continue  # a null / missing marker under every key (raw and model aliases alike)
        try:
            row = transform(raw) if transform is not None else raw
        except Exception:  # noqa: BLE001 — the normalization itself rejects this row's values
            bad += 1
            continue
        if schema is not None and check_row_schema(row, schema) is not None:
            bad += 1
            continue
        good.append(row)
    if not good and payload:
        # Every judgement has run: a page with nothing valid left is a failed request, never a valid
        # empty answer (a legitimate ``[]`` has ``payload`` empty).
        raise ConvexValuePayloadError(
            f"FMP endpoint {endpoint} returned {len(payload)} non-object, unidentified or ill-typed row(s)"
        )
    if bad and strict:
        raise ConvexValueMixedRows(endpoint, good, bad)
    return good


def strip_suffix_keep_case(row: dict[str, Any], suffix: str) -> dict[str, Any]:
    """Return a copy with ``<key><suffix>`` keys renamed to ``<key>`` — the key's case kept, so the
    standard model's own aliases (``netIncome`` -> ``consolidated_net_income``) do the mapping. Used
    for the TTM *statement* endpoints, whose models alias the camelCase upstream names."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            out[key[: -len(suffix)]] = value
        else:
            out[key] = value
    return out


async def cv_rows(
    endpoint: str,
    collector: SourceCollector | None,  # noqa: ARG001 — kept for call-site symmetry; never written here
    *transform: Callable[[dict[str, Any]], dict[str, Any]],
    **params: Any,
) -> list[dict[str, Any]]:
    """One CV list request + the shared page check. **No bookkeeping**: the transport layer only
    fetches and validates, and reports through the returned rows / the raised
    :class:`ConvexValueMixedRows`. Every caller reads through a driver (``read_snapshot``,
    ``read_offset_window``, ``read_segments``) or ``cv_rows_snapshot``, which fills a coverage
    object; the fetcher mirrors that coverage onto its collector once, through
    :func:`openbb_finance.models._coverage.record_coverage`. One gap, one record.
    """
    payload = await cv.fetch_fmp(endpoint, **params)
    # Exceptions propagate as raised: the caller's driver classifies and records them on its coverage.
    return payload_rows(payload, endpoint, strict=True, transform=transform[0] if transform else None)


async def cv_rows_snapshot(
    endpoint: str,
    collector: SourceCollector | None,
    *transform: Callable[[dict[str, Any]], dict[str, Any]],
    coverage: SourceCoverage | None = None,
    **params: Any,
) -> list[dict[str, Any]]:
    """One direct ``cv_rows`` read: through the snapshot driver, with the caller's *coverage* when it
    has one (so a later expansion publishes the read's gaps under the same object) or a private one
    otherwise. The collector is written once, here, by the shared recorder; the caller only publishes
    the coverage in its result."""
    from openbb_finance.models._coverage import SourceCoverage as _Coverage
    from openbb_finance.models._coverage import record_coverage
    from openbb_finance.models._fmp_paging import read_snapshot

    coverage = coverage if coverage is not None else _Coverage("convexvalue")
    rows = await read_snapshot(
        lambda: cv_rows(endpoint, collector, *transform, **params), coverage=coverage, scope=endpoint
    )
    # Recorded here, once, whatever coverage object was used: the caller only publishes it.
    record_coverage(collector, coverage, rows)
    return rows


class PeriodDirectory:
    """The result of reading one period directory (13F ``dates``, transcript dates, N-PORT dates).

    ``entries`` are the valid (year, quarter) pairs in upstream order; ``malformed`` the entries that
    named no valid period (ill-typed or out-of-range year / quarter); ``answered`` the raw row count.
    The three states a caller must tell apart — a legitimately empty directory, a directory with
    nothing valid (malformed: never "nothing filed"), and a mixed page — are decided by
    :meth:`state`, and the mixed / malformed cases are recorded on the caller's *coverage* so the
    main result carries them.
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        coverage: SourceCoverage | None,
        *,
        scope: str,
        year_key: str,
        quarter_key: str,
        row_schema: type | None = None,
        row_transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.rows = rows  # the raw directory, for callers that render its entries
        self.answered = len(rows)
        self.valid_rows: list[dict[str, Any]] = []
        self.rendered: list[dict[str, Any]] = []  # the entries as the caller renders them (when judged so)
        self.entries: list[tuple[int, int]] = []
        for row in rows:
            period = strict_period(row, year_key, quarter_key)
            # Judged by its *use*: an entry is valid when it names a period and, for callers that render
            # the entry itself, the rendered record validates against ``row_schema``.
            record: dict[str, Any] | None = None
            if period is not None and row_schema is not None:
                try:
                    record = row_transform(row) if row_transform is not None else row
                except Exception:  # noqa: BLE001 — the rendering rejects this entry's values
                    record = None
                if record is None or check_row_schema(record, row_schema) is not None:
                    period = None
            if period is None:
                continue
            self.entries.append(period)
            self.valid_rows.append(row)
            self.rendered.append(record if record is not None else row)
        self.malformed = self.answered - len(self.entries)
        self.coverage = coverage
        self.scope = scope
        if coverage is not None:
            # The answer's row count is what the caller can use, never the raw count.
            coverage.rows = max(0, coverage.rows - self.answered + len(self.valid_rows))
        if self.malformed and coverage is not None:
            coverage.gap(
                scope,
                MalformedEntriesError(f"{self.malformed} directory entry(ies) carry no valid period and were skipped"),
            )
            coverage.truncated = True

    @property
    def state(self) -> Literal["empty", "malformed", "mixed", "clean"]:
        if not self.answered:
            return "empty"
        if not self.entries:
            return "malformed"
        return "mixed" if self.malformed else "clean"

    def latest(self, *, year: int | None, quarter: int | None) -> tuple[int, int] | None:
        """The latest entry matching the given dimension(s) (a lone year -> its latest quarter, a lone
        quarter -> the latest year with it); ``None`` when none matches."""
        candidates = [
            (y, q) for y, q in self.entries if (year is None or y == year) and (quarter is None or q == quarter)
        ]
        return max(candidates) if candidates else None

    def require_usable(self) -> None:
        """A directory with nothing valid is a reported failure, never an empty success."""
        if self.state == "malformed":
            raise MalformedDirectoryError(f"{self.scope}: the directory carries no valid period entry")


async def read_period_directory(
    fetch: Callable[[], Awaitable[list[dict[str, Any]]]],
    *,
    coverage: SourceCoverage | None,
    scope: str,
    year_key: str = "year",
    quarter_key: str = "quarter",
    row_schema: type | None = None,
    row_transform: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> PeriodDirectory:
    """Read a period directory *whole* (valid, malformed and empty entries alike: the per-row shape
    check must not pre-filter it) and classify it, judging each entry by its use when the caller
    renders it (``row_schema`` / ``row_transform``)."""
    from openbb_finance.models._fmp_paging import read_snapshot

    rows = await read_snapshot(fetch, coverage=coverage, scope=scope) if coverage is not None else await fetch()
    return PeriodDirectory(
        rows,
        coverage,
        scope=scope,
        year_key=year_key,
        quarter_key=quarter_key,
        row_schema=row_schema,
        row_transform=row_transform,
    )


class MalformedEntriesError(ValueError):
    """Some directory entries named no valid period (the page is a mixed one)."""


def day_segments(start: dateType, end: dateType, size: int) -> list[tuple[dateType, dateType]]:
    """Split ``[start, end]`` into closed segments of at most *size* days (ascending).

    ``cursor + size`` can overflow ``date.MAXYEAR`` for a far-future window (e.g. 9999-12-31): the
    addition is guarded so the segment simply ends at ``end`` instead of raising.
    """
    from datetime import timedelta

    segments: list[tuple[dateType, dateType]] = []
    cursor = start
    while cursor <= end:
        try:
            candidate = cursor + timedelta(days=size - 1)
        except OverflowError:
            candidate = end
        seg_end = min(end, candidate)
        segments.append((cursor, seg_end))
        try:
            cursor = seg_end + timedelta(days=1)
        except OverflowError:
            break
    return segments


async def read_segments(
    fetch_segment: Callable[[dateType, dateType], Awaitable[list[dict[str, Any]]]],
    *,
    start: dateType,
    end: dateType,
    segment_days: int,
    coverage: SourceCoverage,
    endpoint: str,
    validate_window: bool = True,
) -> list[dict[str, Any]]:
    """Read a dated series in closed ``<= segment_days`` segments (ascending) under the command budget.

    Each segment is one CV request recorded on *coverage*. A segment that fails **after** rows were
    read keeps the rows and records its date range as a gap (the plan: partial segment failures keep
    the observations read and name the failed ranges); a budget refusal ends the chain with the
    remaining ranges recorded as gaps. When the first segment fails the error propagates (nothing
    was read: the caller raises the redacted ``QueryError``).

    ``validate_window`` checks ``start <= end`` (a reversed window is a parameter error) and that
    the dates are real calendar days.
    """
    if validate_window and start > end:
        raise ValueError("start_date is after end_date")
    rows: list[dict[str, Any]] = []
    answered_ranges: list[tuple[dateType, dateType]] = []  # segments that produced a valid answer
    setattr(coverage, "answered_ranges", answered_ranges)  # the caller diagnoses exactly these

    def _in_segment(batch: list[dict[str, Any]], seg_start: dateType, seg_end: dateType) -> list[dict[str, Any]]:
        # A segment's rows are bounded by the segment *before* they are pooled: an upstream overrun (a
        # segment answering the next segment's first day) must not take that day's de-duplication key
        # ahead of the next segment's own observation of it, nor appear under a window it is outside.
        kept = [r for r in batch if seg_start.isoformat() <= str(r.get("date") or "")[:10] <= seg_end.isoformat()]
        if len(kept) != len(batch):
            coverage.note(
                f"{endpoint}/{seg_start.isoformat()}..{seg_end.isoformat()}",
                RuntimeError(f"{len(batch) - len(kept)} row(s) outside the requested segment were dropped"),
            )
        return kept

    for seg_start, seg_end in day_segments(start, end, segment_days):
        scope = f"{endpoint}/{seg_start.isoformat()}..{seg_end.isoformat()}"
        first = not coverage.answered and not coverage.gaps
        try:
            batch = _in_segment(await fetch_segment(seg_start, seg_end), seg_start, seg_end)
        except RequestBudgetSpent as exc:
            # The stop names the whole unread tail, not just the segment it hit: the plan's loss-range
            # rule (AC5) — a caller reading ``coverage`` sees every day that was never requested.
            coverage.gap(scope, exc)
            coverage.gap(
                f"{endpoint}/{seg_start.isoformat()}..{end.isoformat()} unread",
                RuntimeError(
                    f"the request budget stopped the read; {seg_start.isoformat()}..{end.isoformat()} not read"
                ),
            )
            coverage.truncated = True
            if not rows and coverage.answered == 0:
                raise
            break
        except Exception as exc:  # noqa: BLE001
            from openbb_finance.models._fmp_paging import _classify
            from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

            if isinstance(exc, ConvexValueMixedRows):
                # A mixed segment is a valid answer: its valid rows are kept (already normalized like
                # a clean page's), the malformed ones are a named gap on this segment.
                coverage.ok(len(exc.rows))
                coverage.gap(scope, exc)
                coverage.truncated = True
                rows.extend(_in_segment(exc.rows, seg_start, seg_end))
                answered_ranges.append((seg_start, seg_end))
                continue
            _classify(coverage, exc, scope, first_page=first)
            coverage.truncated = True
            if not rows and coverage.answered == 0:
                raise
            if seg_end < end:
                # A failed segment ends the chain: the segments after it are never requested, and
                # that unread tail is named too (the plan: 中断须指明日期段).
                coverage.gap(
                    f"{endpoint}/{(seg_end + timedelta(days=1)).isoformat()}..{end.isoformat()} unread",
                    RuntimeError(
                        f"the read stopped at a failed segment; "
                        f"{(seg_end + timedelta(days=1)).isoformat()}..{end.isoformat()} not read"
                    ),
                )
            break
        coverage.ok(len(batch))
        rows.extend(batch)
        answered_ranges.append((seg_start, seg_end))
    return rows


def resolve_series_window(
    start: dateType | None, end: dateType | None, *, today: dateType, lookback: int
) -> tuple[dateType | None, dateType | None]:
    """``(start, end)`` of a series window, with the boundary contract shared by every dated series:

    - both given -> a validated closed interval (``start <= end``);
    - a lone ``end`` -> looks back ``lookback`` days (``end - (lookback - 1)``); a date too early for
      the look-back is a parameter error;
    - a lone ``start`` -> reads to *today*; a future start is a parameter error (no window exists);
    - neither -> ``(None, None)`` (the caller reads the upstream's latest stretch).
    """
    if start is not None and end is not None:
        if start > end:
            raise ValueError("start_date is after end_date")
        return start, end
    if end is not None:
        try:
            return end - timedelta(days=lookback - 1), end
        except OverflowError as exc:
            # A date too early for the look-back (0001-01-01 minus 1,825 days) is a parameter error,
            # never an arithmetic failure after the request has been shaped.
            raise ValueError(f"end_date {end.isoformat()} is out of range for a {lookback}-day look-back") from exc
    if start is not None:
        if start > today:
            # A lone *future* start date has no closed window to read: it is a parameter error, not a
            # one-day window ending on the same future day (which the upstream would answer with nothing).
            raise ValueError(f"start_date {start.isoformat()} is in the future (today is {today.isoformat()})")
        return start, today
    return None, None
