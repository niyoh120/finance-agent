"""Economic indicators: China via AKShare, international via the EconDB provider Fetcher.

EconDB rejects ``symbol="main"`` combined with multiple countries; that
combination is refused here at parameter validation, before any upstream
request. EconDB's own ``transform_query`` checks (raised as ``OpenBBError``)
are classified as parameter errors by the executor as well.
"""

from __future__ import annotations

from datetime import date as dateType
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
from openbb_finance.models._routed import resolve_registry
from openbb_finance.models.consumer_price_index import _to_date, is_china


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

    @model_validator(mode="after")
    def _main_single_country(self) -> FinanceEconomicIndicatorsQueryParams:
        if self.symbol.upper() == "MAIN" and len(_split_countries(self.country)) > 1:
            raise ValueError("The 'main' indicator cannot be combined with multiple countries.")
        return self


class FinanceEconomicIndicatorsData(EconomicIndicatorsData):
    """Economic indicator record."""

    source: str | None = Field(default=None, description="Data source: akshare or econdb.")


@command("economy.indicators", "宏观经济指标：中国走 AKShare，其他国家走 EconDB provider；country 默认 None")
class FinanceEconomicIndicatorsFetcher(
    Fetcher[FinanceEconomicIndicatorsQueryParams, list[FinanceEconomicIndicatorsData]]
):
    """Fetcher for economic indicators."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEconomicIndicatorsQueryParams:
        return FinanceEconomicIndicatorsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEconomicIndicatorsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        collector: SourceCollector | None = kwargs.get("collector")
        country_text = ",".join(_split_countries(query.country)) if query.country else ""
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
            collector=collector,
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
        if data.get("metadata"):
            meta["provider_metadata"] = data["metadata"]
        return AnnotatedResult(result=records, metadata=meta)
