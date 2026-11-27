"""Consumer Price Index (CPI): China via AKShare, international via the OECD provider Fetcher.

Both branches run through the unified executor. The OECD Fetcher
(``openbb-oecd``) is called with no extra kwargs; its ``extract_data`` is
synchronous and therefore runs in a worker thread. Country variants for
China (``china``/``cn``/``中国``/``chinese``) select AKShare, everything else
goes to OECD.
"""

from __future__ import annotations

import pathlib
from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.consumer_price_index import (
    ConsumerPriceIndexData,
)
from pydantic import Field

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import ParameterValidationError, QueryError
from openbb_finance.executor import run_provider_fetcher
from openbb_finance.models._routed import resolve_registry
from openbb_finance.sources.base import SourceError
from openbb_finance.transport import HttpExchange, TransportEvidence, observe_requests

CHINA_ALIASES: frozenset[str] = frozenset({"china", "cn", "中国", "chinese"})


def is_china(country: str | None) -> bool:
    return (country or "").lower() in CHINA_ALIASES


# The SDMX 2.1 namespace URIs the OECD endpoint declares (and the OECD parser resolves nodes by).
_SDMX_MESSAGE_NS = "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
_SDMX_GENERIC_NS = "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/generic"


def _sdmx_verdict(body: str) -> str:
    """ "observations" | "empty" | "malformed" for one SDMX-ML response body.

    Valid means a well-formed SDMX 2.1 ``GenericData`` document (the OECD parser resolves nodes by
    namespace URI, so both the message and the generic-data namespaces must be the SDMX 2.1 ones — a
    document with an arbitrary namespace of the same local names is not something the parser reads
    correctly). "empty" is a valid document without a single ``Obs``; anything else — non-XML such as an
    HTML error page served with HTTP 200, a wrong root element, a foreign namespace — is malformed.
    """
    from defusedxml.ElementTree import fromstring

    try:
        root = fromstring(body)
    except Exception:  # noqa: BLE001 — not XML: malformed, never "empty"
        return "malformed"
    local = lambda tag: tag.rsplit("}", 1)[-1]  # noqa: E731
    namespace = lambda tag: tag[1:].rsplit("}", 1)[0] if tag.startswith("{") else ""  # noqa: E731
    if local(root.tag) != "GenericData" or namespace(root.tag) != _SDMX_MESSAGE_NS:
        return "malformed"
    # Structure: message:DataSet → generic:Series → generic:Obs. A DataSet outside the message
    # namespace or an Obs/Series outside the generic one is not a document the OECD parser reads.
    data_sets = [element for element in root.iter() if local(element.tag) == "DataSet"]
    if not data_sets or any(namespace(element.tag) != _SDMX_MESSAGE_NS for element in data_sets):
        return "malformed"
    series_or_obs = [element for element in root.iter() if local(element.tag) in ("Series", "Obs")]
    if any(namespace(element.tag) != _SDMX_GENERIC_NS for element in series_or_obs):
        return "malformed"
    return "observations" if any(local(element.tag) == "Obs" for element in series_or_obs) else "empty"


def _empty_sdmx_verdict(evidence: TransportEvidence, cache_file_for_chunk) -> bool:
    """Whether the current chunk's provider failure means "no observations" (valid empty).

    Same decision for the network and the cache path: on the network the SDMX body is inspected; on a
    cache hit (no HTTP exchange) the provider re-reads the DataFrame it cached, so the cached CSV is
    inspected instead — zero columns means the empty data set it persisted earlier.
    """
    bodies = [exchange.text for exchange in evidence.requests]
    if bodies:
        return all(_sdmx_verdict(body) == "empty" for body in bodies)
    cached = cache_file_for_chunk()
    if cached is None:
        return False  # neither network nor cache evidence: keep it a failure
    try:
        import pandas as pd

        frame = pd.read_csv(cached)
    except Exception:  # noqa: BLE001 — unreadable cache: failure
        return False
    # The provider serializes an empty data set as an empty frame (0 rows; pandas re-reads it with at
    # most its placeholder ``Unnamed: 0`` column). Any real column or row means observations existed.
    placeholder_only = all(str(col).startswith("Unnamed:") for col in frame.columns)
    return placeholder_only and len(frame) == 0


class FinanceConsumerPriceIndexQueryParams(QueryParams):
    """CPI query: country (OECD country name or China), transform, frequency, window."""

    country: str = Field(
        default="united_states",
        description="Country name. China (china/cn/中国) uses AKShare; other countries use OECD. "
        "OECD accepts comma-separated countries and 'all'.",
    )
    transform: Literal["index", "yoy", "period"] = Field(
        default="yoy", description="Transformation of the CPI data (period = month-over-month)."
    )
    frequency: Literal["annual", "quarter", "monthly"] = Field(default="monthly", description="Frequency of the data.")
    harmonized: bool = Field(default=False, description="If true, returns harmonized data (OECD HICP).")
    start_date: dateType | None = Field(default=None, description="Start date (YYYY-MM-DD).")
    end_date: dateType | None = Field(default=None, description="End date (YYYY-MM-DD).")


class FinanceConsumerPriceIndexData(ConsumerPriceIndexData):
    """CPI record."""

    source: str | None = Field(default=None, description="Data source: akshare or oecd.")


@command("economy.cpi", "CPI：中国走 AKShare，其他国家走 OECD provider；默认 united_states / yoy")
class FinanceConsumerPriceIndexFetcher(
    Fetcher[FinanceConsumerPriceIndexQueryParams, list[FinanceConsumerPriceIndexData]]
):
    """Fetcher for CPI data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceConsumerPriceIndexQueryParams:
        query = FinanceConsumerPriceIndexQueryParams(**params)
        # Stage 1: validate the *whole* country list before any request. The provider validates one
        # chunk at a time, so an invalid name in a later chunk would otherwise surface only after the
        # earlier chunks had been fetched (and cached).
        if not is_china(query.country) and query.country.strip().lower() != "all":
            from openbb_oecd.models.consumer_price_index import COUNTRY_TO_CODE_CPI

            unknown = [
                name for name in query.country.split(",") if name.strip() and name.strip() not in COUNTRY_TO_CODE_CPI
            ]
            if unknown:
                raise ValueError(
                    "country must be 'all', 'china' or comma-separated OECD CPI country names; "
                    f"unknown: {', '.join(unknown)}"
                )
        return query

    #: OECD CPI area codes that are aggregates, not countries (excluded from ``all``).
    _OECD_AGGREGATE_CODES = frozenset({"G7", "G20", "OECD", "OECDE", "EA20", "EU27_2020", "EUR"})
    #: Countries per provider call for ``all``. The provider folds the country list into its
    #: on-disk cache file name (255-byte file-system limit); 8 keeps every name well under it.
    _OECD_ALL_CHUNK_SIZE = 8

    #: pandas errors the OECD provider raises when its frame lacks a queried column.
    _SDMX_FRAME_ERRORS = ("UndefinedVariableError", "KeyError", "NameError")

    @staticmethod
    def _is_frame_error(exc: QueryError) -> bool:
        cause = exc.__cause__
        return cause is not None and type(cause).__name__ in FinanceConsumerPriceIndexFetcher._SDMX_FRAME_ERRORS

    @staticmethod
    def _cached_frame_path(country: str, query: FinanceConsumerPriceIndexQueryParams) -> "pathlib.Path | None":
        """The CSV the OECD provider persists for one chunk, built exactly like the provider's cache key.

        The provider keys its cache on its own query object (``query.__dict__`` minus dates, with
        ``expenditure`` resolved to its label) and the ``economy_cpi`` function name.
        """
        try:
            import openbb_oecd.utils.helpers as oecd_helpers
            from openbb_oecd.models.consumer_price_index import OECDCPIQueryParams
            from openbb_oecd.utils.helpers import query_dict_to_path
        except Exception:  # noqa: BLE001 — provider layout changed: no cache evidence
            return None
        try:
            provider_query = OECDCPIQueryParams(
                country=country,
                transform=query.transform,
                frequency=query.frequency,
                harmonized=query.harmonized,
            )
        except Exception:  # noqa: BLE001 — invalid combination: no cache evidence
            return None
        # Same normalization the provider applies to its own query before building the cache key.
        if provider_query.harmonized is True and provider_query.frequency == "quarter":
            provider_query.frequency = "monthly"
        query_dict = {k: v for k, v in provider_query.__dict__.items() if k not in ("start_date", "end_date")}
        return pathlib.Path(f"{oecd_helpers.cache}/economy_cpi_{query_dict_to_path(query_dict)}.csv")

    @classmethod
    def _oecd_country_groups(cls, country: str) -> list[str]:
        """Provider ``country`` arguments to request: ``[country]`` normally; ``all`` -> bounded chunks.

        The installed OECD provider maps ``all`` to an empty area code in the
        SDMX URL but then still adds ``REF_AREA==''`` to the local filter,
        yielding zero rows. Expanding to the explicit country list takes the
        provider's own multi-country branch; the list is chunked because the
        provider embeds it in the cache file name. Aggregate codes are excluded.
        """
        if country.strip().lower() != "all":
            # An explicit comma-separated list is chunked by the same bound (the provider embeds it in
            # the cache file name); a single country is untouched.
            names = [part.strip() for part in country.split(",") if part.strip()]
            if len(names) <= cls._OECD_ALL_CHUNK_SIZE:
                return [",".join(names)]
            size = cls._OECD_ALL_CHUNK_SIZE
            return [",".join(names[i : i + size]) for i in range(0, len(names), size)]
        from openbb_oecd.models.consumer_price_index import COUNTRY_TO_CODE_CPI

        countries = sorted(name for name, code in COUNTRY_TO_CODE_CPI.items() if code not in cls._OECD_AGGREGATE_CODES)
        size = cls._OECD_ALL_CHUNK_SIZE
        return [",".join(countries[i : i + size]) for i in range(0, len(countries), size)]

    @staticmethod
    async def aextract_data(
        query: FinanceConsumerPriceIndexQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        collector: SourceCollector | None = kwargs.get("collector")
        if is_china(query.country):
            registry = resolve_registry(kwargs)
            akshare = registry.get("akshare")
            # A disabled source is skipped before any request (nothing recorded).
            if akshare is None or not getattr(akshare, "enabled", True) or not hasattr(akshare, "fetch_macro_cpi"):
                return {"rows": [], "source": "akshare"}
            try:
                data = await akshare.fetch_macro_cpi(transform=query.transform)
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error("akshare", exc)
                raise QueryError.from_exception(exc, source="akshare") from exc
            if collector is not None:
                (collector.record_empty if not data else collector.record_success)("akshare")
            rows = [
                {
                    "date": row["date"],
                    "country": "china",
                    "value": row.get("value"),
                    "source": "akshare",
                }
                for row in data
            ]
            if query.frequency == "annual":
                rows = _aggregate_annual(rows)
            return {"rows": _filter_date_range(rows, query.start_date, query.end_date), "source": "akshare"}

        from openbb_oecd.models.consumer_price_index import OECDCPIFetcher

        rows: list[dict[str, Any]] = []
        provider_meta: dict[str, Any] = {}
        groups = FinanceConsumerPriceIndexFetcher._oecd_country_groups(query.country)
        # Country lists are split into bounded chunks (the provider folds the list into its cache
        # file name, 255-byte limit). Each chunk is a separate provider call through the unified
        # executor and the records are merged.
        failures: list[QueryError] = []
        for country in groups:
            # The empty-vs-malformed verdict is computed once per failure and shared by the executor
            # (which records the outcome) and this loop; nothing is attached to the public exception.
            verdict: dict[str, bool] = {}

            def _is_valid_empty(exc: QueryError, *, _evidence=None, _country=country) -> bool:
                if not FinanceConsumerPriceIndexFetcher._is_frame_error(exc):
                    return False
                verdict["empty"] = _empty_sdmx_verdict(
                    _evidence or TransportEvidence(),
                    lambda c=_country: FinanceConsumerPriceIndexFetcher._cached_frame_path(c, query),
                )
                return verdict["empty"]

            def _reject_malformed_sdmx(exchange: HttpExchange) -> None:
                # Runs inside the HTTP layer, before the provider parses (and caches) the body: a
                # malformed document must never become an empty frame in the provider's cache.
                if _sdmx_verdict(exchange.text) == "malformed":
                    raise SourceError("OECD returned a malformed SDMX data message")

            try:
                with observe_requests(validate=_reject_malformed_sdmx) as evidence:
                    result = await run_provider_fetcher(
                        OECDCPIFetcher,
                        {
                            "country": country,
                            "transform": query.transform,
                            "frequency": query.frequency,
                            "harmonized": query.harmonized,
                            "start_date": query.start_date,
                            "end_date": query.end_date,
                        },
                        credentials=dict(credentials) if credentials else {},
                        source="oecd",
                        collector=collector,
                        is_valid_empty=lambda exc: _is_valid_empty(exc, _evidence=evidence),
                    )
            except ParameterValidationError:
                raise
            except QueryError as exc:
                if verdict.get("empty") or _is_valid_empty(exc, _evidence=evidence):
                    # A chunk whose areas have no observations comes back as an empty SDMX data set;
                    # the provider then fails inside its frame filter: a valid empty response
                    # (recorded as empty by run_provider_fetcher, exactly once).
                    continue
                if len(groups) == 1:
                    raise  # a single explicit country keeps single-source semantics
                failures.append(exc)  # already recorded once by run_provider_fetcher
                continue
            rows.extend({**row, "source": "oecd"} for row in result.to_dicts())
            provider_meta.update(result.metadata or {})
        if failures and not rows and collector is not None:
            # Every chunk failed and nothing came back: a failed request set, not an empty success.
            raise failures[-1]
        if collector is not None:
            (collector.record_empty if not rows else collector.record_success)("oecd")
        return {"rows": rows, "source": "oecd", "metadata": provider_meta}

    @staticmethod
    def transform_data(
        query: FinanceConsumerPriceIndexQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceConsumerPriceIndexData]]:
        del kwargs
        rows = data.get("rows", []) if isinstance(data, dict) else []
        records = [
            FinanceConsumerPriceIndexData(
                date=_to_date(row["date"]),
                country=row.get("country"),
                value=row.get("value"),
                source=row.get("source"),
            )
            for row in rows
        ]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records), "source": data.get("source")}
        if data.get("metadata"):
            meta["provider_metadata"] = data["metadata"]
        return AnnotatedResult(result=records, metadata=meta)


def _to_date(value: Any) -> dateType:
    if isinstance(value, dateType):
        return value
    if isinstance(value, str):
        try:
            return dateType.fromisoformat(value[:10])
        except ValueError:
            if len(value) == 7:  # YYYY-MM
                return dateType.fromisoformat(value + "-01")
            if len(value) == 8:  # YYYYMMDD
                return dateType.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:8]}")
    raise ValueError(f"unparseable date: {value!r}")


def _filter_date_range(
    data: list[dict[str, Any]],
    start_date: dateType | None,
    end_date: dateType | None,
) -> list[dict[str, Any]]:
    if not start_date and not end_date:
        return data
    return [
        row
        for row in data
        if (not start_date or _to_date(row["date"]) >= start_date)
        and (not end_date or _to_date(row["date"]) <= end_date)
    ]


def _aggregate_annual(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_year: dict[int, list[dict[str, Any]]] = {}
    for row in data:
        by_year.setdefault(_to_date(row["date"]).year, []).append(row)

    rows: list[dict[str, Any]] = []
    for year in sorted(by_year):
        values = [row.get("value") for row in by_year[year] if row.get("value") is not None]
        rows.append(
            {**by_year[year][-1], "date": f"{year}-12-31", "value": sum(values) / len(values) if values else None}
        )
    return rows
