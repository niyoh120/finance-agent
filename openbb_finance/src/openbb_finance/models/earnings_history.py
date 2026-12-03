"""Historical EPS and earnings-call transcripts.

Commands: ``equity.fundamental.historical-eps`` and ``equity.fundamental.transcript``.

``historical-eps`` reads ``earnings`` and keeps the **disclosed** records as of UTC today: the report date is
today or earlier **and** ``epsActual`` or ``revenueActual`` is a valid number (an actual EPS of ``0`` counts as
disclosed). Rows with estimates only, or with a future report date, belong to the earnings calendar and are
filtered out here — the filter runs before the sort/truncate so the list is the complete history.
``limit`` is applied upstream too (the endpoint pages by limit), so the local truncation never hides a row.

``transcript`` reads ``earning-call-transcript``; when ``year`` and ``quarter`` are both given the transcript
is read directly, otherwise the ``earning-call-transcript-dates`` directory is read **once** and the latest
matching period along the given dimension is used (``fiscalYear`` for the directory, ``quarter`` 1-4). An
empty directory or no match is an empty success; a fully specified period is never silently replaced.
"""

from __future__ import annotations

import math
from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.earnings_call_transcript import EarningsCallTranscriptData
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from openbb_fmp.models.historical_eps import FMPHistoricalEpsData
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.models._coverage import ExtractedRows, SourceCoverage, record_coverage
from openbb_finance.models._fmp import (
    LIMIT_DESCRIPTION,
    SORT_BY_DESCRIPTION,
    SORT_DIR_DESCRIPTION,
    PeriodDirectory,
    cv_rows,
    read_period_directory,
    require_period_params,
)
from openbb_finance.models._list_query import SINGLE_ENTITY_OFFSET_FIELD
from openbb_finance.models._transforms import SortDir, require_positive_int_or_none
from openbb_finance.models._windows import utc_today
from openbb_finance.sources import convexvalue as cv


def _number(value: Any) -> float | int | None:
    """A finite number, or ``None``. ``"NaN"`` / ``"inf"`` / ``nan`` parse as floats but name no
    actual value: the upstream prints them for a missing figure and they are never a disclosure."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


#: The numeric fields of an ``earnings`` row: a non-finite figure in any of them is normalized to
#: ``None`` before the model sees it (``NaN`` / ``inf`` parse as floats but are not JSON, and the
#: CLI / batch emit strict JSON).
_EPS_NUMERIC_FIELDS = (
    "epsActual",
    "epsEstimated",
    "revenueActual",
    "revenueEstimated",
    "epsPrior",
    "revenuePrior",
    "epsSurprise",
    "revenueSurprise",
)


def _finite_or_none_fields(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for name in _EPS_NUMERIC_FIELDS:
        value = out[name] if name in out else None
        if value is None:
            continue
        if isinstance(value, bool):
            out[name] = None  # True/False is not a figure (float(True) would make it 1.0)
            continue
        # Parse like the model will (``"1e309"`` -> inf, ``"+Infinity"`` -> inf, ``"NaN"`` -> nan), then
        # keep only finite numbers: a non-finite figure is a missing one, never a JSON ``NaN``/``Infinity``.
        try:
            number = float(value)
        except (TypeError, ValueError):
            out[name] = None  # an unparseable figure is a missing one; the row's other actuals stand
            continue
        if not math.isfinite(number):
            out[name] = None
    return out


def _fail_if_nothing(coverage: SourceCoverage, rows: list[dict[str, Any]]) -> None:
    if coverage.answered == 0 and coverage.gaps:
        raise QueryError.from_exception(RuntimeError(coverage.gaps[0].message), source="convexvalue")
    del rows


#: Request size of ``earnings`` pages (the endpoint's hard cap is 1000; 100 keeps each answer small).
EARNINGS_PAGE_SIZE = 100


def is_disclosed(row: dict[str, Any], today: dateType) -> bool:
    """Report date on/before *today* and at least one valid actual (EPS ``0`` is a disclosed value)."""
    try:
        report_day = dateType.fromisoformat(str(row.get("date") or "")[:10])
    except ValueError:
        return False
    if report_day > today:
        return False
    return _number(row.get("epsActual")) is not None or _number(row.get("revenueActual")) is not None


# --------------------------------------------------------------------------- #
# historical EPS
# --------------------------------------------------------------------------- #


class FinanceHistoricalEpsQueryParams(QueryParams):
    """Historical EPS query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    limit: int | None = Field(default=None, ge=1, description=LIMIT_DESCRIPTION)
    offset: int = Field(**SINGLE_ENTITY_OFFSET_FIELD)
    sort_by: Literal["date", "symbol"] = Field(default="date", description=SORT_BY_DESCRIPTION)
    sort_dir: SortDir = Field(default="desc", description=SORT_DIR_DESCRIPTION)


class FinanceHistoricalEpsData(FMPHistoricalEpsData):
    """A disclosed earnings record: actuals as reported, estimates as the consensus.

    Inherits ``openbb_fmp``'s pure ``HistoricalEpsData`` model (the CV/FMP field aliases), so the two
    providers map the same payload the same way; the data still travels through ``cv.fetch_fmp``.
    """

    symbol: str | None = Field(default=None)
    date: dateType | None = Field(default=None, description="Report date.")
    eps_actual: float | None = Field(default=None, description="Actual EPS as reported (0 is a value).")
    eps_estimated: float | None = Field(default=None, description="Consensus EPS estimate before the report.")
    revenue_actual: int | float | None = Field(default=None, description="Reported revenue.")
    revenue_estimated: int | float | None = Field(default=None, description="Consensus revenue estimate.")
    updated: dateType | None = Field(default=None, description="Date the provider last refreshed the row.")


@command("equity.fundamental.historical-eps", "历史 EPS（ConvexValue/FMP earnings，截至 UTC 今天已披露记录）")
class FinanceHistoricalEpsFetcher(Fetcher[FinanceHistoricalEpsQueryParams, list[FinanceHistoricalEpsData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceHistoricalEpsQueryParams:
        params = dict(params)
        params["limit"] = require_positive_int_or_none(params.get("limit"), name="limit")
        return FinanceHistoricalEpsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceHistoricalEpsQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del credentials
        from openbb_finance.models import _fmp_paging as paging

        # The endpoint pages (``page`` + ``limit``, newest first). Nothing is truncated upstream before the
        # filter and the final sort: pages are read to the empty page (within the budget). Only a date-desc
        # result — the endpoint's own order, the disclosure filter keeping a prefix — may stop once the
        # caller's page holds enough disclosed rows; every other sort needs the whole history.
        today = utc_today()
        coverage = SourceCoverage("convexvalue")
        need = query.limit  # a single-entity list: no offset
        early = query.sort_by == "date" and query.sort_dir == "desc" and need is not None

        async def fetch_page(page: int) -> list[dict[str, Any]]:
            # The numeric fields are normalized inside the shape check: a non-finite or unparseable
            # actual / estimate becomes ``None`` *before* the row schema judges the row and before
            # the disclosure filter, so a valid revenue keeps its row when the EPS text is garbage.
            return await cv_rows(
                "earnings",
                kwargs.get("collector"),
                _finite_or_none_fields,
                symbol=query.symbol,
                page=page,
                limit=EARNINGS_PAGE_SIZE,
            )

        rows = await paging.read_offset_window(
            fetch_page,
            coverage=coverage,
            scope="earnings",
            keep=lambda r: is_disclosed(r, today),
            enough=(lambda kept: kept >= need) if early else None,
            key=lambda r: (
                r.get("symbol"),
                r.get("date"),
                r.get("fiscalPeriod") or r.get("period"),
                r.get("fiscalYear") or r.get("year"),
                # One disclosure = symbol x report period x actuals; pages may overlap on the boundary.
            ),
        )
        _fail_if_nothing(coverage, rows)
        rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
        from openbb_finance.models._coverage import ExtractedRows

        record_coverage(kwargs.get("collector"), coverage, rows)
        return ExtractedRows(rows, paging.coverage_metadata(coverage))

    @staticmethod
    def transform_data(
        query: FinanceHistoricalEpsQueryParams, data: Any, **kwargs: Any
    ) -> AnnotatedResult[list[FinanceHistoricalEpsData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata
        from openbb_finance.models._cv_list import finalize_list

        result = finalize_list(
            list(data), FinanceHistoricalEpsData, sort_by=query.sort_by, sort_dir=query.sort_dir, limit=query.limit
        )
        extraction_metadata(data, into=result.metadata)
        return result


# --------------------------------------------------------------------------- #
# earnings call transcript
# --------------------------------------------------------------------------- #


class FinanceTranscriptQueryParams(QueryParams):
    """Earnings call transcript query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))
    year: int | None = Field(
        default=None, description="Fiscal year; with quarter given, the transcript is read directly."
    )
    quarter: Literal[1, 2, 3, 4] | None = Field(default=None, description="Fiscal quarter 1-4.")


class FinanceTranscriptData(EarningsCallTranscriptData):
    """One earnings call transcript."""

    __alias_dict__ = {"quarter": "period"}

    symbol: str | None = Field(default=None)
    year: int | None = Field(default=None)
    quarter: str | None = Field(default=None, description="Fiscal period as filed (Q1..Q4).")
    date: dateType | None = Field(default=None, description="Call date.")
    content: str = Field(description="Transcript text as published.")


def _transcript_rows(payload: Any, coverage: SourceCoverage, collector: Any = None) -> list[dict[str, Any]]:
    """The endpoint answers a list with one object (or an object): normalize to a 0..1 row list.

    A single object is a one-row page and goes through the same checks (an object carrying an error
    key is an upstream error, a body that is not text is a malformed row). A mixed page keeps its
    valid row(s) and the malformed ones are a named gap on *coverage*, recorded once by the shared
    recorder.
    """
    from openbb_finance.models._fmp import payload_rows
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    if isinstance(payload, dict):
        payload = [payload]
    try:
        rows = payload_rows(payload, "earning-call-transcript", strict=True)
        coverage.ok(len(rows))
    except ConvexValueMixedRows as exc:
        coverage.ok(len(exc.rows))
        coverage.gap("earning-call-transcript", exc)
        coverage.truncated = True
        rows = exc.rows
    record_coverage(collector, coverage, rows)
    return rows


@command(
    "equity.fundamental.transcript", "电话会议纪要（ConvexValue/FMP earning-call-transcript；缺年/季时取目录最新匹配）"
)
class FinanceTranscriptFetcher(Fetcher[FinanceTranscriptQueryParams, list[FinanceTranscriptData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceTranscriptQueryParams:
        params = dict(params)
        require_period_params(params)  # strict year / quarter before pydantic coerces them
        return FinanceTranscriptQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceTranscriptQueryParams, credentials: dict[str, str] | None, **kwargs: Any
    ) -> ExtractedRows:
        del credentials
        from openbb_finance.models._fmp_paging import coverage_metadata

        collector = kwargs.get("collector")
        coverage = SourceCoverage("convexvalue")
        directory: PeriodDirectory | None = None
        year, quarter = query.year, query.quarter
        if year is None or quarter is None:
            # The directory is auxiliary: read whole and judged by the shared reader (valid / malformed /
            # empty told apart; dropped entries named on coverage). A directory with nothing valid is a
            # reported failure; no match for the dimension is an empty success.
            directory = await read_period_directory(
                lambda: cv_rows("earning-call-transcript-dates", collector, symbol=query.symbol),
                coverage=coverage,
                scope="earning-call-transcript-dates",
                year_key="fiscalYear",
            )
            directory.require_usable()
            latest = directory.latest(year=year, quarter=quarter)
            record_coverage(collector, coverage, directory.valid_rows)  # the directory's gaps, once
            if latest is None:
                meta: dict[str, Any] = {"filtered": 0, "truncated": coverage.truncated}
                meta.update(coverage_metadata(coverage))
                return ExtractedRows([], meta)
            year, quarter = latest
        payload = await cv.fetch_fmp("earning-call-transcript", symbol=query.symbol, year=year, quarter=quarter)
        body_coverage = SourceCoverage("convexvalue")
        rows = _transcript_rows(payload, body_coverage, collector)
        # The body is the main answer: its count leads, the directory's (auxiliary) count follows.
        coverage.answered += body_coverage.answered
        coverage.rows = body_coverage.rows + len(directory.valid_rows) if directory is not None else body_coverage.rows
        coverage.gaps.extend(body_coverage.gaps)
        coverage.truncated = coverage.truncated or body_coverage.truncated
        meta = {"filtered": len(rows), "truncated": coverage.truncated}
        meta.update(coverage_metadata(coverage))
        return ExtractedRows(rows, meta)

    @staticmethod
    def transform_data(
        query: FinanceTranscriptQueryParams, data: list[dict[str, Any]], **kwargs: Any
    ) -> AnnotatedResult[list[FinanceTranscriptData]]:
        del kwargs
        from openbb_finance.models._coverage import extraction_metadata

        records = [FinanceTranscriptData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(
            data, into=meta
        )  # merges; a local truncation is kept  # the directory's / body's named gaps travel with the records
        return AnnotatedResult(result=records, metadata=meta)


__all__ = [
    "FinanceHistoricalEpsData",
    "FinanceHistoricalEpsFetcher",
    "FinanceHistoricalEpsQueryParams",
    "FinanceTranscriptData",
    "FinanceTranscriptFetcher",
    "FinanceTranscriptQueryParams",
]
