"""Economic indicators: China via AKShare, international via EconDB, FMP single series via ConvexValue.

``source=auto`` (default) keeps the existing routing: China -> AKShare, everything else -> EconDB.
One addition: an FMP-exclusive single series (the ``FMP_ONLY_SERIES`` whitelist, first batch
``30YearFixedRateMortgageAverage`` / ``15YearFixedRateMortgageAverage``) asked for the US alone (or with
no ``country``) and without ``frequency`` / ``transform`` goes to ConvexValue ``economic-indicators``
instead of EconDB. ``source=convexvalue`` forces that route for any single FMP series name; it refuses
``main``, multiple indicators, non-US / multi-country and the EconDB-only transforms.

EconDB rejects ``symbol="main"`` combined with multiple countries; that combination is refused here at
parameter validation, before any upstream request. EconDB's own ``transform_query`` checks (raised as
``OpenBBError``) are classified as parameter errors by the executor as well.
"""

from __future__ import annotations

from datetime import date as dateType
from datetime import datetime
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.economic_indicators import EconomicIndicatorsData
from pydantic import Field, model_validator

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.executor import run_provider_fetcher
from openbb_finance.models._coverage import SourceCoverage
from openbb_finance.models._fmp import payload_rows, resolve_series_window
from openbb_finance.models._routed import resolve_registry
from openbb_finance.models._windows import utc_instant, utc_today
from openbb_finance.models.consumer_price_index import _to_date, is_china

#: FMP-exclusive single series that route to ConvexValue under ``source=auto`` (US / no country, no transform).
FMP_ONLY_SERIES: tuple[str, ...] = ("30YearFixedRateMortgageAverage", "15YearFixedRateMortgageAverage")
#: Longest span (days) asked of ``economic-indicators`` per request; longer windows are split.
FMP_INDICATOR_SEGMENT_DAYS = 360
FMP_INDICATOR_LOOKBACK_DAYS = 365
#: Longest span (days) asked of ``treasury-rates`` per request.
TREASURY_SEGMENT_DAYS = 90
TREASURY_LOOKBACK_DAYS = 90


def is_us_only(country_text: str) -> bool:
    return country_text.strip().upper() in {"", "US", "USA", "UNITED STATES", "UNITED_STATES", "UNITEDSTATES"}


def is_fmp_only_series(symbol: str, country_text: str, *, frequency: str | None, transform: str | None) -> bool:
    """``source=auto``: an FMP-exclusive name for the US alone, without the EconDB-only knobs."""
    return symbol in FMP_ONLY_SERIES and is_us_only(country_text) and not frequency and not transform


def _observation_row(row: dict[str, Any]) -> dict[str, Any]:
    """A CV ``economic-indicators`` row -> the standard record, judged inside the shape check:
    ``name`` -> ``symbol`` (text), ``date`` -> ``period_ending`` (a date), ``value`` a finite number
    or null (``"NaN"`` / ``"inf"`` text, a bool, a non-numeric string are malformed: the CLI emits
    strict JSON, so a NaN may never reach it)."""
    import math

    out = dict(row)
    name = row.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"name is not text: {name!r}")
    out["symbol"] = name
    # The observation day is parsed *here* and kept as the canonical ISO date: every later step
    # (window, sort, de-duplication, output) reads ``out["date"]``, so ``2025-12-31`` and
    # ``2025-12-31T00:00:00Z`` are one day, and a number (``1767139200``) is a malformed row.
    day = utc_instant(row.get("date"))
    if not isinstance(day, datetime):
        raise ValueError(f"date is not a calendar date: {row.get('date')!r}")
    out["date"] = day.date().isoformat()
    value = row.get("value")
    if value is not None:  # an explicit null is a legitimate "no figure" (the standard model allows it)
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"value is not a number: {value!r}")
        parsed = float(value)  # ValueError -> malformed
        if not math.isfinite(parsed):
            raise ValueError(f"value is not finite: {value!r}")
        out["value"] = parsed
    return out


async def _read_cv_series(
    query: FinanceEconomicIndicatorsQueryParams, collector: SourceCollector | None
) -> dict[str, Any]:
    """ConvexValue ``economic-indicators``: one series, <=360-day segments, date + series de-duplication, zeros kept.

    Without dates the upstream answers its most recent stretch (one request); with dates the window is
    split into <=360-day closed segments read in date order under the command budget. ``from``/``to``
    are sent as ISO days. A failed segment keeps the observations read and names the failed range in
    ``metadata.coverage``; a reversed window is a parameter error.
    """
    from openbb_finance.models import _fmp_paging as paging
    from openbb_finance.models._fmp import read_segments, resolve_series_window
    from openbb_finance.models._windows import utc_today
    from openbb_finance.sources import convexvalue as cv
    from openbb_finance.sources.convexvalue_source import ConvexValueMixedRows

    coverage = SourceCoverage("convexvalue")
    with paging.cv_request_scope(need=None):
        start, end = resolve_series_window(
            query.start_date, query.end_date, today=utc_today(), lookback=FMP_INDICATOR_LOOKBACK_DAYS
        )
        try:
            if start is None:
                assert end is None
                payload = await cv.fetch_fmp("economic-indicators", name=query.symbol)
                try:
                    rows = payload_rows(payload, "economic-indicators", strict=True, transform=_observation_row)
                except ConvexValueMixedRows as exc:
                    rows = exc.rows  # the valid observations stay, the malformed ones are a gap
                    coverage.gap("economic-indicators", exc)
                    coverage.truncated = True
                coverage.ok(len(rows))
            else:
                assert end is not None

                async def fetch_segment(seg_start: dateType, seg_end: dateType) -> list[dict[str, Any]]:
                    payload = await cv.fetch_fmp(
                        "economic-indicators",
                        name=query.symbol,
                        **{"from": seg_start.isoformat(), "to": seg_end.isoformat()},
                    )
                    try:
                        return payload_rows(payload, "economic-indicators", strict=True, transform=_observation_row)
                    except ConvexValueMixedRows as exc:
                        # The valid observations stay; the malformed ones are a named gap on this segment.
                        coverage.gap(f"economic-indicators/{seg_start.isoformat()}..{seg_end.isoformat()}", exc)
                        coverage.truncated = True
                        return exc.rows

                rows = await read_segments(
                    fetch_segment,
                    start=start,
                    end=end,
                    segment_days=FMP_INDICATOR_SEGMENT_DAYS,
                    coverage=coverage,
                    endpoint="economic-indicators",
                )
        except Exception as exc:  # noqa: BLE001 — nothing was read
            if collector is not None:
                collector.record_error("convexvalue", exc)
            raise QueryError.from_exception(exc, source="convexvalue") from exc
    if collector is not None:
        (collector.record_empty if not rows else collector.record_success)("convexvalue")
        for gap in coverage.gaps:
            collector.record_error("convexvalue", RuntimeError(gap.message))
    seen: set[tuple[str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for row in rows:
        key = (str(row.get("date") or ""), str(row.get("symbol") or query.symbol))
        day = str(row.get("date") or "")[:10]
        # A row outside the requested window is an upstream overrun (a single-day query answered a
        # whole quarter): it is never returned under a window the caller did not ask for.
        if key in seen or (start is not None and end is not None and not start.isoformat() <= day <= end.isoformat()):
            continue
        seen.add(key)
        deduped.append(row)
    deduped.sort(key=lambda r: str(r.get("date") or ""))
    out = [
        {
            "date": _to_date(str(row.get("date") or "")),
            "symbol": row.get("symbol") or query.symbol,
            "value": row.get("value"),
            "country": "US",
            "source": "convexvalue",
        }
        for row in deduped
    ]
    meta: dict[str, Any] = {
        "returned": len(out),
        "filtered": len(out),
        "endpoint": "economic-indicators",
        "source": "convexvalue",
        "truncated": coverage.truncated,
    }
    meta.update(paging.coverage_metadata(coverage))
    return {"rows": out, "source": "convexvalue", "metadata": meta}


def _split_countries(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [item for item in value if item]
    return [item for item in value.split(",") if item]


class FinanceEconomicIndicatorsQueryParams(QueryParams):
    """Economic indicators query.

    ``country`` defaults to ``None`` (EconDB then serves world/level series
    without a country filter). China uses AKShare and supports the symbols
    GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI.
    """

    symbol: str = Field(
        description=(
            "Indicator symbol. China/AKShare: GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI. "
            "EconDB: base symbols (GDP, CPI, ...), comma-separated, or 'main'."
        )
    )
    country: str | list[str] | None = Field(
        default=None,
        description="ISO codes or country names, comma-separated. China (china/cn/中国) uses AKShare.",
    )
    frequency: str | None = Field(
        default=None, description="Frequency (EconDB: annual/quarter/month; only valid with symbol 'main')."
    )
    transform: Literal["toya", "tpop", "tusd", "tpgp"] | None = Field(
        default=None,
        description="EconDB transformation: tpop (previous period), toya (year ago), tusd (USD), tpgp (% of GDP).",
    )
    start_date: dateType | None = Field(default=None, description="Start date (YYYY-MM-DD).")
    end_date: dateType | None = Field(default=None, description="End date (YYYY-MM-DD).")
    use_cache: bool = Field(default=True, description="EconDB: cache the request for one day.")
    source: Literal["auto", "convexvalue"] = Field(
        default="auto",
        description="auto (default: China AKShare, FMP-exclusive US single series ConvexValue, others EconDB) or "
        "convexvalue (any single FMP economic-indicators series name; US only, no frequency/transform).",
    )

    @model_validator(mode="after")
    def _main_single_country(self) -> FinanceEconomicIndicatorsQueryParams:
        if self.symbol.upper() == "MAIN" and len(_split_countries(self.country)) > 1:
            raise ValueError("The 'main' indicator cannot be combined with multiple countries.")
        if self.source == "convexvalue":
            if "," in self.symbol:
                raise ValueError("source=convexvalue serves a single series name.")
            if self.symbol.upper() == "MAIN":
                raise ValueError("source=convexvalue does not serve 'main'.")
            if not is_us_only(",".join(_split_countries(self.country))):
                raise ValueError("source=convexvalue serves US series only (country=US or omitted).")
            if self.frequency or self.transform:
                raise ValueError("source=convexvalue does not accept frequency/transform (EconDB-only).")
        return self


class FinanceEconomicIndicatorsData(EconomicIndicatorsData):
    """Economic indicator record."""

    source: str | None = Field(default=None, description="Data source: akshare, econdb or convexvalue.")


@command("economy.indicators", "宏观经济指标：中国走 AKShare，FMP 专属美国单序列走 ConvexValue，其他国家走 EconDB")
class FinanceEconomicIndicatorsFetcher(
    Fetcher[FinanceEconomicIndicatorsQueryParams, list[FinanceEconomicIndicatorsData]]
):
    """Fetcher for economic indicators."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEconomicIndicatorsQueryParams:
        params = dict(params)
        # The series name is normalized once, here (the same normalized value builds the request):
        # surrounding whitespace is not part of a name, a blank names no series.
        symbol = params.get("symbol")
        if isinstance(symbol, str):
            symbol = symbol.strip()
            params["symbol"] = symbol or None
        if symbol in (None, ""):
            raise ValueError("symbol must name one series (a blank names none)")
        query = FinanceEconomicIndicatorsQueryParams(**params)
        # The CV series carries its own contract, judged here — on the parsed query, in the parameter
        # stage — for the routes that will read CV (explicit source, or an FMP-only series name):
        # ``main`` (EconDB's multi-series request) names no single CV series, and the window follows
        # the 365-day look-back rule. The default AKShare / EconDB route keeps its own semantics.
        country_text = ",".join(_split_countries(query.country)) if query.country else ""
        if query.source == "convexvalue" or is_fmp_only_series(
            query.symbol, country_text, frequency=query.frequency, transform=query.transform
        ):
            resolve_series_window(
                query.start_date, query.end_date, today=utc_today(), lookback=FMP_INDICATOR_LOOKBACK_DAYS
            )
        return query

    @staticmethod
    async def aextract_data(
        query: FinanceEconomicIndicatorsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        collector: SourceCollector | None = kwargs.get("collector")
        country_text = ",".join(_split_countries(query.country)) if query.country else ""
        if query.source == "convexvalue" or is_fmp_only_series(
            query.symbol, country_text, frequency=query.frequency, transform=query.transform
        ):
            return await _read_cv_series(query, collector)
        if is_china(country_text):
            registry = resolve_registry(kwargs)
            akshare = registry.get("akshare")
            # A disabled source is skipped before any request (nothing recorded).
            if (
                akshare is None
                or not getattr(akshare, "enabled", True)
                or not hasattr(akshare, "fetch_macro_indicators")
            ):
                return {"rows": [], "source": "akshare"}
            try:
                data = await akshare.fetch_macro_indicators(
                    symbol=query.symbol,
                    start_date=str(query.start_date) if query.start_date else None,
                    end_date=str(query.end_date) if query.end_date else None,
                )
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error("akshare", exc)
                raise QueryError.from_exception(exc, source="akshare") from exc
            if collector is not None:
                (collector.record_empty if not data else collector.record_success)("akshare")
            return {"rows": [{**row, "source": row.get("source", "akshare")} for row in data], "source": "akshare"}

        from openbb_econdb.models.economic_indicators import EconDbEconomicIndicatorsFetcher

        result = await run_provider_fetcher(
            EconDbEconomicIndicatorsFetcher,
            {
                "symbol": query.symbol,
                "country": country_text or None,
                "frequency": query.frequency,
                "transform": query.transform,
                "start_date": query.start_date,
                "end_date": query.end_date,
                "use_cache": query.use_cache,
            },
            credentials=dict(credentials) if credentials else {},
            source="econdb",
            collector=kwargs.get("collector"),
        )
        rows = [{**row, "source": "econdb"} for row in result.to_dicts()]
        if collector is not None:
            (collector.record_empty if not rows else collector.record_success)("econdb")
        return {"rows": rows, "source": "econdb", "metadata": result.metadata}

    @staticmethod
    def transform_data(
        query: FinanceEconomicIndicatorsQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceEconomicIndicatorsData]]:
        del kwargs
        rows = data.get("rows", []) if isinstance(data, dict) else []
        records = [
            FinanceEconomicIndicatorsData(
                date=_to_date(row["date"]),
                symbol=row.get("symbol"),
                symbol_root=row.get("symbol_root"),
                country=row.get("country"),
                value=row.get("value"),
                source=row.get("source"),
            )
            for row in rows
        ]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records), "source": data.get("source")}
        if data.get("segments") is not None:
            meta["segments"] = data["segments"]
        if data.get("metadata"):
            # The ConvexValue branch carries its own coverage / truncation bookkeeping; it is surfaced
            # as-is (a failed later segment keeps the earlier rows *and* names the gap), while the
            # other sources keep their provider metadata under provider_metadata.
            provider_meta = dict(data["metadata"])
            for key in ("coverage", "truncated", "page"):
                if key in provider_meta:
                    meta[key] = provider_meta.pop(key)
            if provider_meta:
                meta["provider_metadata"] = provider_meta
        return AnnotatedResult(result=records, metadata=meta)
