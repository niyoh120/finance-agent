"""ETF reference and fund disclosures from ConvexValue /fmp/stable: ``etf.info``, ``etf.countries``,
``etf.equity-exposure``, ``etf.nport-disclosure``.

| command | CV path | notes |
|---|---|---|
| ``info`` | ``etf/info`` | fund profile (issuer, AUM, NAV, expense ratio) |
| ``info`` | ``etf/info`` | fund profile (issuer, AUM, NAV, expense ratio) |
| ``countries`` | ``etf/country-weightings`` | country weights; queried symbol attached; percent -> fraction |
| ``equity-exposure`` | ``etf/asset-exposure`` | input a stock, output the ETFs holding it (reverse of etf.holdings) |

``nport-disclosure``: with ``year`` **and** ``quarter`` the holdings are read directly; missing either, the
``funds/disclosure-dates`` directory is read once and the latest entry matching the given dimension (``year``)
is used. An empty directory or no match is an empty success; a fully specified period is never replaced.
``symbol`` accepts a fund ticker or a numeric CIK.
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.etf_countries import EtfCountriesData
from openbb_core.provider.standard_models.etf_equity_exposure import EtfEquityExposureData
from openbb_core.provider.standard_models.etf_info import EtfInfoData
from openbb_core.provider.standard_models.nport_disclosure import NportDisclosureData
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import QueryError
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
    cv_rows,
    read_period_directory,
    require_period_params,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import (
    SortDir,
    require_bounded_limit,
    require_non_negative_int,
    require_positive_int_or_none,
    sort_rows_standard,
)
from openbb_finance.models._windows import utc_instant


def _fail_if_nothing(coverage: SourceCoverage, rows: list[Any]) -> None:
    if coverage.answered == 0 and coverage.gaps:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source="convexvalue")
    del rows


# --------------------------------------------------------------------------- #
# etf.info
# --------------------------------------------------------------------------- #


class FinanceEtfInfoQueryParams(QueryParams):
    symbol: str = Field(description="ETF ticker.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)


class FinanceEtfInfoData(EtfInfoData):
    """ETF profile."""

    __alias_dict__ = {
        "issuer": "etfCompany",
        "cusip": "securityCusip",
        "aum": "assetsUnderManagement",
        "nav": "netAssetValue",
        "currency": "navCurrency",
        "volume_avg": "avgVolume",
        "updated": "updatedAt",
        "inception_date": "inceptionDate",
    }

    symbol: str | None = Field(default=None)
    name: str | None = Field(default=None)
    issuer: str | None = Field(default=None)
    domicile: str | None = Field(default=None)
    website: str | None = Field(default=None)
    description: str | None = Field(default=None)
    inception_date: dateType | None = Field(default=None)
    cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    isin: str | None = Field(default=None, coerce_numbers_to_str=True)
    asset_class: str | None = Field(default=None)
    currency: str | None = Field(default=None)
    holdings_count: int | None = Field(default=None)
    aum: float | None = Field(default=None, description="Assets under management.")
    expense_ratio: float | None = Field(default=None, description="Expense ratio as published (percent points).")
    nav: float | None = Field(default=None, description="Net asset value.")
    volume_avg: int | float | None = Field(default=None)
    updated: datetime | None = Field(default=None)


@command("etf.info", "ETF 资料（ConvexValue/FMP etf/info）")
class FinanceEtfInfoFetcher(Fetcher[FinanceEtfInfoQueryParams, list[FinanceEtfInfoData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfInfoQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceEtfInfoQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfInfoQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await paging.read_snapshot(
            lambda: cv_rows("etf/info", kwargs.get("collector"), symbol=query.symbol),
            coverage=coverage,
            scope="etf/info",
        )
        _fail_if_nothing(coverage, rows)
        return extracted_page(rows, query.limit, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceEtfInfoQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceEtfInfoData]]:
        del kwargs
        records = [FinanceEtfInfoData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# etf.countries
# --------------------------------------------------------------------------- #


class FinanceEtfCountriesQueryParams(QueryParams):
    symbol: str = Field(description="ETF ticker.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["weight", "country"] = Field(default="weight", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceEtfCountriesData(EtfCountriesData):
    """Country exposure of an ETF (the queried fund attached to each row)."""

    symbol: str | None = Field(default=None, description="The queried ETF.")
    country: str | None = Field(default=None, description="Country of the exposure.")
    weight: float | None = Field(default=None, description="Weight as a normalized fraction (99.5% -> 0.995).")


def _country_row(symbol: str, row: dict[str, Any]) -> dict[str, Any]:
    # A missing weight ("", "NA", null) is None; a printed 0 / "0%" is a real zero and stays 0.0;
    # a weight that is text but none of those ("garbage") raises, and the row is malformed.
    raw = row.get("weightPercentage")
    weight = str(raw).replace("%", "").strip() if raw is not None else ""
    if weight in {"", "NA", "N/A"}:
        pct = None
    else:
        pct = float(weight) / 100.0  # ValueError -> the row is malformed (the shape check catches it)
    return {"symbol": symbol, "country": row.get("country"), "weight": pct}


@command("etf.countries", "ETF 国家权重（ConvexValue/FMP etf/country-weightings，百分数转小数）")
class FinanceEtfCountriesFetcher(Fetcher[FinanceEtfCountriesQueryParams, list[FinanceEtfCountriesData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfCountriesQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceEtfCountriesQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfCountriesQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        # The transform runs inside the shape check, so the row schema judges the normalized record
        # (a weight that will not parse is a malformed row, never a silent null).
        rows = await paging.read_snapshot(
            lambda: cv_rows(
                "etf/country-weightings",
                kwargs.get("collector"),
                lambda r: _country_row(query.symbol, r),
                symbol=query.symbol,
            ),
            coverage=coverage,
            scope="etf/country-weightings",
        )
        _fail_if_nothing(coverage, rows)
        out = [r for r in rows if r.get("country")]
        out = sort_rows_standard(out, FinanceEtfCountriesData, query.sort_by, query.sort_dir)
        return extracted_page(out, query.limit, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceEtfCountriesQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceEtfCountriesData]]:
        del kwargs
        records = [FinanceEtfCountriesData.model_validate(row) for row in data]
        meta: dict[str, Any] = {
            "returned": len(records),
            "filtered": len(records),
            "sort_by": query.sort_by,
            "sort_dir": query.sort_dir,
        }
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# etf.equity-exposure
# --------------------------------------------------------------------------- #


class FinanceEtfExposureQueryParams(QueryParams):
    symbol: str = Field(description="Underlying equity ticker. Returns the ETFs that hold it.")
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["weight", "market_value", "etf_symbol"] = Field(default="weight", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceEtfExposureData(EtfEquityExposureData):
    """One ETF's exposure to the requested equity."""

    __alias_dict__ = {
        "equity_symbol": "asset",
        "etf_symbol": "symbol",
        "shares": "sharesNumber",
        "weight": "weightPercentage",
        "market_value": "marketValue",
    }

    equity_symbol: str | None = Field(default=None, description="The requested equity.")
    etf_symbol: str | None = Field(default=None, description="ETF holding the equity.")
    weight: float | None = Field(
        default=None, description="Weight of the equity in the ETF (normalized fraction; 0 is kept)."
    )
    market_value: int | float | None = Field(default=None)
    shares: int | float | None = Field(default=None)


def _exposure_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    weight = row.get("weightPercentage")
    # ``float()`` raises on a weight that will not parse: the row is malformed (the shape check
    # catches it), never a silent null or a failure at modelling time.
    out["weight"] = None if weight is None else float(weight) / 100.0
    return out


@command("etf.equity-exposure", "ETF 反向敞口（ConvexValue/FMP etf/asset-exposure：输入股票，输出持有它的 ETF）")
class FinanceEtfExposureFetcher(Fetcher[FinanceEtfExposureQueryParams, list[FinanceEtfExposureData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfExposureQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceEtfExposureQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfExposureQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await paging.read_snapshot(
            # The transform runs inside the shape check, so the row schema judges the normalized record.
            lambda: cv_rows("etf/asset-exposure", kwargs.get("collector"), _exposure_row, symbol=query.symbol),
            coverage=coverage,
            scope="etf/asset-exposure",
        )
        _fail_if_nothing(coverage, rows)
        out = sort_rows_standard(rows, FinanceEtfExposureData, query.sort_by, query.sort_dir)
        return extracted_page(out, query.limit, coverage, collector=kwargs.get("collector"))

    @staticmethod
    def transform_data(
        query: FinanceEtfExposureQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceEtfExposureData]]:
        del kwargs
        records = [FinanceEtfExposureData.model_validate(row) for row in data]
        meta: dict[str, Any] = {
            "returned": len(records),
            "filtered": len(records),
            "sort_by": query.sort_by,
            "sort_dir": query.sort_dir,
        }
        extraction_metadata(data, into=meta)  # the read's named gaps / truncation travel with the records
        return AnnotatedResult(result=records, metadata=meta)


# --------------------------------------------------------------------------- #
# etf.nport-disclosure
# --------------------------------------------------------------------------- #


class FinanceNportQueryParams(QueryParams):
    symbol: str = Field(description="Fund ticker or numeric CIK.")
    year: int | None = Field(
        default=None, description="Reporting year; with quarter given, read directly. Default: latest in the directory."
    )
    quarter: int | None = Field(default=None, ge=1, le=4, description="Reporting quarter 1-4.")
    # A large-holdings snapshot (the plan: 大持仓默认 200、单页最多 1000): the main data is read once
    # (the endpoint answers the whole filing) and paged locally, so any non-negative offset traverses it.
    limit: int = Field(
        default=paging.DEFAULT_CROSS_MARKET_LIMIT,
        ge=1,
        le=paging.MAX_CROSS_MARKET_LIMIT,
        description=(
            f"Max records after sorting (default {paging.DEFAULT_CROSS_MARKET_LIMIT}, "
            f"cap {paging.MAX_CROSS_MARKET_LIMIT})."
        ),
    )
    offset: int = Field(default=0, ge=0, description="Rows to skip after sorting (any non-negative offset).")

    @property
    def is_cik(self) -> bool:
        return self.symbol.strip().isdigit()


class FinanceNportData(NportDisclosureData):
    """One N-PORT holding."""

    __alias_dict__ = {
        "weight": "pctVal",
        "value": "valUsd",
        "asset_category": "assetCat",
        "issuer_category": "issuerCat",
        "country": "invCountry",
        "currency": "cur_cd",
        "as_of": "date",
        "is_restricted": "isRestrictedSec",
        "fair_value_level": "fairValLevel",
    }

    symbol: str | None = Field(
        default=None, description="The holding's ticker as filed (the fund's CIK is kept in ``fund_cik``)."
    )
    name: str | None = Field(default=None)
    title: str | None = Field(default=None)
    cusip: str | None = Field(default=None, coerce_numbers_to_str=True)
    lei: str | None = Field(default=None, coerce_numbers_to_str=True)
    isin: str | None = Field(default=None, coerce_numbers_to_str=True)
    other_id: str | None = Field(default=None)
    is_restricted: str | None = Field(default=None)
    fair_value_level: int | None = Field(default=None)
    is_cash_collateral: str | None = Field(default=None)
    is_non_cash_collateral: str | None = Field(default=None)
    is_loan_by_fund: str | None = Field(default=None)
    loan_value: float | None = Field(default=None)
    issuer_conditional: str | None = Field(default=None)
    asset_conditional: str | None = Field(default=None)
    payoff_profile: str | None = Field(default=None)
    asset_category: str | None = Field(default=None)
    issuer_category: str | None = Field(default=None)
    country: str | None = Field(default=None)
    balance: int | float | None = Field(default=None)
    units: int | float | str | None = Field(default=None)
    currency: str | None = Field(default=None)
    value: int | float | None = Field(default=None)
    weight: float | None = Field(default=None, description="Weight in the fund (normalized fraction).")
    as_of: dateType | None = Field(default=None, description="Report period end (``date``).")
    fund_cik: str | None = Field(default=None, description="The fund's CIK.")
    accepted_date: datetime | None = Field(
        default=None, description="Filing acceptance stamp (offset-free read as UTC)."
    )


def _nport_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["fund_cik"] = row.get("cik")
    out["accepted_date"] = utc_instant(row.get("acceptedDate"))
    weight = row.get("pctVal")
    # ``pctVal`` is a percentage (e.g. 4.25 = 4.25%): the standard weight is the fraction, as the FMP
    # provider's own model divides it.
    out["weight"] = None if weight in (None, "") else float(weight) / 100.0
    return out


@command("etf.nport-disclosure", "基金 N-PORT 持仓（ConvexValue/FMP funds/disclosure；缺年/季时取目录最新匹配）")
class FinanceNportFetcher(Fetcher[FinanceNportQueryParams, list[FinanceNportData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceNportQueryParams:
        params = dict(params)
        params["limit"] = require_bounded_limit(
            params.get("limit"), default=paging.DEFAULT_CROSS_MARKET_LIMIT, maximum=paging.MAX_CROSS_MARKET_LIMIT
        )
        params["offset"] = require_non_negative_int(params.get("offset", 0), name="offset")
        require_period_params(params)  # strict year / quarter before pydantic coerces them
        return FinanceNportQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceNportQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        collector = kwargs.get("collector")
        coverage = SourceCoverage("convexvalue")
        fixed = {"cik": query.symbol} if query.is_cik else {"symbol": query.symbol}
        year, quarter = query.year, query.quarter
        if year is None or quarter is None:
            # The directory is auxiliary and judged by the shared reader (valid / malformed / empty told
            # apart, dropped entries named on coverage); nothing valid is a reported failure, no match
            # an empty success that keeps the directory's gaps.
            directory = await read_period_directory(
                lambda: cv_rows("funds/disclosure-dates", collector, **fixed),
                coverage=coverage,
                scope="funds/disclosure-dates",
            )
            directory.require_usable()
            latest = directory.latest(year=year, quarter=quarter)
            if latest is None:
                record_coverage(collector, coverage, directory.valid_rows)  # the directory's gaps, once
                meta: dict[str, Any] = {"returned": 0, "filtered": 0, "truncated": coverage.truncated}
                meta["page"] = {
                    "offset": query.offset,
                    "limit": query.limit,
                    "returned": 0,
                    "total": 0 if not coverage.gaps else None,
                    "has_more": False,
                }
                meta.update(paging.coverage_metadata(coverage))
                return ExtractedRows([], meta)
            year, quarter = latest
        # The row transform runs *inside* the shape check, so the schema judges each holding under the
        # standard field names and a conversion that overflows (a date before the UTC range) is a
        # named bad row instead of a page failure at modelling time.
        rows = await paging.read_snapshot(
            lambda: cv_rows("funds/disclosure", collector, _nport_row, **fixed, year=year, quarter=quarter),
            coverage=coverage,
            scope="funds/disclosure",
        )
        _fail_if_nothing(coverage, rows)
        rows = sort_rows_standard(rows, FinanceNportData, "weight", "desc")
        # The whole filing was read once; the caller's offset walks the sorted set and the limit cuts
        # it. The page contract is computed from the *full* sorted set (``total`` = the filing's rows,
        # ``filtered`` = the same), then the slice is taken; a mixed snapshot's total is unknown.
        total = len(rows) if not coverage.gaps else None
        page = rows[query.offset :][: query.limit]
        has_more = query.offset + len(page) < len(rows)
        meta: dict[str, Any] = {
            "returned": len(page),
            "filtered": total,
            "truncated": coverage.truncated or has_more,
        }
        meta.update(paging.coverage_metadata(coverage))
        meta["page"] = {
            "offset": query.offset,
            "limit": query.limit,
            "returned": len(page),
            "total": total,
            "has_more": has_more,
        }
        record_coverage(collector, coverage, page)
        return ExtractedRows(page, meta)

    @staticmethod
    def transform_data(
        query: FinanceNportQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceNportData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        records = [FinanceNportData.model_validate(row) for row in data]
        meta = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(
            data, into=meta
        )  # merges; a local truncation is kept  # the extraction's named gaps travel with the records
        return AnnotatedResult(result=records, metadata=meta)


__all__ = [
    "FinanceEtfCountriesData",
    "FinanceEtfCountriesFetcher",
    "FinanceEtfCountriesQueryParams",
    "FinanceEtfExposureData",
    "FinanceEtfExposureFetcher",
    "FinanceEtfExposureQueryParams",
    "FinanceEtfInfoData",
    "FinanceEtfInfoFetcher",
    "FinanceEtfInfoQueryParams",
    "FinanceNportData",
    "FinanceNportFetcher",
    "FinanceNportQueryParams",
]
