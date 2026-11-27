"""Available economic indicators catalogue (EconDB provider Fetcher).

China's AKShare indicator set (GDP/GDP_YOY/CPI/CPI_YOY/PPI/PMI) is listed
first; the EconDB catalogue (hundreds of series with country/units/scale)
follows. A failed EconDB request is a fallback route: the static China
catalogue is returned and the failure lands in ``metadata.source_errors``.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.executor import run_provider_fetcher
from openbb_finance.sources.base import SourceError
from openbb_finance.transport import HttpExchange, TransportEvidence, observe_aiohttp

_CHINA_MACRO_INDICATORS: tuple[dict[str, Any], ...] = (
    {
        "symbol_root": "GDP",
        "symbol": "GDP",
        "country": "china",
        "iso": "CHN",
        "description": "China nominal gross domestic product, quarterly absolute value.",
        "frequency": "quarter",
        "source": "akshare",
    },
    {
        "symbol_root": "GDP",
        "symbol": "GDP_YOY",
        "country": "china",
        "iso": "CHN",
        "description": "China GDP year-over-year growth rate release.",
        "frequency": "quarter",
        "source": "akshare",
    },
    {
        "symbol_root": "CPI",
        "symbol": "CPI",
        "country": "china",
        "iso": "CHN",
        "description": "China consumer price index.",
        "frequency": "month",
        "source": "akshare",
    },
    {
        "symbol_root": "CPI",
        "symbol": "CPI_YOY",
        "country": "china",
        "iso": "CHN",
        "description": "China CPI year-over-year growth rate release.",
        "frequency": "month",
        "source": "akshare",
    },
    {
        "symbol_root": "PPI",
        "symbol": "PPI",
        "country": "china",
        "iso": "CHN",
        "description": "China producer price index.",
        "frequency": "month",
        "source": "akshare",
    },
    {
        "symbol_root": "PMI",
        "symbol": "PMI",
        "country": "china",
        "iso": "CHN",
        "description": "China manufacturing purchasing managers index.",
        "frequency": "month",
        "source": "akshare",
    },
)


#: Columns of the main-tickers catalogue the EconDB provider reads (``download_indicators``): it
#: filters on ``iso``/``short_ticker``, derives ``symbol_root`` from both, reads ``scale``/``entity``
#: for ``multiplier``/``entity`` and sorts by ``last_date``. ``multiplier`` is *computed* by the
#: provider; ``frequency``/``first_date``/``last_insert_timestamp`` are upstream columns it ignores —
#: so the catalogue is recognized by the columns the provider needs, extra columns are allowed.
_CATALOGUE_REQUIRED_COLUMNS = frozenset({"short_ticker", "iso", "entity", "scale", "last_date"})


def _catalogue_rows(body: str) -> list[list[str]] | None:
    """The parsed records of a CSV document carrying the indicator catalogue header, else ``None``.

    Read exactly like the provider's pandas reader: record boundaries come from the csv module itself
    (``line_num`` is the source line each record ended on, so a quoted field spanning several lines,
    a quote inside an unquoted field and the three terminators are all handled as pandas handles them),
    and blankness is judged on the *raw* text of each record because pandas' ``skip_blank_lines`` is
    a property of the source record: an unquoted record of spaces/tabs is skipped, while the quoted
    record ``" "`` is a data row — although the csv module decodes both to a single space cell. A
    wrong header (column names must match verbatim — pandas keeps surrounding whitespace), an HTML
    page with a comma, or ragged rows are not the catalogue document."""
    if body.startswith("\ufeff"):
        body = body[1:]  # a leading UTF-8 BOM is part of the transport encoding, not of a column name
    # Only the CSV terminators split source lines here: ``str.splitlines`` would also split on U+2028,
    # U+2029, vertical tab, form feed and NEL, none of which ends a record for the csv module.
    source_lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", body)
    source_lines = [line for line in source_lines if line]
    try:
        # ``newline=""`` hands every terminator to the csv module (CR-separated documents are read by
        # pandas too); ``strict=True``: an unterminated quote or a malformed row is an error, never a
        # silently shortened field.
        reader = csv.reader(io.StringIO(body, newline=""), strict=True)
        rows: list[list[str]] = []
        blank_record = re.compile(r"[ \t]*")
        previous_line = 0
        for row in reader:
            raw = "".join(source_lines[previous_line : reader.line_num])
            previous_line = reader.line_num
            if blank_record.fullmatch(raw.rstrip("\r\n")):
                continue  # pandas skips this line before picking the header
            rows.append(row)
    except Exception:  # noqa: BLE001 — undecodable as CSV
        return None
    if not rows or not _CATALOGUE_REQUIRED_COLUMNS <= set(rows[0]):
        return None
    width = len(rows[0])
    if any(len(row) != width for row in rows[1:]):
        return None  # ragged rows: pandas would fail or shift columns
    return rows


def _is_catalogue_csv(body: str) -> bool:
    """True for a catalogue CSV document, with or without data rows."""
    return _catalogue_rows(body) is not None


def _is_header_only_catalogue_csv(body: str) -> bool:
    """True for the catalogue CSV with a header and no data record at all: the endpoint's valid empty
    response. A record of empty fields (`,,,`) is a data record pandas reads as a NaN row — the
    provider then fails on it — and is therefore *not* the valid empty response."""
    rows = _catalogue_rows(body)
    return rows is not None and len(rows) == 1


def _is_empty_catalogue_response(exc: QueryError, evidence: TransportEvidence) -> bool:
    """The catalogue endpoint answered HTTP 200 with a header-only CSV (valid empty), which the
    provider rejects with a pandas ``ValueError`` before its own empty check.

    Works for the network path and for the provider's ``CachedSession`` hits alike: the observer
    records the body the provider reads on both (``ClientResponse._body`` / ``CachedResponse`` read
    methods). An HTML page, a wrong header, or a document with data rows is not the valid empty.
    """
    del exc
    exchanges = [exchange for exchange in evidence.aiohttp if not 300 <= exchange.status < 400]  # not redirects
    if not exchanges:
        return False  # no transport evidence: cannot prove it was empty -> keep it a failure
    return all(exchange.status < 400 and _is_header_only_catalogue_csv(exchange.text) for exchange in exchanges)


#: The catalogue URL the EconDB provider requests (its own configuration) — the cache key origin.
_CATALOGUE_URLS = ("http://econdb.com/static/help/main_tickers.csv",)


async def _evict_cached_catalogue(evidence: TransportEvidence, *, use_cache: bool) -> None:
    """Best-effort removal of the catalogue response the EconDB provider may just have stored.

    Only acts when a final (non-redirect) response was actually observed — nothing to evict otherwise
    (e.g. the provider failed before any exchange, such as an unusable cache directory). Every step
    is best effort: a cache that cannot be opened, written or closed is reported nowhere, because the
    failure that brought us here is already reported and the static catalogue must still be returned.
    """
    if not use_cache:
        return
    final = [exchange for exchange in evidence.aiohttp if not 300 <= exchange.status < 400]
    if not final:
        return
    # The cache key is built from the URL the provider *requested*; the evidence records the final
    # (post-redirect) URL. Evict both, so a 301 (http -> https) cannot keep the entry alive.
    urls = [*_CATALOGUE_URLS, *(exchange.url for exchange in final)]
    backend = None
    try:
        import openbb_econdb.utils.helpers as econdb_helpers
        from aiohttp_client_cache import SQLiteBackend

        # The same directory (and the same directory lookup) the provider's ``download_indicators`` uses.
        backend = SQLiteBackend(f"{econdb_helpers.get_user_cache_directory()}/http/econdb_indicators", expire_after=0)
        for url in urls:
            await backend.delete_url(url)
    except Exception:  # noqa: BLE001 — best effort (see above)
        pass
    finally:
        if backend is not None:
            try:
                await backend.close()
            except Exception:  # noqa: BLE001 — best effort (see above)
                pass


class FinanceAvailableIndicatorsQueryParams(QueryParams):
    """Indicator catalogue query."""

    use_cache: bool = Field(default=True, description="EconDB: cache the catalogue for one week.")


class FinanceAvailableIndicatorsData(Data):
    """One catalogue entry."""

    symbol_root: str | None = Field(default=None, description="Indicator root symbol.")
    symbol: str | None = Field(default=None, description="Indicator symbol usable in economy.indicators.")
    country: str | None = Field(default=None, description="Country / entity of the series.")
    iso: str | None = Field(default=None, description="ISO code of the country.")
    description: str | None = Field(default=None)
    frequency: str | None = Field(default=None)
    currency: str | None = Field(default=None, description="The currency, or unit, the data is based in.")
    scale: str | None = Field(default=None, description="The scale of the data.")
    multiplier: int | None = Field(default=None, description="Multiplier to arrive at whole units.")
    transformation: str | None = Field(default=None, description="Transformation type.")
    source: str | None = Field(default=None, description="Data source: akshare (static) or econdb.")


@command("economy.available_indicators", "可用宏观指标目录：中国 AKShare 静态目录 + EconDB 目录")
class FinanceAvailableIndicatorsFetcher(
    Fetcher[FinanceAvailableIndicatorsQueryParams, list[FinanceAvailableIndicatorsData]]
):
    """Fetcher for the economic indicator catalogue."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceAvailableIndicatorsQueryParams:
        return FinanceAvailableIndicatorsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceAvailableIndicatorsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        collector: SourceCollector | None = kwargs.get("collector")
        rows: list[dict[str, Any]] = [dict(row) for row in _CHINA_MACRO_INDICATORS]
        from openbb_econdb.models.available_indicators import EconDbAvailableIndicatorsFetcher

        def _reject_non_catalogue_csv(exchange: HttpExchange) -> None:
            # Runs inside the HTTP layer, before ``CachedSession`` stores the body and before the
            # provider parses it: only a CSV carrying the catalogue header may pass. Redirect answers
            # (3xx) carry no body and are never the document — only the final response is validated.
            if exchange.status < 300 and not _is_catalogue_csv(exchange.text):
                raise SourceError("EconDB catalogue response is not the indicator CSV")

        try:
            with observe_aiohttp(validate=_reject_non_catalogue_csv) as evidence:
                result = await run_provider_fetcher(
                    EconDbAvailableIndicatorsFetcher,
                    {"use_cache": query.use_cache},
                    credentials=dict(credentials) if credentials else {},
                    source="econdb",
                    collector=collector,
                    is_valid_empty=lambda exc: _is_empty_catalogue_response(exc, evidence),
                )
            # The provider does not check ``response.status``: a 5xx whose body still parses as a CSV
            # would be adopted as catalogue data. When the provider *returned records*, the HTTP status
            # is authoritative (a failed request is never adopted as data). When it raised EmptyDataError
            # (e.g. a 503 without a body) the documented boundary applies: that is an empty success.
            failed = evidence.any_http_error() if result.records else None
            if failed is not None:
                exc = SourceError(f"EconDB catalogue request failed: HTTP {failed}")
                if collector is not None:
                    collector.record_error("econdb", exc)
                raise exc
        except Exception as exc:  # noqa: BLE001 — fallback route: static catalogue (outcome already recorded by run_provider_fetcher)
            # A body that passed the HTTP-layer validator can still fail inside the provider's own
            # parsing (e.g. pandas rejecting a construct the csv module accepts). The provider's
            # CachedSession has already stored that body for a week: evict it so the next call
            # requests again instead of replaying the failure from the cache.
            if not (isinstance(exc, QueryError) and _is_empty_catalogue_response(exc, evidence)):
                await _evict_cached_catalogue(evidence, use_cache=query.use_cache)
            return {"rows": _dedupe(rows), "source": "akshare+econdb", "econdb_ok": False}
        econdb_rows = [{**row, "source": "econdb"} for row in result.to_dicts()]
        if collector is not None:
            (collector.record_empty if not econdb_rows else collector.record_success)("econdb")
        return {"rows": _dedupe([*rows, *econdb_rows]), "source": "akshare+econdb", "econdb_ok": True}

    @staticmethod
    def transform_data(
        query: FinanceAvailableIndicatorsQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceAvailableIndicatorsData]]:
        del kwargs
        rows = data.get("rows", []) if isinstance(data, dict) else []
        records = [FinanceAvailableIndicatorsData.model_validate(row) for row in rows]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        if not data.get("econdb_ok", True):
            meta["catalogue"] = "static china indicators only (econdb unavailable)"
        return AnnotatedResult(result=records, metadata=meta)


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        key = (row.get("symbol_root"), row.get("symbol"), row.get("country"), row.get("iso"), row.get("frequency"))
        if key in seen:
            continue
        seen.add(key)
        result.append(row)
    return result
