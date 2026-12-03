"""Nominal GDP: China via AKShare, international via the OECD provider Fetcher."""

from __future__ import annotations

from datetime import date as dateType
from typing import Any, Literal

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.gdp_nominal import GdpNominalData
from pydantic import Field

from openbb_finance.collector import SourceCollector
from openbb_finance.commands import command
from openbb_finance.errors import QueryError
from openbb_finance.executor import run_provider_fetcher
from openbb_finance.models._routed import resolve_registry
from openbb_finance.models.consumer_price_index import _filter_date_range, _to_date, is_china


class FinanceGdpNominalQueryParams(QueryParams):
    """Nominal GDP query."""

    country: str | None = Field(
        default="china",
        description="Country name. China (china/cn/中国) uses AKShare; other countries use OECD. "
        "OECD accepts comma-separated countries and 'all'.",
    )
    frequency: Literal["quarter", "annual"] = Field(default="quarter", description="Frequency (OECD branch).")
    units: Literal["level", "index", "capita"] = Field(default="level", description="OECD units; level/capita in USD.")
    price_base: Literal["current_prices", "volume"] = Field(
        default="current_prices", description="OECD price base; volume is chain-linked volume."
    )
    start_date: dateType | None = Field(default=None, description="Start date (YYYY-MM-DD).")
    end_date: dateType | None = Field(default=None, description="End date (YYYY-MM-DD).")


class FinanceGdpNominalData(GdpNominalData):
    """Nominal GDP record."""

    source: str | None = Field(default=None, description="Data source: akshare or oecd.")


@command("economy.gdp.nominal", "名义 GDP：中国走 AKShare，其他国家走 OECD provider；默认 china")
class FinanceGdpNominalFetcher(Fetcher[FinanceGdpNominalQueryParams, list[FinanceGdpNominalData]]):
    """Fetcher for nominal GDP data."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceGdpNominalQueryParams:
        return FinanceGdpNominalQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceGdpNominalQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        collector: SourceCollector | None = kwargs.get("collector")
        if is_china(query.country):
            registry = resolve_registry(kwargs)
            akshare = registry.get("akshare")
            # A disabled source is skipped before any request (nothing recorded).
            if akshare is None or not getattr(akshare, "enabled", True) or not hasattr(akshare, "fetch_macro_gdp"):
                return {"rows": [], "source": "akshare"}
            try:
                data = await akshare.fetch_macro_gdp()
            except Exception as exc:  # noqa: BLE001
                if collector is not None:
                    collector.record_error("akshare", exc)
                raise QueryError.from_exception(exc, source="akshare") from exc
            if collector is not None:
                (collector.record_empty if not data else collector.record_success)("akshare")
            rows = [
                {"date": row["date"], "country": "china", "value": row.get("value"), "source": "akshare"}
                for row in data
            ]
            return {"rows": _filter_date_range(rows, query.start_date, query.end_date), "source": "akshare"}

        from openbb_oecd.models.gdp_nominal import OECDGdpNominalFetcher

        result = await run_provider_fetcher(
            OECDGdpNominalFetcher,
            {
                "country": query.country,
                "frequency": query.frequency,
                "units": query.units,
                "price_base": query.price_base,
                "start_date": query.start_date,
                "end_date": query.end_date,
            },
            credentials=dict(credentials) if credentials else {},
            source="oecd",
            collector=kwargs.get("collector"),
        )
        rows = [{**row, "source": "oecd"} for row in result.to_dicts()]
        if collector is not None:
            (collector.record_empty if not rows else collector.record_success)("oecd")
        return {"rows": rows, "source": "oecd", "metadata": result.metadata}

    @staticmethod
    def transform_data(
        query: FinanceGdpNominalQueryParams,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceGdpNominalData]]:
        del kwargs
        rows = data.get("rows", []) if isinstance(data, dict) else []
        records = [
            FinanceGdpNominalData(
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
