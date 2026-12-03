"""Company reference from ConvexValue /fmp/stable.

Commands: ``equity.profile``, ``equity.peers``, ``equity.executives``, ``equity.compensation``,
``equity.employees``, ``equity.market-cap``, ``equity.share-statistics``, ``equity.lookup``.

| command | CV path |
|---|---|
| ``profile`` | ``profile`` (symbol) / ``profile-cik`` (cik); ``view=sec`` -> ``sec-profile`` |
| ``peers`` | ``stock-peers`` |
| ``executives`` | ``key-executives`` |
| ``compensation`` | ``governance-executive-compensation`` (``year``: most recent by default, ``0`` = all) |
| ``employees`` | ``historical-employee-count`` (history); ``latest=True`` -> ``employee-count`` (newest period) |
| ``market-cap`` | ``historical-market-capitalization`` (single symbol, <=1825-day segments) |
| | ``market-capitalization`` (snapshot) / ``market-capitalization-batch`` (explicit multi) |
| | ``market-capitalization-batch`` (explicit multi-symbol snapshot) |
| | or ``market-capitalization-batch`` (explicit multi-symbol snapshot) |
| ``share-statistics`` | ``shares-float`` (one symbol) / ``shares-float-all`` (whole market, 1000 rows/page) |
| ``lookup`` | ``search-{cik,cusip,isin,exchange-variants}`` |

Every command is a single CV source: all requests failing is a redacted ``QueryError``; an empty answer is an
empty success.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date as dateType
from datetime import datetime, timedelta
from typing import Any, ClassVar, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.equity_info import EquityInfoData
from openbb_core.provider.standard_models.equity_peers import EquityPeersData
from openbb_core.provider.standard_models.equity_search import EquitySearchData
from openbb_core.provider.standard_models.executive_compensation import ExecutiveCompensationData
from openbb_core.provider.standard_models.historical_employees import HistoricalEmployeesData
from openbb_core.provider.standard_models.historical_market_cap import HistoricalMarketCapData
from openbb_core.provider.standard_models.key_executives import KeyExecutivesData
from openbb_core.provider.standard_models.share_statistics import ShareStatisticsData
from pydantic import Field, field_validator, model_validator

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
    _bool_flag,
    cv_rows,
    field_check,
    merge_aliases,
    model_keys,
    read_segments,
    resolve_series_window,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD, series_window_rule
from openbb_finance.models._routed import collector_from
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none, sort_rows_standard
from openbb_finance.models._windows import utc_instant, utc_today

#: Longest span (days) asked of historical-market-capitalization per request; the default window is 1825 days.
MARKET_CAP_SEGMENT_DAYS = 1825
MARKET_CAP_LOOKBACK_DAYS = 1825


async def _single(collector: SourceCollector | None, fetch: Any) -> Any:
    """Run a single-source CV read inside the command budget; zero answered requests -> ``QueryError``.

    *fetch* receives the coverage object and returns a row list or an ``ExtractedRows``; the coverage —
    which this helper owns — is mirrored onto the collector here, once, whatever path *fetch* took.
    """
    coverage = SourceCoverage("convexvalue")
    with paging.cv_request_scope(need=None):
        result = await fetch(coverage)
    # *fetch* returns a bare row list, a ``(rows, meta)`` pair, or an ExtractedRows: the rows are what
    # the recorder mirrors, whatever the shape.
    rows = result[0] if isinstance(result, tuple) else result  # ExtractedRows *is* the row list
    record_coverage(collector, coverage, rows if isinstance(rows, list) else [])
    return result


def _fail_if_nothing(coverage: SourceCoverage, rows: list[Any]) -> None:
    if coverage.answered == 0 and coverage.gaps:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source="convexvalue")
    del rows


# --------------------------------------------------------------------------- #
# equity.profile
# --------------------------------------------------------------------------- #


class FinanceProfileQueryParams(QueryParams):
    """Company profile query."""

    symbol: str | None = Field(default=None, description="Ticker. Mutually exclusive with cik.")
    cik: str | None = Field(default=None, description="CIK (leading zeros kept). Mutually exclusive with symbol.")
    view: Literal["fmp", "sec"] = Field(
        default="fmp", description="fmp (profile / profile-cik) or sec (sec-profile, SEC registry data)."
    )

    @model_validator(mode="after")
    def _validate(self) -> FinanceProfileQueryParams:
        if bool(self.symbol) == bool(self.cik):
            raise ValueError("exactly one of symbol or cik is required")
        return self


class FinanceProfileData(EquityInfoData):
    """Company profile (FMP ``profile`` field set; ``view=sec`` fills the SEC registry names)."""

    __alias_dict__ = {
        "name": "companyName",
        "stock_exchange": "exchange",
        "company_url": "website",
        "hq_address1": "address",
        "hq_address_city": "city",
        "hq_address_postal_code": "zip",
        "hq_state": "state",
        "hq_country": "country",
        "business_phone_no": "phone",
        "industry_category": "industry",
        "employees": "fullTimeEmployees",
        "long_description": "description",
        "first_stock_price_date": "ipoDate",
        "last_price": "price",
        "volume_avg": "averageVolume",
        "annualized_dividend_amount": "lastDividend",
        # SEC profile (view=sec)
        "legal_name": "registrantName",
        "entity_status": "isActive",
        "business_address": "businessAddress",
        "latest_filing_date": "latestFilingDate",
        "irs_number": "irsNo",
    }

    name: str | None = Field(default=None)
    symbol: str | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)
    cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    isin: str | None = Field(default=None, coerce_numbers_to_str=True)
    stock_exchange: str | None = Field(default=None)
    exchange_full_name: str | None = Field(default=None)
    currency: str | None = Field(default=None)
    market_cap: int | float | None = Field(default=None)
    last_price: float | None = Field(default=None)
    year_high: float | None = Field(default=None, description="52-week high (FMP ``range``).")
    year_low: float | None = Field(default=None, description="52-week low (FMP ``range``).")
    volume_avg: int | float | None = Field(default=None)
    annualized_dividend_amount: float | None = Field(default=None)
    beta: float | None = Field(default=None)
    is_etf: bool | None = Field(default=None)
    is_actively_trading: bool | None = Field(default=None)
    is_adr: bool | None = Field(default=None)
    is_fund: bool | None = Field(default=None)
    image: str | None = Field(default=None)
    sector: str | None = Field(default=None)
    industry: str | None = Field(default=None)
    view: str | None = Field(default=None, description="fmp or sec (the source view of this record).")
    # SEC registry fields (view=sec)
    entity_status: str | None = Field(default=None, description="SEC ``isActive`` trading status, as text.")
    fiscal_year_end: str | None = Field(default=None)
    sic: str | None = Field(default=None)
    sic_description: str | None = Field(default=None)
    filing_url: str | None = Field(default=None, description="Latest filing URL (SEC view).")
    state_of_incorporation: str | None = Field(default=None)
    former_names: list[dict[str, Any]] | None = Field(default=None, description="Former registrant names (SEC view).")


_MISSING_MARKERS = frozenset({"", "NA", "N/A"})

#: Alias keys the generic merge must leave alone because a view consumes them as its own *input*
#: (SEC's ``isActive`` is the status input; the FMP view's flag merge consumes the key itself).
_PROFILE_ROW_VIEW_INPUTS: dict[str, tuple[str, ...]] = {"entity_status": ("isActive",)}


def _profile_row(row: dict[str, Any], view: str) -> dict[str, Any]:
    # FMP prints missing values as "" / "NA" / "N/A": read them as null (a real 0 / False stays).
    # Done first, so every field below — the SEC status included — sees the cleaned value.
    out: dict[str, Any] = {
        k: (None if (isinstance(v, str) and v.strip().upper() in _MISSING_MARKERS) else v) for k, v in row.items()
    }
    out["view"] = view
    # SEC's ``isActive`` is the status *input* (derived below): pulled before the generic merge so
    # it is validated as a status and never joins a group as a printed candidate.
    active = out.pop("isActive", None) if view == "sec" else None
    low, high = (None, None)
    # The price range is read from the key its view prints — the SEC view ``fiftyTwoWeekRange``, the
    # FMP view ``range`` — and falls back to the other only when that key is *explicitly* missing
    # (absent / null): a falsy value (``[]``, ``{}``, ``False``, ``0``) is a present value of the
    # wrong type, not a missing one. Whatever is read must be text of the form "low - high".
    primary, secondary = ("fiftyTwoWeekRange", "range") if view == "sec" else ("range", "fiftyTwoWeekRange")
    rng = out.get(primary)
    if rng is None:  # absent or an explicit null / missing marker: the other view's key is read
        rng = out.get(secondary)
    if rng is not None:
        if not isinstance(rng, str):
            raise ValueError(f"price range is not text: {rng!r}")
        parts = rng.split("-")
        if len(parts) != 2:
            raise ValueError(f"price range does not parse: {rng!r}")
        try:
            low, high = float(parts[0]), float(parts[1])
        except ValueError as exc:
            raise ValueError(f"price range does not parse: {rng!r}") from exc
    # Every profile field is merged through its model keys into the model's validation alias, so a
    # printed standard name beside its camelCase alias (``market_cap`` / ``marketCap``) can never
    # disagree between the model attribute and the serialized extra. This runs FIRST: every printed
    # value is validated against its field's declared type before any derived value is selected.
    for field, info in FinanceProfileData.model_fields.items():
        if field == "view":
            continue
        target = info.validation_alias if isinstance(info.validation_alias, str) else field
        keys = tuple(
            k for k in model_keys(FinanceProfileData, field) if k not in _PROFILE_ROW_VIEW_INPUTS.get(field, ())
        )
        out = merge_aliases(
            out,
            target,
            keys,
            check=field_check(FinanceProfileData, field),
            missing=_MISSING_MARKERS,
        )
    # The derived prices (from the range text) take precedence over printed ``yearLow`` / ``yearHigh``
    # when the range was read; when no range was given the printed values stand (a field the model
    # accepts is a legitimate source — never overwritten with null for lack of a derived input).
    for target, derived in (("yearLow", low), ("yearHigh", high)):
        if derived is not None:
            out[target] = derived
    # Both raw range keys are consumed: whichever was not read must not survive as an unvalidated extra.
    out.pop("fiftyTwoWeekRange", None)
    out.pop("range", None)
    # The trading-flag group: the model's keys in both views, plus SEC's status key as an extra
    # candidate in the FMP view (there the two key names name one bool fact — they must agree, or
    # the row is malformed). The generic merge above already validated the printed candidates.
    flag_keys = model_keys(FinanceProfileData, "is_actively_trading")
    if view != "sec":
        out = merge_aliases(out, "isActivelyTrading", flag_keys + ("isActive",), check=_bool_flag)
    if view == "sec":
        # ``active`` was pulled before the merge loop; the printed status candidates were validated
        # by it. A valid derived status wins; a printed value that the derivation would mask must
        # still be a text (an int / a container beside a valid ``isActive`` is a malformed print).
        printed = out.get("entityStatus")
        if active is not None and printed is not None and (not isinstance(printed, str) or not printed.strip()):
            raise ValueError(f"entityStatus is not a status: {printed!r}")
        if active is None:
            out.setdefault("entityStatus", None)  # a missing status is missing
        elif isinstance(active, bool) or str(active).strip().lower() in {"true", "false"}:
            out["entityStatus"] = "active" if (active is True or str(active).strip().lower() == "true") else "inactive"
        else:
            raise ValueError(f"isActive is not a status: {active!r}")  # the row is malformed
        sic = out.get("sic")
        if sic is None:
            out["sic"] = None
        elif isinstance(sic, (bool, list, dict)):
            raise ValueError(f"sic is not a code: {sic!r}")
        else:
            out["sic"] = str(sic)
    # The record must still name an entity after the missing markers were normalized to null: a row
    # whose every identifier was ``"N/A"`` / blank names no company and is malformed.
    if not any(out.get(k) not in (None, "") for k in ("cik", "symbol", "legalName", "name")):
        raise ValueError("the profile row names no entity (every identifier is missing)")
    return out


# Raw identity keys whose standard field carries further model-declared aliases (F118): a SEC row
# printed only ``legalName`` (or only ``companyName``) is identified by the shared row boundary too.
_fmp._STANDARD_BY_RAW[FinanceProfileData] = {"legalName": "legal_name", "companyName": "name"}


@command("equity.profile", "公司资料（ConvexValue/FMP profile / profile-cik / sec-profile）")
class FinanceProfileFetcher(Fetcher[FinanceProfileQueryParams, list[FinanceProfileData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceProfileQueryParams:
        return FinanceProfileQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceProfileQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)
        if query.view == "sec":
            endpoint, fixed = "sec-profile", {"symbol": query.symbol} if query.symbol else {"cik": query.cik}
        elif query.cik:
            endpoint, fixed = "profile-cik", {"cik": query.cik}
        else:
            endpoint, fixed = "profile", {"symbol": query.symbol}

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            # The transform runs inside the shape check, so the row-schema judge sees the row exactly
            # as the model will (SEC ``isActive`` -> ``entity_status`` text etc.).
            rows = await paging.read_snapshot(
                lambda: cv_rows(endpoint, collector, lambda r: _profile_row(r, query.view), **fixed),
                coverage=coverage,
                scope=endpoint,
            )
            _fail_if_nothing(coverage, rows)
            return extracted_page(rows, None, coverage, collector=collector)  # profile: one record, no limit

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinanceProfileQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceProfileData]]:
        del kwargs
        records = [FinanceProfileData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records), "view": query.view}
        extraction_metadata(data, into=meta)
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# equity.peers
# --------------------------------------------------------------------------- #


class FinancePeersQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)


class FinancePeersData(EquityPeersData):
    """One peer of the requested company."""

    __alias_dict__ = {"name": "companyName", "market_cap": "mktCap"}

    symbol: str | None = Field(default=None)
    name: str | None = Field(default=None)
    price: float | None = Field(default=None)
    market_cap: int | float | None = Field(default=None)


def _aliased_row(model: type) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """A transform that maps the row's keys onto the model's *standard* field names (through the
    model's alias dictionary), every value untouched — no validation, no coercion here, so the
    shared check that follows is the first and only place the values are judged (a ``salary: true``
    reaches it as ``True`` and is refused, never coerced to ``1`` first). The downstream filter /
    sort then reads the validated record's values (compensation re-validates through the model in
    ``transform_data``, as every command does)."""

    def _transform(row: dict[str, Any]) -> dict[str, Any]:
        alias_dict: dict[str, str] = getattr(model, "__alias_dict__", {}) or {}
        out = dict(row)
        for standard, upstream in alias_dict.items():
            if upstream in row and standard not in row:
                out[standard] = row[upstream]
        return out

    return _transform


def _peers_row(row: dict[str, Any]) -> dict[str, Any]:
    """``stock-peers`` row -> the standard model's names (``mktCap`` -> ``market_cap``)."""
    out = dict(row)
    out["market_cap"] = row.get("mktCap")
    return out


@command("equity.peers", "同行公司（ConvexValue/FMP stock-peers），按市值降序")
class FinancePeersFetcher(Fetcher[FinancePeersQueryParams, list[FinancePeersData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinancePeersQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinancePeersQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinancePeersQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            # The transform runs inside the shape check, so the row schema judges the normalized row
            # (``mktCap="200"`` is a malformed peer, never an arithmetic failure at sort time).
            rows = await paging.read_snapshot(
                lambda: cv_rows("stock-peers", collector, _peers_row, symbol=query.symbol),
                coverage=coverage,
                scope="stock-peers",
            )
            _fail_if_nothing(coverage, rows)
            rows = sort_rows_standard(rows, FinancePeersData, "market_cap", "desc")
            return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinancePeersQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinancePeersData]]:
        del kwargs
        records = [FinancePeersData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# equity.executives
# --------------------------------------------------------------------------- #


class FinanceExecutivesQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)


class FinanceExecutivesData(KeyExecutivesData):
    """Key executive."""

    title: str | None = Field(default=None)
    name: str | None = Field(default=None)
    pay: int | float | None = Field(default=None)
    currency_pay: str | None = Field(default=None)
    gender: str | None = Field(default=None)
    year_born: int | None = Field(default=None)
    symbol: str | None = Field(default=None)
    since: str | None = Field(default=None, description="Year in role (as published).")


@command("equity.executives", "高管名单（ConvexValue/FMP key-executives）")
class FinanceExecutivesFetcher(Fetcher[FinanceExecutivesQueryParams, list[FinanceExecutivesData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceExecutivesQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceExecutivesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceExecutivesQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            rows = await paging.read_snapshot(
                lambda: cv_rows("key-executives", collector, symbol=query.symbol),
                coverage=coverage,
                scope="key-executives",
            )
            _fail_if_nothing(coverage, rows)
            return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinanceExecutivesQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceExecutivesData]]:
        del kwargs
        records = [FinanceExecutivesData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# equity.compensation
# --------------------------------------------------------------------------- #


class FinanceCompensationQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    year: int = Field(
        default=-1,
        description="-1 (default): the most recent year in the data; 0: every year available; otherwise that year.",
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)


class FinanceCompensationData(ExecutiveCompensationData):
    """Executive compensation record."""

    __alias_dict__ = {
        "company_name": "companyName",
        "industry": "industryTitle",
        "url": "link",
        "executive": "nameAndPosition",
        "report_date": "filingDate",
        "accepted_date": "acceptedDate",
    }

    symbol: str | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)
    report_date: dateType | None = Field(default=None)
    company_name: str | None = Field(default=None)
    executive: str | None = Field(default=None)
    year: int | None = Field(default=None)
    salary: int | float | None = Field(default=None)
    bonus: int | float | None = Field(default=None)
    stock_award: int | float | None = Field(default=None)
    option_award: int | float | None = Field(default=None)
    incentive_plan_compensation: int | float | None = Field(default=None)
    all_other_compensation: int | float | None = Field(default=None)
    total: int | float | None = Field(default=None)
    accepted_date: datetime | None = Field(
        default=None, description="Acceptance instant (offset-free stamps read as UTC)."
    )
    url: str | None = Field(default=None)

    @field_validator("accepted_date", mode="before", check_fields=False)
    @classmethod
    def _utc(cls, value: Any) -> Any:
        """The SEC acceptance stamp carries no offset: attach UTC (the convention for this library). An
        unparseable or out-of-range stamp is ``None`` (a missing instant), never a page failure."""
        return utc_instant(value)


@command("equity.compensation", "高管薪酬（ConvexValue/FMP governance-executive-compensation）")
class FinanceCompensationFetcher(Fetcher[FinanceCompensationQueryParams, list[FinanceCompensationData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceCompensationQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceCompensationQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceCompensationQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            # Normalized through the model inside the shape check: every row that reaches the filter
            # and the sort below *is* the validated record, so ``year`` is the int the model parsed
            # (``"2025"`` upstream), never the raw text the upstream printed.
            rows = await paging.read_snapshot(
                lambda: cv_rows(
                    "governance-executive-compensation",
                    collector,
                    _aliased_row(FinanceCompensationData),
                    symbol=query.symbol,
                ),
                coverage=coverage,
                scope="governance-executive-compensation",
            )
            _fail_if_nothing(coverage, rows)
            # Every row passed the shared check; read the *validated* values for the filter / sort
            # (an int ``year``, whatever the upstream printed — text or number).
            rows = [{**r, **FinanceCompensationData.model_validate(r).model_dump(exclude_none=False)} for r in rows]
            if query.year == 0:
                rows.sort(key=lambda r: r.get("year") or 0, reverse=True)
            else:
                year = query.year if query.year != -1 else max((r.get("year") or 0 for r in rows), default=-1)
                rows = [r for r in rows if (r.get("year") or -1) == year]
            return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinanceCompensationQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceCompensationData]]:
        del kwargs
        records = [FinanceCompensationData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# equity.employees
# --------------------------------------------------------------------------- #


class FinanceEmployeesQueryParams(QueryParams):
    symbol: str = Field(description="Ticker.")
    latest: bool = Field(
        default=False, description="True: only the most recent reporting period (employee-count); False: the history."
    )
    start_date: dateType | None = Field(default=None, description="History only: first report date (inclusive).")
    end_date: dateType | None = Field(default=None, description="History only: last report date (inclusive).")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["date", "symbol"] = Field(default="date", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)

    @model_validator(mode="after")
    def _validate(self) -> FinanceEmployeesQueryParams:
        if self.latest and (self.start_date or self.end_date):
            raise ValueError("latest=True cannot be combined with start_date/end_date")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date is after end_date")
        return self


class FinanceEmployeesData(HistoricalEmployeesData):
    """Reported employee count for one filing."""

    __alias_dict__ = {
        "company_name": "companyName",
        "employees": "employeeCount",
        "date": "periodOfReport",
        "source": "formType",
        "url": "source",
    }

    date: dateType | None = Field(default=None, description="Report period end.")
    symbol: str | None = Field(default=None)
    employees: int | None = Field(default=None)
    company_name: str | None = Field(default=None)
    source: str | None = Field(default=None, description="Form type the count comes from.")
    url: str | None = Field(default=None, description="Filing URL.")
    filing_date: dateType | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True)


@command("equity.employees", "员工人数（ConvexValue/FMP historical-employee-count；latest=True 取最新报告期）")
class FinanceEmployeesFetcher(Fetcher[FinanceEmployeesQueryParams, list[FinanceEmployeesData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEmployeesQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceEmployeesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEmployeesQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)
        endpoint = "employee-count" if query.latest else "historical-employee-count"

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            rows = await paging.read_snapshot(
                lambda: cv_rows(endpoint, collector, symbol=query.symbol), coverage=coverage, scope=endpoint
            )
            _fail_if_nothing(coverage, rows)
            rows = [r for r in rows if r.get("periodOfReport")]
            if not query.latest and (query.start_date or query.end_date):
                rows = [
                    r
                    for r in rows
                    if (not query.start_date or str(r["periodOfReport"])[:10] >= query.start_date.isoformat())
                    and (not query.end_date or str(r["periodOfReport"])[:10] <= query.end_date.isoformat())
                ]
            rows.sort(key=lambda r: str(r.get("periodOfReport") or ""), reverse=True)
            if query.latest:
                # One record: the newest reporting period (the endpoint may print several periods).
                newest = str(rows[0].get("periodOfReport") or "")[:10] if rows else ""
                rows = [r for r in rows if str(r.get("periodOfReport") or "")[:10] == newest][:1] if newest else []
                return extracted_page(rows, query.limit, coverage, collector=collector)
            return extracted_page(rows, None, coverage, collector=collector)  # finalize_list sorts/slices

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinanceEmployeesQueryParams, data: Any, **kwargs: Any
    ) -> AnnotatedResult[list[FinanceEmployeesData]]:
        del kwargs
        from openbb_finance.models._cv_list import finalize_list

        result = finalize_list(
            list(data), FinanceEmployeesData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(data, into=result.metadata)
        return result


# --------------------------------------------------------------------------- #
# equity.market-cap
# --------------------------------------------------------------------------- #


class FinanceMarketCapQueryParams(QueryParams):
    window_rule: ClassVar[dict[str, Any]] = series_window_rule(MARKET_CAP_LOOKBACK_DAYS)
    symbol: str | None = Field(default=None, description="Single ticker (history or snapshot).")
    symbols: list[str] | None = Field(
        default=None, description="Explicit multi-symbol snapshot (market-capitalization-batch)."
    )
    start_date: dateType | None = Field(default=None, description="History only: first date (inclusive).")
    end_date: dateType | None = Field(default=None, description="History only: last date (inclusive).")
    historical: bool = Field(
        default=False,
        description="Read the history (historical-market-capitalization) for a single symbol; with no dates the "
        f"{MARKET_CAP_LOOKBACK_DAYS} days ending today. False (default) reads the latest snapshot.",
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["date", "symbol"] = Field(default="date", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)

    @model_validator(mode="after")
    def _validate(self) -> FinanceMarketCapQueryParams:
        if self.symbols and self.symbol:
            raise ValueError("symbol and symbols are mutually exclusive")
        if not self.symbols and not self.symbol:
            raise ValueError("symbol or symbols is required")
        if self.symbols and (self.start_date or self.end_date or self.historical):
            raise ValueError("history is single-symbol only (use symbol with dates)")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date is after end_date")
        return self

    @property
    def wants_history(self) -> bool:
        return bool(self.symbol) and (self.historical or bool(self.start_date or self.end_date))


class FinanceMarketCapData(HistoricalMarketCapData):
    """Market capitalization on one date."""

    __alias_dict__ = {"market_cap": "marketCap"}

    date: dateType | None = Field(default=None)
    symbol: str | None = Field(default=None)
    market_cap: int | float | None = Field(default=None)


@command("equity.market-cap", "市值（ConvexValue/FMP）：历史 / 单股快照 / 显式多股快照")
class FinanceMarketCapFetcher(Fetcher[FinanceMarketCapQueryParams, list[FinanceMarketCapData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceMarketCapQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceMarketCapQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceMarketCapQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            if query.symbols:
                rows = await paging.read_snapshot(
                    lambda: cv_rows("market-capitalization-batch", collector, symbols=",".join(query.symbols or [])),
                    coverage=coverage,
                    scope="market-capitalization-batch",
                )
                return rows, paging.coverage_metadata(coverage)
            elif query.wants_history:
                # History: both dates given -> validated; a lone end -> the 1,825 days ending on it; a lone
                # start -> to today; neither (historical=True) -> the 1,825 days ending today.
                if query.start_date is None and query.end_date is None:
                    end = utc_today()
                    start = end - timedelta(days=MARKET_CAP_LOOKBACK_DAYS - 1)
                else:
                    start, end = resolve_series_window(
                        query.start_date, query.end_date, today=utc_today(), lookback=MARKET_CAP_LOOKBACK_DAYS
                    )
                assert start is not None and end is not None

                async def fetch_segment(seg_start: dateType, seg_end: dateType) -> list[dict[str, Any]]:
                    return await cv_rows(
                        "historical-market-capitalization",
                        collector,
                        symbol=query.symbol,
                        **{"from": seg_start.isoformat(), "to": seg_end.isoformat()},
                    )

                rows = await read_segments(
                    fetch_segment,
                    start=start,
                    end=end,
                    segment_days=MARKET_CAP_SEGMENT_DAYS,
                    coverage=coverage,
                    endpoint="historical-market-capitalization",
                )
                seen: set[str] = set()
                deduped: list[dict[str, Any]] = []
                for row in rows:
                    key = str(row.get("date") or "")[:10]
                    # A row outside the requested window is an upstream overrun: it is never returned
                    # under a window the caller did not ask for.
                    if key and key not in seen and start.isoformat() <= key <= end.isoformat():
                        seen.add(key)
                        deduped.append(row)
                rows = deduped
            else:
                rows = await paging.read_snapshot(
                    lambda: cv_rows("market-capitalization", collector, symbol=query.symbol),
                    coverage=coverage,
                    scope="market-capitalization",
                )
                _fail_if_nothing(coverage, rows)
                return rows, paging.coverage_metadata(coverage)
            _fail_if_nothing(coverage, rows)
            meta = paging.coverage_metadata(coverage)
            # No truncation here: finalize_list sorts on the standard names and applies the limit last.
            return rows, meta

        rows, extra_meta = await _single(collector, read)

        return ExtractedRows(rows, extra_meta)

    @staticmethod
    def transform_data(
        query: FinanceMarketCapQueryParams, data: Any, **kwargs: Any
    ) -> AnnotatedResult[list[FinanceMarketCapData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata
        from openbb_finance.models._cv_list import finalize_list

        meta = extraction_metadata(data)
        records = finalize_list(
            list(data), FinanceMarketCapData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        if meta:
            records.metadata.update(meta)
        return records


# --------------------------------------------------------------------------- #
# equity.share-statistics
# --------------------------------------------------------------------------- #


class FinanceShareStatisticsQueryParams(QueryParams):
    symbol: str | None = Field(
        default=None, description="Ticker (shares-float). Omit for the whole market (shares-float-all)."
    )
    # The default and the cap are the cross-market constants the runtime validates against, so the
    # published default (field, CLI --help, generated docs) and the executed one can never diverge.
    limit: int = Field(
        default=paging.DEFAULT_CROSS_MARKET_LIMIT,
        ge=1,
        le=paging.MAX_CROSS_MARKET_LIMIT,
        description="Whole-market snapshot: max records after sorting (default 200, cap 1000).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        le=paging.MAX_OFFSET,
        description=(
            "Whole-market snapshot: rows to skip after sorting, 0..1000 (the server-paginated "
            "shares-float-all feed is read in 1000-row pages; the same bound applies to the offset)."
        ),
    )
    sort_by: Literal["symbol", "free_float", "float_shares", "outstanding_shares"] = Field(
        default="symbol", description=SORT_BY_DESCRIPTION
    )
    sort_dir: SortDir = Field(default="asc", description=SORT_DIR_DESCRIPTION)


class FinanceShareStatisticsData(ShareStatisticsData):
    """Share statistics snapshot."""

    __alias_dict__ = {"url": "source"}

    symbol: str | None = Field(default=None)
    date: dateType | datetime | None = Field(default=None)
    free_float: float | None = Field(default=None, description="Free float percentage as published (e.g. 99.88).")
    float_shares: int | float | None = Field(default=None)
    outstanding_shares: int | float | None = Field(default=None)
    url: str | None = Field(default=None, description="Source document URL.")


@command("equity.share-statistics", "流通股统计（ConvexValue/FMP shares-float / shares-float-all 全市场分页）")
class FinanceShareStatisticsFetcher(Fetcher[FinanceShareStatisticsQueryParams, list[FinanceShareStatisticsData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceShareStatisticsQueryParams:
        params = dict(params)
        # The output page defaults to the cross-market 200 (cap 1000); the upstream request size stays
        # shares-float-all's own 1000-row page.
        params["limit"] = (
            require_positive_int_or_none(params.get("limit"), name="limit") or paging.DEFAULT_CROSS_MARKET_LIMIT
        )
        if params["limit"] > paging.MAX_CROSS_MARKET_LIMIT:
            raise ValueError(f"limit must be <= {paging.MAX_CROSS_MARKET_LIMIT}")
        from openbb_finance.models._transforms import require_non_negative_int

        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        if params.get("symbol") and params["offset"]:
            raise ValueError("offset must be 0 for a single symbol (shares-float answers one record)")
        # shares-float-all is server-paginated (1000 rows/page): the server's offset bound applies to
        # the caller's offset too, and has_more follows the same bound (validated before any request).
        if params["offset"] > paging.MAX_OFFSET:
            raise ValueError(f"offset must be <= {paging.MAX_OFFSET} for the whole-market snapshot")
        return FinanceShareStatisticsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceShareStatisticsQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> Any:
        del credentials
        collector = collector_from(kwargs)
        coverage = SourceCoverage("convexvalue")
        with paging.cv_request_scope(need=None):
            if query.symbol:
                rows = await paging.read_snapshot(
                    lambda: cv_rows("shares-float", collector, symbol=query.symbol),
                    coverage=coverage,
                    scope="shares-float",
                )
                _fail_if_nothing(coverage, rows)
                # One snapshot, sorted on the standard field before the caller's limit cuts it (the
                # single-entity contract); the page contract and the coverage go through the shared exit.
                rows = sort_rows_standard(rows, FinanceShareStatisticsData, query.sort_by, query.sort_dir)
                return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

            async def fetch_page(page: int) -> list[dict[str, Any]]:
                return await cv_rows("shares-float-all", collector, page=page, limit=paging.SHARES_FLOAT_ALL_PAGE_SIZE)

            # The whole-market snapshot is read to its empty page, sorted once on the standard
            # field names and sliced with any non-negative offset (the plan: a snapshot's page count
            # is independent of the caller's limit).
            rows = await paging.read_pages_to_end(fetch_page, coverage=coverage, scope="shares-float-all")
            _fail_if_nothing(coverage, rows)
            rows = sort_rows_standard(rows, FinanceShareStatisticsData, query.sort_by, query.sort_dir)
            page_rows, meta = paging.slice_metadata(
                rows, offset=query.offset, limit=query.limit, truncated=coverage.truncated, max_offset=paging.MAX_OFFSET
            )
            meta["filtered"] = len(rows)
            meta.update(paging.coverage_metadata(coverage))
            from openbb_finance.models._coverage import ExtractedRows

            record_coverage(collector, coverage, page_rows)
            return ExtractedRows(page_rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceShareStatisticsQueryParams, data: Any, **kwargs: Any
    ) -> AnnotatedResult[list[FinanceShareStatisticsData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        records = [FinanceShareStatisticsData.model_validate(row) for row in data]
        return AnnotatedResult(
            result=records, metadata=extraction_metadata(data) or {"returned": len(records), "filtered": len(records)}
        )


# --------------------------------------------------------------------------- #
# equity.lookup
# --------------------------------------------------------------------------- #


class FinanceLookupQueryParams(QueryParams):
    cik: str | None = Field(default=None, description="CIK (leading zeros kept).")
    cusip: str | None = Field(default=None, description="CUSIP.")
    isin: str | None = Field(default=None, description="ISIN.")
    symbol: str | None = Field(
        default=None, description="Security code (exchange variants: every listing of the company)."
    )
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)

    @model_validator(mode="after")
    def _validate(self) -> FinanceLookupQueryParams:
        if sum(1 for v in (self.cik, self.cusip, self.isin, self.symbol) if v) != 1:
            raise ValueError("exactly one of cik, cusip, isin or symbol is required")
        return self


class FinanceLookupData(EquitySearchData):
    """A listing identified by CIK / CUSIP / ISIN / exchange variant (the standard equity search record
    plus the identifiers the endpoint provides)."""

    symbol: str | None = Field(default=None, description="Security code on its exchange.")
    name: str | None = Field(default=None)
    cik: str | None = Field(default=None, coerce_numbers_to_str=True, description="CIK with leading zeros.")
    cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    isin: str | None = Field(default=None, coerce_numbers_to_str=True)
    stock_exchange: str | None = Field(default=None, description="Exchange short name (e.g. NASDAQ).")
    exchange_full_name: str | None = Field(default=None)
    currency: str | None = Field(default=None)
    market_cap: int | float | None = Field(default=None)
    price: float | None = Field(default=None)
    beta: float | None = Field(default=None)
    exchange_variants: str | None = Field(
        default=None, description="Other listings of the same company (exchange-variants)."
    )


def _lookup_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["stock_exchange"] = row.get("exchange")
    out["exchange_full_name"] = row.get("exchangeFullName")
    out["name"] = row.get("name") or row.get("companyName")
    out["price"] = row.get("price")
    out["market_cap"] = row.get("marketCap")
    if "exchange" in row:
        out.pop("exchange", None)
    return out


@command("equity.lookup", "标识查询（ConvexValue/FMP search-cik / cusip / isin / exchange-variants，四选一）")
class FinanceLookupFetcher(Fetcher[FinanceLookupQueryParams, list[FinanceLookupData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceLookupQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceLookupQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceLookupQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = collector_from(kwargs)
        endpoint, fixed = next(
            (ep, {key: value})
            for key, ep, value in (
                ("cik", "search-cik", query.cik),
                ("cusip", "search-cusip", query.cusip),
                ("isin", "search-isin", query.isin),
                ("symbol", "search-exchange-variants", query.symbol),
            )
            if value
        )

        async def read(coverage: SourceCoverage) -> list[dict[str, Any]]:
            # The transform runs inside the shape check, so the row schema judges each row exactly as
            # the model will see it.
            rows = await paging.read_snapshot(
                lambda: cv_rows(endpoint, collector, _lookup_row, **fixed), coverage=coverage, scope=endpoint
            )
            _fail_if_nothing(coverage, rows)
            rows.sort(key=lambda r: str(r.get("symbol") or ""))
            return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

        return await _single(collector, read)

    @staticmethod
    def transform_data(
        query: FinanceLookupQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceLookupData]]:
        del kwargs
        records = [FinanceLookupData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(
            data, into=meta
        )  # merges; a local truncation is kept  # the read's named gaps travel with the records
        return AnnotatedResult(result=records, metadata=meta)


__all__ = [
    "FinanceCompensationData",
    "FinanceCompensationFetcher",
    "FinanceCompensationQueryParams",
    "FinanceEmployeesData",
    "FinanceEmployeesFetcher",
    "FinanceEmployeesQueryParams",
    "FinanceExecutivesData",
    "FinanceExecutivesFetcher",
    "FinanceExecutivesQueryParams",
    "FinanceLookupData",
    "FinanceLookupFetcher",
    "FinanceLookupQueryParams",
    "FinanceMarketCapData",
    "FinanceMarketCapFetcher",
    "FinanceMarketCapQueryParams",
    "FinancePeersData",
    "FinancePeersFetcher",
    "FinancePeersQueryParams",
    "FinanceProfileData",
    "FinanceProfileFetcher",
    "FinanceProfileQueryParams",
    "FinanceShareStatisticsData",
    "FinanceShareStatisticsFetcher",
    "FinanceShareStatisticsQueryParams",
]
