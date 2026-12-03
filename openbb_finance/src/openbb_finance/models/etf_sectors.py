"""ETF sector weightings from ConvexValue /fmp/stable/etf/sector-weightings."""

from __future__ import annotations

from typing import Any

from openbb_core.provider.abstract.annotated_result import AnnotatedResult
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from openbb_core.provider.standard_models.etf_sectors import (
    EtfSectorsData,
)
from openbb_core.provider.utils.descriptions import QUERY_DESCRIPTIONS
from pydantic import Field

from openbb_finance.commands import command
from openbb_finance.models._coverage import SourceCoverage, extracted_page, extraction_metadata
from openbb_finance.models._cv_list import fetch_fmp_collected


class FinanceEtfSectorsQueryParams(QueryParams):
    """ETF sector weightings query."""

    symbol: str = Field(description=QUERY_DESCRIPTIONS.get("symbol", ""))


class FinanceEtfSectorsData(EtfSectorsData):
    """ETF sector weighting row."""

    __alias_dict__ = {
        "weight": "weightPercentage",
    }

    weight: float = Field(description="Sector weight (percentage).")


@command("etf.sectors", "ETF 行业权重（ConvexValue/FMP）")
class FinanceEtfSectorsFetcher(Fetcher[FinanceEtfSectorsQueryParams, list[FinanceEtfSectorsData]]):
    """Fetcher for ConvexValue/FMP ETF sector weightings."""

    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> FinanceEtfSectorsQueryParams:
        return FinanceEtfSectorsQueryParams(**params)

    @staticmethod
    async def aextract_data(
        query: FinanceEtfSectorsQueryParams,
        credentials: dict[str, str] | None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del credentials
        coverage = SourceCoverage("convexvalue")
        rows = await fetch_fmp_collected(
            "etf/sector-weightings", kwargs.get("collector"), symbol=query.symbol, coverage=coverage
        )
        return extracted_page(
            rows, None, coverage, collector=kwargs.get("collector")
        )  # finalize_list slices and counts

    @staticmethod
    def transform_data(
        query: FinanceEtfSectorsQueryParams,
        data: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AnnotatedResult[list[FinanceEtfSectorsData]]:
        del query, kwargs
        records = [FinanceEtfSectorsData.model_validate(row) for row in data]
        meta: dict[str, Any] = {"returned": len(records), "filtered": len(records)}
        extraction_metadata(data, into=meta)
        return AnnotatedResult(result=records, metadata=meta)
