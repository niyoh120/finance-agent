"""Macro commands: China (AKShare) and international (OECD / EconDB provider Fetchers).

The international branches run the real provider code from ``openbb-oecd`` /
``openbb-econdb``; only the HTTP layer is replaced (``get_possibly_cached_data``
for the OECD SDMX CSV, ``amake_request`` / ``fetch_data`` for EconDB JSON).
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
from types import SimpleNamespace
from typing import Any

import aiohttp
import openbb_finance.models._routed as routed
import pytest
import requests
from openbb_core.app.model.abstract.error import OpenBBError
from openbb_finance.models.available_indicators import FinanceAvailableIndicatorsFetcher
from openbb_finance.models.consumer_price_index import FinanceConsumerPriceIndexFetcher, is_china
from openbb_finance.models.economic_indicators import FinanceEconomicIndicatorsFetcher
from openbb_finance.models.gdp_nominal import FinanceGdpNominalFetcher
from openbb_finance.sources.akshare import AkshareSource, _normalize_macro_date
from pandas import DataFrame

from openbb_finance import ParameterValidationError, QueryError, api

pytestmark = pytest.mark.anyio


class MockAkshareSource:
    name = "akshare"
    enabled = True

    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data
        self.calls: list[tuple[Any, ...]] = []

    async def fetch_macro_indicators(self, symbol: str, start_date=None, end_date=None):
        self.calls.append(("indicators", symbol, start_date, end_date))
        return self.data

    async def fetch_macro_gdp(self):
        self.calls.append(("gdp",))
        return self.data

    async def fetch_macro_cpi(self, transform: str = "index"):
        self.calls.append(("cpi", transform))
        return self.data


class MockRegistry:
    def __init__(self, source: MockAkshareSource | None) -> None:
        self.source = source

    def get(self, name: str):
        return self.source if name == "akshare" else None

    def ordered_by_names(self, names):
        return [self.source] if self.source else []


@pytest.fixture
def akshare_registry(monkeypatch: pytest.MonkeyPatch):
    source = MockAkshareSource(
        [
            {
                "date": "2024-01-17",
                "symbol": "GDP_YOY",
                "symbol_root": "GDP",
                "country": "china",
                "value": 5.2,
                "consensus": 5.3,
                "previous": 4.9,
                "source": "akshare",
            }
        ]
    )
    monkeypatch.setattr(routed, "build_default_registry", lambda: MockRegistry(source))
    return source


# --------------------------------------------------------------------------- #
# China branch (AKShare)
# --------------------------------------------------------------------------- #


async def test_economic_indicators_china_via_api(akshare_registry: MockAkshareSource) -> None:
    result = api.fetch("economy.indicators", symbol="GDP", country="china")
    assert [r.symbol for r in result.records] == ["GDP_YOY"]
    assert result.records[0].value == 5.2
    assert result.metadata["source"] == "akshare"
    assert akshare_registry.calls == [("indicators", "GDP", None, None)]


async def test_economic_indicators_country_variants_all_use_akshare(akshare_registry: MockAkshareSource) -> None:
    for country in ["china", "CN", "中国", "Chinese"]:
        assert is_china(country)
        result = api.fetch("economy.indicators", symbol="GDP", country=country)
        assert result.metadata["source"] == "akshare"


async def test_economic_indicators_country_defaults_to_none(akshare_registry: MockAkshareSource) -> None:
    described = api.describe("economy.indicators")
    country = next(p for p in described["params"] if p["name"] == "country")
    assert country["default"] is None


async def test_gdp_nominal_china_filters_date_range(monkeypatch: pytest.MonkeyPatch) -> None:
    source = MockAkshareSource(
        [
            {"date": "2023-12-31", "value": 1.0, "source": "akshare"},
            {"date": "2024-03-31", "value": 2.0, "source": "akshare"},
            {"date": "2024-06-30", "value": 3.0, "source": "akshare"},
        ]
    )
    monkeypatch.setattr(routed, "build_default_registry", lambda: MockRegistry(source))
    result = api.fetch("economy.gdp.nominal", country="china", start_date="2024-01-01", end_date="2024-12-31")
    assert [r.value for r in result.records] == [2.0, 3.0]
    assert all(r.source == "akshare" for r in result.records)


async def test_cpi_china_monthly_and_annual_aggregate(akshare_registry: MockAkshareSource) -> None:
    akshare_registry.data = [
        {"date": "2024-01-01", "value": 100.0, "source": "akshare"},
        {"date": "2024-02-01", "value": 101.0, "source": "akshare"},
    ]
    monthly = api.fetch("economy.cpi", country="china", transform="yoy")
    assert len(monthly.records) == 2
    assert akshare_registry.calls[-1] == ("cpi", "yoy")
    annual = api.fetch("economy.cpi", country="china", frequency="annual")
    assert len(annual.records) == 1
    assert annual.records[0].date.isoformat() == "2024-12-31"
    assert annual.records[0].value == pytest.approx(100.5)


async def test_akshare_failure_is_query_error_with_source(akshare_registry: MockAkshareSource) -> None:
    async def boom(*args, **kwargs):
        raise RuntimeError("akshare exploded")

    akshare_registry.fetch_macro_gdp = boom
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.gdp.nominal", country="china")
    assert excinfo.value.detail.source == "akshare"


def test_macro_month_date_normalization() -> None:
    assert _normalize_macro_date("2022年10月份") == "2022-10-01"
    assert _normalize_macro_date("2024年第1季度") == "2024-03-31"
    assert _normalize_macro_date("2024年第1-4季度") == "2024-12-31"


async def test_akshare_macro_indicators_dispatches_base_and_yoy_symbols() -> None:
    class MockAkshareMacroSource:
        fetch_macro_indicators = AkshareSource.fetch_macro_indicators

        async def fetch_macro_gdp(self):
            return [{"date": "2024-03-31", "symbol": "GDP", "value": 296299.0}]

        async def fetch_macro_gdp_yearly(self):
            return [{"date": "2024-04-16", "symbol": "GDP_YOY", "value": 5.3}]

        async def fetch_macro_cpi(self, transform="index"):
            assert transform == "index"
            return [{"date": "2024-01-01", "symbol": "CPI", "value": 100.1}]

        async def fetch_macro_cpi_yearly(self):
            return [{"date": "2024-01-10", "symbol": "CPI_YOY", "value": -0.3}]

    source = MockAkshareMacroSource()
    assert (await source.fetch_macro_indicators("GDP"))[0]["symbol"] == "GDP"
    assert (await source.fetch_macro_indicators("GDP_YOY"))[0]["symbol"] == "GDP_YOY"
    assert (await source.fetch_macro_indicators("CPI"))[0]["symbol"] == "CPI"
    assert (await source.fetch_macro_indicators("CPI_YOY"))[0]["symbol"] == "CPI_YOY"


# --------------------------------------------------------------------------- #
# Parameter validation (before any request)
# --------------------------------------------------------------------------- #


def test_main_indicator_rejects_multiple_countries_before_any_request(akshare_registry) -> None:
    with pytest.raises(ParameterValidationError) as excinfo:
        api.fetch("economy.indicators", symbol="main", country="US,DE")
    assert "multiple countries" in excinfo.value.detail.message
    assert akshare_registry.calls == []


async def test_provider_transform_query_openbb_error_is_parameter_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Driving the real EconDB Fetcher through the executor: its transform_query
    rejects MAIN + multi-country as OpenBBError and the executor classifies that
    as a parameter error (no extraction runs)."""
    from openbb_econdb.models.economic_indicators import EconDbEconomicIndicatorsFetcher
    from openbb_finance.executor import run_fetcher

    seen: list[str] = []

    async def fake_extract(query, credentials, **kwargs):  # pragma: no cover - must not run
        seen.append("extract")
        return []

    monkeypatch.setattr(EconDbEconomicIndicatorsFetcher, "extract_data", staticmethod(fake_extract))
    with pytest.raises(ParameterValidationError) as excinfo:
        await run_fetcher(
            EconDbEconomicIndicatorsFetcher,
            {"symbol": "main", "country": "US,DE"},
            credentials={},
            source="econdb",
        )
    assert isinstance(excinfo.value.__cause__, OpenBBError)
    assert seen == []


# --------------------------------------------------------------------------- #
# International branches: real provider code, HTTP replaced
# --------------------------------------------------------------------------- #


def _oecd_cpi_frame() -> DataFrame:
    return DataFrame(
        {
            "REF_AREA": ["USA", "USA", "FRA"],
            "TIME_PERIOD": ["2024-Q1", "2024-02", "2024-02"],
            "VALUE": [3.1, 2.9, 120.4],
            "EXPENDITURE": ["_T", "_T", "CP01"],
            "METHODOLOGY": ["N", "N", "N"],
            "UNIT_MEASURE": ["PA", "PA", "IX"],
            "FREQ": ["Q", "M", "M"],
        }
    )


class _FakeRequestsResponse:
    """Minimal ``requests`` response stand-in for the OECD provider's synchronous ``make_request`` path."""

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code}")


#: An SDMX-ML message with no observations (empty DataSet): the provider's zero-column frame case.
_EMPTY_SDMX = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")

#: Real SDMX-ML answer (trimmed header) for USA+DEU, 2024-Q1..Q2, yoy (GY), index (PA), quarterly —
#: captured from the live OECD endpoint on 2026-10-27 so the provider's real XML parsing runs in tests.
_OECD_CPI_XML = (pathlib.Path(__file__).parent / "fixtures" / "oecd_cpi_usa_deu_2024q1q2.xml").read_text(
    encoding="utf-8"
)


def _stub_requests(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """HTTP boundary for the OECD provider: ``requests.Session.send`` answers through
    *handler(method, url) -> (status, payload_or_text)*; the library's transport observer (installed on
    ``Session.request``) still sees every exchange. ``payload`` may be a JSON object/list or a string body."""
    from conftest import json_response

    def fake_send(self, prepared, **kwargs):
        status, payload = handler(prepared.method, prepared.url)
        return json_response(
            status,
            payload if not isinstance(payload, str) else None,
            text=payload if isinstance(payload, str) else None,
        )

    monkeypatch.setattr(requests.Session, "send", fake_send)


@pytest.fixture
def oecd_cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path) -> pathlib.Path:
    """Point the OECD provider's on-disk cache at a temp dir (its real cache path still runs)."""
    cache = tmp_path / "oecd_cache"
    cache.mkdir()
    # The provider computes ``cache`` at import time, so the module attribute is what must be redirected.
    import openbb_oecd.utils.helpers as oecd_helpers

    monkeypatch.setattr(oecd_helpers, "cache", str(cache))
    return cache


async def test_cpi_international_runs_real_oecd_provider(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir: pathlib.Path
) -> None:
    """Real OECD CPI provider end to end (URL build, real XML parse, on-disk cache, filter, yoy normalization);
    only ``requests`` is replaced with the captured SDMX-ML fixture."""
    urls: list[str] = []
    _stub_requests(monkeypatch, lambda method, url: (urls.append(url), (200, _OECD_CPI_XML))[1])
    result = api.fetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")
    # USA only (REF_AREA filter), quarterly, PA; yoy values normalized /100 and sorted by date.
    assert [(r.date.isoformat(), r.country, round(r.value, 6)) for r in result.records] == [
        ("2024-01-01", "united_states", 0.032410),
        ("2024-04-01", "united_states", 0.031989),
    ]
    assert all(r.source == "oecd" for r in result.records)
    assert urls and urls[0].startswith("https://sdmx.oecd.org/public/rest/data/")
    assert any(oecd_cache_dir.rglob("*.csv"))  # the real cache path wrote the frame


async def test_cpi_country_all_returns_every_country_through_real_provider(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir: pathlib.Path
) -> None:
    """F17: ``country='all'`` must return every reporting country. The installed OECD provider maps 'all' to an
    empty area and then filters ``REF_AREA==''`` (zero rows); the library expands 'all' into bounded country
    chunks (the provider folds the list into its cache file name, 255-byte limit) so the provider's own
    multi-country branch runs. Real provider filtering over the captured USA+DEU SDMX-ML."""
    urls: list[str] = []
    # Only the chunk containing USA/DEU matches the fixture's areas; other chunks get an empty data message.
    empty = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")

    def handler(method: str, url: str) -> tuple[int, str]:
        urls.append(url)
        area = url.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0]
        # The chunk holding USA or DEU answers with the captured fixture (the provider filters by its own
        # area list, so the USA chunk yields USA rows and the DEU chunk yields DEU rows); others are empty.
        return 200, _OECD_CPI_XML if {"USA", "DEU"} & set(area.split("+")) else empty

    _stub_requests(monkeypatch, handler)
    result = api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")
    assert {r.country for r in result.records} == {"united_states", "germany"}
    assert all(r.source == "oecd" for r in result.records)
    areas = [u.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0] for u in urls]
    assert len(areas) >= 2 and all(areas)
    all_codes = {code for area in areas for code in area.split("+")}
    assert {"USA", "DEU"} <= all_codes
    assert not {"OECD", "OECDE", "EA20", "EU27_2020", "G7", "G20", ""} & all_codes
    # The provider folds the query into its cache file name: every chunk's key stays under 255 bytes.
    from openbb_oecd.utils.helpers import query_dict_to_path

    assert all(
        len(
            query_dict_to_path(
                {"country": a, "transform": "yoy", "frequency": "quarter", "harmonized": False, "expenditure": "all"}
            )
        )
        <= 200
        for a in areas
    )


async def test_cpi_explicit_long_country_list_is_chunked_under_cache_limit(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F17: an explicit comma-separated list longer than one chunk is split too (the provider folds it into
    the cache file name); every cache key stays under the limit and the records are merged."""
    from openbb_finance.models.consumer_price_index import FinanceConsumerPriceIndexFetcher as F

    groups = F._oecd_country_groups(
        "united_states,germany,france,italy,spain,japan,korea,china,india,brazil,canada,mexico,turkey"
    )
    assert len(groups) == 2 and all(len(g.split(",")) <= F._OECD_ALL_CHUNK_SIZE for g in groups)
    assert F._oecd_country_groups("united_states") == ["united_states"]
    assert F._oecd_country_groups("united_states,germany") == ["united_states,germany"]
    from openbb_oecd.utils.helpers import query_dict_to_path

    assert all(
        len(
            query_dict_to_path(
                {"country": g, "transform": "yoy", "frequency": "quarter", "harmonized": False, "expenditure": "all"}
            )
        )
        <= 200
        for g in groups
    )


async def test_cpi_all_chunks_without_observations_are_valid_empty_not_errors(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F21: a chunk whose SDMX answer has no observations is a valid empty response (no source_errors);
    the chunk holding data still answers; no duplicate entries."""
    empty = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")

    def handler(method: str, url: str):
        area = url.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0]
        return 200, _OECD_CPI_XML if "USA" in area.split("+") else empty

    _stub_requests(monkeypatch, handler)
    result = api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")
    assert {r.country for r in result.records} == {"united_states"}  # DEU chunk was empty -> nothing for Germany
    assert "source_errors" not in result.metadata


async def test_cpi_all_every_chunk_failing_is_a_query_error_and_partial_failure_is_recorded_once_per_chunk(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F21: every chunk's request failing raises QueryError (never an empty success); with one chunk
    answering, each failed chunk appears exactly once in source_errors (no duplicate from the merge loop)."""
    empty = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")
    mode = {"all_fail": True}

    def handler(method: str, url: str):
        if mode["all_fail"]:
            return 503, "Service Unavailable"
        area = url.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0]
        return 200, _OECD_CPI_XML if "USA" in area.split("+") else empty

    _stub_requests(monkeypatch, handler)
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")
    assert excinfo.value.detail.source == "oecd"

    # One chunk answers with HTTP 503, the others are empty/valid: exactly one source_errors entry.
    def handler2(method: str, url: str):
        area = url.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0]
        if "USA" not in area.split("+") and "ARG" in area.split("+"):
            return 503, "Service Unavailable"
        return 200, _OECD_CPI_XML if "USA" in area.split("+") else empty

    _stub_requests(monkeypatch, handler2)
    result = api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")
    assert {r.country for r in result.records} == {"united_states"}
    assert [e["source"] for e in result.metadata["source_errors"]] == ["oecd"]


async def test_cpi_malformed_sdmx_with_observations_is_a_failed_request(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F27: an SDMX answer that *has* observations but lacks a queried column is malformed (failed request),
    never a valid empty response. Same transport stub as the ``all`` tests; only the body differs."""
    malformed = _OECD_CPI_XML.replace('id="METHODOLOGY"', 'id="METHODOLOGY_X"')
    assert "<generic:Obs" in malformed and malformed != _OECD_CPI_XML
    _stub_requests(monkeypatch, lambda method, url: (200, malformed))
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")
    assert excinfo.value.detail.source == "oecd"

    # Through ``all``: the malformed chunk is a failed request (recorded), a chunk with data still answers.
    def handler(method: str, url: str):
        area = url.split("/data/", 1)[1].split("/", 2)[1].split(".", 1)[0]
        if "DEU" in area.split("+"):
            return 200, malformed
        return 200, _OECD_CPI_XML if "USA" in area.split("+") else _EMPTY_SDMX

    _stub_requests(monkeypatch, handler)
    result = api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")
    assert {r.country for r in result.records} == {"united_states"}
    assert [e["source"] for e in result.metadata["source_errors"]] == ["oecd"]  # the malformed chunk, once
    # Every chunk malformed/failed (single source: OECD) -> QueryError, never an empty success.
    for cached in oecd_cache_dir.iterdir():  # the real provider cache would otherwise answer from disk
        cached.unlink()
    _stub_requests(monkeypatch, lambda method, url: (200, malformed))
    with pytest.raises(QueryError):
        api.fetch("economy.cpi", country="all", transform="yoy", frequency="quarter")


async def test_cpi_empty_detection_is_namespace_aware(monkeypatch: pytest.MonkeyPatch, oecd_cache_dir) -> None:
    """F27: an SDMX document using a different (legal) namespace prefix still counts its observations;
    only a document without any ``Obs`` element (any namespace) is a valid empty response."""
    renamed = (
        _OECD_CPI_XML.replace("<generic:", "<g:").replace("</generic:", "</g:").replace("xmlns:generic=", "xmlns:g=")
    )
    assert "<generic:Obs" not in renamed and "<g:Obs" in renamed
    _stub_requests(monkeypatch, lambda method, url: (200, renamed))
    result = api.fetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")
    assert [(r.date.isoformat(), r.country) for r in result.records] == [
        ("2024-01-01", "united_states"),
        ("2024-04-01", "united_states"),
    ]
    # A malformed document under a renamed prefix is still a failed request (observations present).
    malformed = renamed.replace('id="METHODOLOGY"', 'id="METHODOLOGY_X"')
    for cached in oecd_cache_dir.iterdir():
        cached.unlink()
    _stub_requests(monkeypatch, lambda method, url: (200, malformed))
    with pytest.raises(QueryError):
        api.fetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")


async def test_cpi_empty_verdict_is_identical_on_network_and_cache_hits(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F36: a chunk with no observations is a valid empty response on the first (network) call *and* on
    later calls served from the provider's on-disk cache (no HTTP exchange then — the cached empty frame
    is inspected instead). An HTML body served with HTTP 200 is malformed, never empty; and the public
    exception never carries the response bodies (F39)."""
    empty = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")
    calls = {"n": 0}

    def handler(method: str, url: str):
        calls["n"] += 1
        return 200, empty

    _stub_requests(monkeypatch, handler)
    for attempt in (1, 2):
        result = api.fetch("economy.cpi", country="germany", transform="yoy", frequency="quarter")
        assert result.records == [] and "source_errors" not in result.metadata, attempt
    assert calls["n"] == 1  # the second call was a cache hit
    assert any(oecd_cache_dir.rglob("economy_cpi_country_germany-*.csv"))

    _stub_requests(monkeypatch, lambda method, url: (200, "<html>oops</html>"))
    for cached in oecd_cache_dir.rglob("economy_cpi_country_germany-*"):
        cached.unlink()
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.cpi", country="germany", transform="yoy", frequency="quarter")
    assert "Obs" not in json.dumps(vars(excinfo.value), default=str) and "html" not in json.dumps(
        vars(excinfo.value), default=str
    )


async def test_transport_observer_is_shared_and_never_stacks_across_alternating_commands(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F35: the OECD and AKShare paths share one ``requests`` observer; alternating the two commands many
    times never re-wraps ``requests.Session.request`` (no growing wrapper chain)."""
    import openbb_finance.transport as transport

    install = transport.install_requests_observer
    install()
    observer = requests.Session.request
    for _ in range(30):
        install()
    assert requests.Session.request is observer
    assert getattr(observer, "__openbb_observer__", None) == "requests"


async def test_cpi_unknown_country_name_is_rejected_before_any_request(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F29: an invalid name anywhere in the country list is a parameter error raised before the first chunk."""
    urls: list[str] = []
    _stub_requests(monkeypatch, lambda method, url: (urls.append(url), (200, _OECD_CPI_XML))[1])
    with pytest.raises(ParameterValidationError, match="unknown: atlantis"):
        api.fetch("economy.cpi", country="united_states,germany,atlantis", transform="yoy", frequency="quarter")
    assert urls == []  # nothing was requested (and nothing cached)
    assert not list(oecd_cache_dir.iterdir())


async def test_gdp_international_runs_real_oecd_provider(monkeypatch: pytest.MonkeyPatch, oecd_cache_dir) -> None:
    """Real OECD GDP provider (async amake_request + text callback + CSV parse); only aiohttp is replaced."""
    csv = "REF_AREA,TIME_PERIOD,OBS_VALUE\nUSA,2024-Q1,7000000\n"
    urls: list[str] = []
    _stub_aiohttp(monkeypatch, lambda method, url: (urls.append(url), (200, None, csv))[1])
    result = api.fetch("economy.gdp.nominal", country="united_states", units="level")
    assert urls and urls[0].startswith("https://sdmx.oecd.org/public/rest/data/")
    assert len(result.records) == 1
    assert result.records[0].country == "United States"
    assert result.records[0].value == 7_000_000_000_000
    assert result.records[0].source == "oecd"


def _econdb_main_payload() -> dict[str, Any]:
    return {
        "row_names": [{"code": "CPI", "verbose": "consumer price index", "is_parent": False}],
        "units_col": ["%"],
        "footnote": [],
        "data": [{"indicator": "CPI", "obs_time": "2024-01-01", "obs_value": 3.4}],
    }


async def test_indicators_main_single_country_runs_real_econdb_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real EconDB code end to end: only ``aiohttp.ClientSession._request`` is replaced."""
    urls: list[str] = []
    # ``get_main_indicators`` issues the parents request, then one children request per parent (none here).
    _stub_aiohttp(monkeypatch, lambda method, url: (urls.append(url), (200, _econdb_main_payload()))[1])
    result = api.fetch(
        "economy.indicators", symbol="main", country="US", frequency="quarter", transform="toya", use_cache=False
    )
    assert any("country_forecast/?country=US" in u for u in urls)
    assert result.metadata["source"] == "econdb"
    assert any(r.symbol_root == "CPI" for r in result.records)
    assert all(r.source == "econdb" for r in result.records)


async def test_indicators_multi_country_runs_real_econdb_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real EconDB series fetch + token exchange; only the HTTP layer is replaced."""
    urls: list[str] = []
    series_payload = {
        "count": 2,
        "next": None,
        "results": [
            {
                "ticker": "CPIUS",
                "description": "US CPI",
                "geography": "United States",
                "frequency": "monthly",
                "dataset": "db",
                "data": {"dates": ["2024-01-01", "2024-02-01"], "values": [3.1, 3.0]},
            },
            {
                "ticker": "CPIDE",
                "description": "German CPI",
                "geography": "Germany",
                "frequency": "monthly",
                "dataset": "db",
                "data": {"dates": ["2024-01-01"], "values": [2.9]},
            },
        ],
    }

    def handler(method: str, url: str):
        urls.append(url)
        if "create_token" in url:
            return 200, {"api_key": "tok"}
        return 200, series_payload

    _stub_aiohttp(monkeypatch, handler)
    result = api.fetch("economy.indicators", symbol="CPI", country="US,DE", use_cache=False)
    assert any("series/?ticker=%5BCPIUS" in u and "CPIDE" in u for u in urls)
    # UNITS["CPIUS"] is INDEX in the real helper tables, so the provider keeps the raw values.
    assert {(r.country, r.value) for r in result.records} == {
        ("United States", 3.1),
        ("United States", 3.0),
        ("Germany", 2.9),
    }
    assert {r.symbol for r in result.records} == {"CPIUS", "CPIDE"}
    assert "provider_metadata" in result.metadata


# ---- HTTP-boundary stubs: real amake_request + real EconDB parsing/validation run ------------ #


def _real_aiohttp_response(method: str, url: str, status: int, body: object, text: str | None, reason: str = ""):
    """A real ``aiohttp.ClientResponse`` (headers, status, body, JSON decoding with aiohttp's own
    ``ContentTypeError``/``TypeError`` semantics) so the provider and the library's observer on
    ``ClientResponse.read`` behave exactly as against the network."""
    from aiohttp import ClientResponse, HttpVersion11, RequestInfo
    from aiohttp.helpers import TimerNoop
    from multidict import CIMultiDict, CIMultiDictProxy
    from yarl import URL

    loop = asyncio.get_running_loop()
    target = URL(url)
    info = RequestInfo(target, method, CIMultiDictProxy(CIMultiDict()), target)
    response = ClientResponse(
        method,
        target,
        writer=None,
        continue100=None,
        timer=TimerNoop(),
        request_info=info,
        traces=[],
        loop=loop,
        session=None,
        stream_writer=SimpleNamespace(output_size=0),
    )
    is_json = text is None and body is not None
    payload = json.dumps(body) if is_json else (text or "")
    content_type = "application/json" if is_json else "text/plain"
    response._headers = CIMultiDictProxy(CIMultiDict({"Content-Type": content_type}))
    response._raw_headers = ((b"Content-Type", content_type.encode()),)
    response.status = status
    response.reason = reason or ("Service Unavailable" if status == 503 else "OK")
    response.version = HttpVersion11
    response._body = payload.encode()
    return response


def _stub_aiohttp(monkeypatch: pytest.MonkeyPatch, handler):
    """Route every ``aiohttp.ClientSession._request`` through
    *handler(method, url) -> (status, json_body_or_None, text, reason)* answered with a real
    ``ClientResponse``. The library's aiohttp observer (``ClientResponse.read``) keeps recording."""

    async def fake_request(self, method, url, **kwargs):
        status, body, text, reason = (*handler(method, str(url)), None, None, "")[:4]
        return _real_aiohttp_response(method, str(url), status, body, text, reason)

    monkeypatch.setattr(aiohttp.ClientSession, "_request", fake_request)


#: The official main-tickers catalogue format (header verbatim from econdb.com), two data rows.
_ECONDB_CSV_HEADER = (
    "short_ticker,iso,entity,frequency,currency,transformation,scale,source,description,"
    "first_date,last_date,last_insert_timestamp"
)
_ECONDB_CSV = (
    _ECONDB_CSV_HEADER
    + "\n"
    + 'RGDPUS,US,United States,Q,USD,Period level,Millions,"US Bureau of Economic Analysis",'
    + "Real GDP,2000-01-01,2025-01-01,2025-02-01 12:45:33\n"
    + 'CPIUS,US,United States,M,USD,Index 2015=100,Units,"US Bureau of Labor Statistics",'
    + "Consumer Price Index,2000-01-01,2025-01-01,2025-02-01 12:45:33\n"
)


async def test_available_indicators_cache_hit_verdict_matches_the_network_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F34 (review): the provider's ``CachedSession`` answers a hit from its SQLite store with a
    ``CachedResponse`` — a different class that never reaches ``ClientSession._request``. The library's
    observer must see that body too, so a header-only (valid empty) catalogue stays a valid empty on the
    hit and a 5xx-with-parseable-CSV stays a failure, with exactly one network exchange in total."""
    from multidict import CIMultiDict, CIMultiDictProxy

    network = {"n": 0}
    answer = {"status": 200, "body": _ECONDB_CSV.splitlines()[0] + "\n", "content_type": "text/csv"}

    async def request(self, method, url, **kwargs):
        network["n"] += 1
        response = _real_aiohttp_response(method, str(url), answer["status"], None, answer["body"])
        response._headers = CIMultiDictProxy(CIMultiDict({"Content-Type": answer["content_type"]}))
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    static = {"GDP", "GDP_YOY", "CPI", "CPI_YOY", "PPI", "PMI"}
    for attempt in (1, 2):  # the second call is served from the provider's SQLite cache
        result = api.fetch("economy.available-indicators", use_cache=True)
        assert {r.symbol for r in result.records} == static and "source_errors" not in result.metadata, attempt
    assert network["n"] == 1  # the second call was answered from the provider's SQLite cache

    # A 5xx whose body parses as the full catalogue is refused on the network path (a 5xx is never
    # stored, so the provider's cache cannot serve it later either).
    answer.update(status=503, body=_ECONDB_CSV, content_type="text/csv")
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert "RGDPUS" not in {r.symbol for r in result.records}
    assert result.metadata["source_errors"][0]["source"] == "econdb"
    assert network["n"] == 2


async def test_cpi_malformed_response_is_never_cached_as_an_empty_frame(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F36 (review): the provider caches the *parsed* frame, so an HTML error page (HTTP 200) would be
    persisted as an empty frame and a later cache hit would turn the failure into an empty success.
    The library drops that frame: first call and the following (network) call both fail, and no
    frame for the chunk is left behind."""
    calls = {"n": 0}

    def handler(method: str, url: str):
        calls["n"] += 1
        return 200, "<html>oops</html>"

    _stub_requests(monkeypatch, handler)
    for attempt in (1, 2):
        with pytest.raises(QueryError):
            api.fetch("economy.cpi", country="germany", transform="yoy", frequency="quarter")
        assert not list(oecd_cache_dir.rglob("economy_cpi_country_germany-*.csv")), attempt
    assert calls["n"] == 2  # nothing was served from a poisoned cache


async def test_cpi_malformed_response_is_rejected_before_the_provider_caches_it(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F36 (concurrent window): a malformed body is rejected *inside the HTTP layer*, before the
    provider parses and persists it. A second query issued while the first one is still inside that
    exchange therefore never finds a poisoned frame: both fail, no CSV is written, two exchanges."""
    import threading

    answered = threading.Event()
    release = threading.Event()

    def handler(method: str, url: str):
        answered.set()
        assert release.wait(10)
        return 200, "<html>oops</html>"

    _stub_requests(monkeypatch, handler)
    calls = {"n": 0}
    original = api.afetch

    async def counted(command, **params):
        calls["n"] += 1
        return await original(command, **params)

    monkeypatch.setattr(api, "afetch", counted)
    first = asyncio.create_task(api.afetch("economy.cpi", country="germany", transform="yoy", frequency="quarter"))
    assert await asyncio.to_thread(answered.wait, 5)
    second = asyncio.create_task(api.afetch("economy.cpi", country="germany", transform="yoy", frequency="quarter"))
    await asyncio.sleep(0.05)
    release.set()
    for task in (first, second):
        with pytest.raises(QueryError):
            await task
    assert calls["n"] == 2
    assert not list(oecd_cache_dir.rglob("*.csv"))


async def test_cpi_valid_empty_verdict_is_identical_for_harmonized_quarterly(
    monkeypatch: pytest.MonkeyPatch, oecd_cache_dir
) -> None:
    """F36 (review): the provider normalizes ``harmonized=True, frequency="quarter"`` to monthly before
    building its cache key; the library rebuilds the key the same way, so a valid empty answer stays
    a valid empty on a cache hit."""
    empty = (pathlib.Path(__file__).parent / "fixtures" / "oecd_sdmx_empty.xml").read_text(encoding="utf-8")
    calls = {"n": 0}

    def handler(method: str, url: str):
        calls["n"] += 1
        return 200, empty

    _stub_requests(monkeypatch, handler)
    for attempt in (1, 2):
        result = api.fetch("economy.cpi", country="germany", transform="yoy", frequency="quarter", harmonized=True)
        assert result.records == [] and "source_errors" not in result.metadata, attempt
    assert calls["n"] == 1  # the second call was a cache hit with the same verdict


async def test_indicators_provider_extract_failure_is_query_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real EconDB + real amake_request; the HTTP layer answers 503.

    The real chain with a real ``ClientResponse``: a 503 answered as JSON decodes, the provider iterates
    the ``None`` it gets for ``data`` and raises ``TypeError`` (a plain-text 503 fails earlier in aiohttp's
    ``ContentTypeError``); either way it is raised inside extract -> stage-2 classification (``QueryError``).
    """
    _stub_aiohttp(monkeypatch, lambda method, url: (503, {"error": "Service Unavailable"}, None))
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.indicators", symbol="main", country="US", use_cache=False)
    assert excinfo.value.detail.source == "econdb"
    import aiohttp

    assert isinstance(excinfo.value.__cause__, (TypeError, ValueError, aiohttp.ClientError))


async def test_indicators_malformed_records_are_query_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # A malformed payload (unparseable date) makes the real provider fail inside extract -> QueryError.
    _stub_aiohttp(
        monkeypatch,
        lambda method, url: (
            200,
            {
                "row_names": [{"code": "CPI", "verbose": "consumer price index", "is_parent": False}],
                "units_col": ["index"],
                "data": [{"indicator": "CPI", "obs_time": "not-a-date", "obs_value": "x"}],
            },
        ),
    )
    with pytest.raises(QueryError):
        api.fetch("economy.indicators", symbol="main", country="US", use_cache=False)


async def test_available_indicators_accepts_the_official_catalogue_format(monkeypatch: pytest.MonkeyPatch) -> None:
    """F34: the official main-tickers CSV carries ``frequency``/``first_date``/``last_insert_timestamp``
    and no ``multiplier`` (the provider computes it). Recognition is by the columns the provider
    reads (``short_ticker, iso, entity, scale, last_date``), extra columns allowed: the real provider
    turns the document into records through the public API."""
    official = (
        _ECONDB_CSV_HEADER
        + "\n"
        + 'GDPCN,CN,China,Q,DOMESTIC,Period level,Hundreds Millions,"National Bureau of Statistics, China",'
        + "Gross domestic product,2000-01-01,2023-10-01,2024-01-18 12:45:33.924570\n"
        + "PRCCN,CN,China,Y,DOMESTIC,Period level,Hundreds Millions,NBS,Private consumption,"
        + "2000-01-01,2022-01-01,2023\n"
    )
    _stub_aiohttp(monkeypatch, lambda method, url: (200, None, official))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert "source_errors" not in result.metadata
    econdb_rows = [r for r in result.records if r.symbol in {"GDPCN", "PRCCN"}]
    assert [r.symbol for r in econdb_rows] == ["GDPCN", "PRCCN"]  # the real provider's rows, as-is
    assert all(r.iso == "CN" and r.country == "China" for r in econdb_rows)


async def test_available_indicators_default_cache_recovers_after_a_malformed_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F44: with the default (cached) catalogue route, a malformed HTTP 200 body — official header
    plus an unterminated quote, or an HTML page — is rejected before the provider stores it; and
    should the provider's own parsing still fail on a stored body, that entry is evicted. Once the
    upstream recovers the *default* query returns the real catalogue instead of replaying the failure
    from the one-week cache."""
    seen = {"n": 0}
    answer = {"body": ""}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        return _real_aiohttp_response(method, str(url), 200, None, answer["body"])

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    import openbb_econdb.utils.helpers as econdb_helpers

    official_header = _ECONDB_CSV.splitlines()[0] + "\n"
    two_rows = _ECONDB_CSV
    cache_root = pathlib.Path(econdb_helpers.get_user_cache_directory()) / "http"
    for malformed in (two_rows + '"unterminated,row\n', "<html>Transient error</html>"):
        shutil.rmtree(cache_root, ignore_errors=True)  # a fresh provider cache per scenario
        answer["body"] = malformed
        first = api.fetch("economy.available-indicators")
        again = api.fetch("economy.available-indicators")
        assert [e["source"] for e in first.metadata["source_errors"]] == ["econdb"], malformed[:20]
        assert [e["source"] for e in again.metadata["source_errors"]] == ["econdb"], malformed[:20]
        answer["body"] = two_rows  # upstream recovers
        recovered = api.fetch("economy.available-indicators")
        assert "source_errors" not in recovered.metadata and {"RGDPUS", "CPIUS"} <= {
            r.symbol for r in recovered.records
        }
        answer["body"] = official_header  # valid empty stays a valid empty on the hit
        assert "source_errors" not in api.fetch("economy.available-indicators").metadata


async def test_available_indicators_blank_lines_are_tolerated_like_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    """F46: the provider's pandas reader skips blank lines, so a catalogue with a trailing blank line
    is a valid document and a header plus a blank line is the valid empty response — neither is a
    source failure. Real ragged rows and unterminated quotes stay malformed."""
    import openbb_econdb.utils.helpers as econdb_helpers

    seen = {"n": 0}
    answer = {"body": ""}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        return _real_aiohttp_response(method, str(url), 200, None, answer["body"])

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    cache_root = pathlib.Path(econdb_helpers.get_user_cache_directory()) / "http"
    header = _ECONDB_CSV.splitlines()[0]
    one_row = _ECONDB_CSV.splitlines()[1]
    cases = {
        header + "\n" + one_row + "\n\n": {"RGDPUS"},  # data + trailing blank line
        header + "\n" + one_row + "\n \t  \n": {"RGDPUS"},  # data + whitespace-only line
        "\n" + header + "\n" + one_row + "\n": {"RGDPUS"},  # blank line before the header
        header + "\n\n": None,  # header + blank line: valid empty
        header + "\n \t \n": None,  # header + whitespace-only line: valid empty
        header + "\n" + one_row + ",extra\n": "econdb",  # ragged: malformed
        header + "\n" + one_row + '\n"unterminated\n': "econdb",  # bad quote: malformed
        "\ufeff" + header + "\n" + one_row + "\n": {"RGDPUS"},  # UTF-8 BOM: valid (F51)
        header + "\n,\n": "econdb",  # delimiter-only record: a (ragged) data record, not blank (F50)
        header + '\n""\n': "econdb",  # quoted-empty record: a (ragged) data record (F50)
        header + "\n" + "," * 11 + "\n": "econdb",  # rectangular empty-field record: provider fails (F50)
    }
    for body, expected in cases.items():
        shutil.rmtree(cache_root, ignore_errors=True)
        answer["body"] = body
        result = api.fetch("economy.available-indicators", use_cache=False)
        if expected is None:
            assert "source_errors" not in result.metadata, body
        elif expected == "econdb":
            assert [e["source"] for e in result.metadata["source_errors"]] == ["econdb"], body
        else:
            assert "source_errors" not in result.metadata and expected <= {r.symbol for r in result.records}, body


async def test_available_indicators_bad_cache_entry_is_evicted_by_the_requested_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F44: the provider's cache is keyed by the URL it *requests* (``http://econdb.com/...``), while
    the transport evidence carries the final (post-301) URL. A body that passes the HTTP-layer
    validator but fails inside the provider's parsing (e.g. a numeric ``short_ticker``) is evicted by
    the requested URL, so the default (cached) query recovers once the upstream is healthy."""

    answer = {"body": ""}
    seen = {"n": 0}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        response = _real_aiohttp_response(
            method, str(url).replace("http://", "https://www."), 200, None, answer["body"]
        )
        redirect = _real_aiohttp_response(method, str(url), 301, None, "")
        redirect.release()
        response._history = (redirect,)
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    # A single numeric ``short_ticker`` row: syntactically valid CSV (passes the HTTP-layer validator),
    # but pandas infers an integer column and the provider's ``.str`` filter fails on it.
    header, first_row, _ = _ECONDB_CSV.splitlines()
    answer["body"] = header + "\n" + first_row.replace("RGDPUS", "123", 1) + "\n"
    first = api.fetch("economy.available-indicators")
    assert [e["source"] for e in first.metadata["source_errors"]] == ["econdb"]  # provider's pandas fails
    answer["body"] = _ECONDB_CSV  # upstream recovers
    network = seen["n"]
    recovered = api.fetch("economy.available-indicators")
    assert "source_errors" not in recovered.metadata and {"RGDPUS", "CPIUS"} <= {r.symbol for r in recovered.records}
    assert seen["n"] == network + 1  # the stale entry was evicted: one fresh request, not a replay


async def test_available_indicators_csv_semantics_match_the_provider_row_by_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F52/F53: the validator's notion of a blank line is exactly the provider's pandas
    ``skip_blank_lines`` — empty lines and lines of spaces/tabs, also right after a quoted field that
    spans several physical lines — while a record the provider reads as data is judged as data:
    a lone non-breaking space / form feed (pandas keeps them, the provider then fails), a header cell
    with surrounding whitespace (pandas keeps the space in the column name, the provider cannot find
    the column) and ``,`` / ``""`` records. Each body goes through the real provider and the public
    API alike and the verdict follows the provider's outcome."""
    import openbb_econdb.utils.helpers as econdb_helpers
    from openbb_econdb.models.available_indicators import EconDbAvailableIndicatorsFetcher

    header, first, second = _ECONDB_CSV.splitlines()
    multiline = first.replace("Real GDP,", '"Real\nGDP",')
    cases = {
        "multiline + trailing blank": (f"{header}\n{multiline}\n\n", "ok"),
        "multiline + middle blank": (f"{header}\n{multiline}\n\n{second}\n", "ok"),
        "multiline, no blank": (f"{header}\n{multiline}\n{second}\n", "ok"),
        "non-breaking space line": (f"{header}\n\u00a0\n", "econdb"),
        "form feed line": (f"{header}\n\f\n", "econdb"),
        "header cell with leading space": (f" {header}\n", "econdb"),
        "U+2028 inside a quoted header cell": (f'{header},"additional\u2028column"\n\n{first},extra\n', "ok"),
        # F56: a literal quote inside an unquoted field and a doubled quote inside a quoted one are
        # ordinary data for the csv module; the record count follows ``csv.reader.line_num``.
        "literal quote in an unquoted field": (
            header + "\n" + first.replace("Real GDP", 'Real GDP (index 6" base)') + "\n" + second + "\n",
            "ok",
        ),
        "doubled quote inside a quoted field": (
            header + "\n" + first.replace("Real GDP", '"Real GDP (index 6"" base)"') + "\n" + second + "\n",
            "ok",
        ),
    }
    answer = {"body": ""}

    async def request(self, method, url, **kwargs):
        return _real_aiohttp_response(method, str(url), 200, None, answer["body"])

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    for label, (body, expected) in cases.items():
        answer["body"] = body
        try:  # the real provider's own outcome, for reference
            await EconDbAvailableIndicatorsFetcher.fetch_data({"use_cache": False}, {})
            provider = "ok"
        except Exception:  # noqa: BLE001 — the point is that the provider fails on this body
            provider = "econdb"
        result = api.fetch("economy.available-indicators", use_cache=False)
        sources = [e["source"] for e in result.metadata.get("source_errors", [])]
        assert (sources == []) if expected == "ok" else (sources == ["econdb"]), (label, sources)
        assert (provider == "ok") if expected == "ok" else (provider == "econdb"), (label, provider)
        assert econdb_helpers  # module referenced


async def test_available_indicators_quoted_blank_record_and_cr_separators_follow_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F54/F55: a *quoted* record of spaces/tabs (``" "``, ``" \t "``) decodes to a single space cell
    like an unquoted blank line does, yet pandas reads it as a data row the provider fails on — the
    verdict is taken from the raw record (quoted → data), so it is a failed request that is evicted
    from the default cache and recovers. CR- and CRLF-separated documents are read like pandas does."""
    seen = {"n": 0}
    answer = {"body": ""}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        return _real_aiohttp_response(method, str(url), 200, None, answer["body"])

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    import openbb_econdb.utils.helpers as econdb_helpers

    cache_root = pathlib.Path(econdb_helpers.get_user_cache_directory()) / "http"
    header, first, second = _ECONDB_CSV.splitlines()
    # Default route: a quoted blank record is a failure (never a valid empty), then recovers.
    for quoted in ('" "', '" \t "'):
        shutil.rmtree(cache_root, ignore_errors=True)  # a fresh provider cache per scenario
        answer["body"] = f"{header}\n{first}\n{quoted}\n"
        result = api.fetch("economy.available-indicators")
        assert [e["source"] for e in result.metadata["source_errors"]] == ["econdb"], quoted
        answer["body"] = _ECONDB_CSV
        recovered = api.fetch("economy.available-indicators")
        assert "source_errors" not in recovered.metadata and {"RGDPUS", "CPIUS"} <= {
            r.symbol for r in recovered.records
        }
    # Unquoted blank record after the header: the valid empty response, no error.
    answer["body"] = f"{header}\n \t \n"
    assert "source_errors" not in api.fetch("economy.available-indicators", use_cache=False).metadata
    # CR and CRLF record separators: read like pandas.
    for separator in ("\r", "\r\n"):
        answer["body"] = separator.join((header, first, second)) + separator
        result = api.fetch("economy.available-indicators", use_cache=False)
        assert "source_errors" not in result.metadata and {"RGDPUS", "CPIUS"} <= {r.symbol for r in result.records}, (
            repr(separator)
        )


async def test_available_indicators_empty_field_record_is_a_failure_and_does_not_poison_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F50: a rectangular record of empty fields (`,,,,,,,,,,,`) passes the syntax check but is a
    NaN row for pandas, on which the provider fails. That is a failed request (never a valid empty
    success), and on the default route the stored body is evicted so the next query recovers."""
    import openbb_econdb.utils.helpers as econdb_helpers

    seen = {"n": 0}
    answer = {"body": ""}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        return _real_aiohttp_response(method, str(url), 200, None, answer["body"])

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    header, first_row, _ = _ECONDB_CSV.splitlines()
    answer["body"] = header + "\n" + "," * 11 + "\n"
    first = api.fetch("economy.available-indicators")
    assert [e["source"] for e in first.metadata["source_errors"]] == ["econdb"]
    answer["body"] = _ECONDB_CSV  # upstream recovers
    recovered = api.fetch("economy.available-indicators")
    assert "source_errors" not in recovered.metadata and {"RGDPUS", "CPIUS"} <= {r.symbol for r in recovered.records}
    assert seen["n"] == 2  # one failed request, one fresh request after the eviction
    assert econdb_helpers  # module referenced


async def test_available_indicators_unusable_cache_dir_still_returns_the_static_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F47: when the provider cannot even open its cache (the cache path's parent is a regular file)
    the default route still answers with the static catalogue and one econdb error — the fallback's
    own cache eviction must not raise on the unusable path — and ``use_cache=False`` works."""
    seen = {"n": 0}

    async def request(self, method, url, **kwargs):
        seen["n"] += 1
        return _real_aiohttp_response(method, str(url), 200, None, _ECONDB_CSV)

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    import openbb_econdb.utils.helpers as econdb_helpers

    not_a_dir = pathlib.Path(econdb_helpers.get_user_cache_directory()) / "cache-is-a-file"
    not_a_dir.touch()
    monkeypatch.setattr(econdb_helpers, "get_user_cache_directory", lambda: str(not_a_dir))
    result = api.fetch("economy.available-indicators")
    assert {"GDP", "CPI"} <= {r.symbol for r in result.records}
    assert [e["source"] for e in result.metadata["source_errors"]] == ["econdb"]
    assert seen["n"] == 0  # the provider failed before any exchange
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert "source_errors" not in result.metadata and {"RGDPUS", "CPIUS"} <= {r.symbol for r in result.records}


async def test_provider_empty_data_is_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real EconDB available_indicators: the catalogue CSV with its real header and no row -> the
    provider raises EmptyDataError -> empty success (no source_errors), static catalogue returned.
    A document with a *wrong* header (not the catalogue's columns) is a failed request: rejected at
    the HTTP layer before the provider parses it, static catalogue + one source error."""
    _stub_aiohttp(monkeypatch, lambda method, url: (200, None, _ECONDB_CSV.splitlines()[0] + "\n"))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert {"GDP", "CPI"} <= {r.symbol for r in result.records}
    assert "source_errors" not in result.metadata

    for wrong_body in ("short_ticker,entity,iso\n", "foo,bar\n", "<html>Temporary error, retry</html>"):
        _stub_aiohttp(monkeypatch, lambda method, url, body=wrong_body: (200, None, body))
        result = api.fetch("economy.available-indicators", use_cache=False)
        assert {"GDP", "CPI"} <= {r.symbol for r in result.records}
        assert [e["source"] for e in result.metadata["source_errors"]] == ["econdb"], wrong_body


async def test_available_indicators_catalog_runs_real_econdb_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real download_indicators (CSV parse, OECD filtering) + real EconDB transform; only the HTTP body is fake."""
    _stub_aiohttp(monkeypatch, lambda method, url: (200, None, _ECONDB_CSV))
    result = api.fetch("economy.available-indicators", use_cache=False)
    symbols = {r.symbol for r in result.records}
    assert {"GDP", "GDP_YOY", "CPI", "CPI_YOY", "PPI", "PMI"} <= symbols
    assert "RGDPUS" in symbols
    assert {r.source for r in result.records} == {"akshare", "econdb"}


async def test_available_indicators_econdb_failure_falls_back_to_static(monkeypatch: pytest.MonkeyPatch) -> None:
    # A request that fails inside the real provider (not through EmptyDataError) is recorded as a failed
    # request on the fallback route: the static catalogue is returned and source_errors lists EconDB.
    # (One data row with an unparseable column layout -> the real provider's parsing fails.)
    _stub_aiohttp(monkeypatch, lambda method, url: (200, None, _ECONDB_CSV + '"unparseable,row\n', ""))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert {r.symbol for r in result.records} == {"GDP", "GDP_YOY", "CPI", "CPI_YOY", "PPI", "PMI"}
    assert result.metadata["source_errors"][0]["source"] == "econdb"
    assert "catalogue" in result.metadata


async def test_available_indicators_header_only_csv_is_a_valid_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """F34: HTTP 200 with a header-only CSV is the catalogue's valid empty response (the real provider
    fails on the zero-row frame before its own empty check): no source_errors, static catalogue returned
    — on the network path *and* on a provider cache hit (no HTTP exchange then; the cached CSV is
    inspected). A 503 whose body still parses as a CSV is a failed request."""
    header_only = _ECONDB_CSV.splitlines()[0] + "\n"
    calls = {"n": 0}

    def handler(method: str, url: str):
        calls["n"] += 1
        return 200, None, header_only, ""

    _stub_aiohttp(monkeypatch, handler)
    static = {"GDP", "GDP_YOY", "CPI", "CPI_YOY", "PPI", "PMI"}
    # A provider cache hit still goes through ``ClientSession._request`` (the stored body is replayed),
    # so the same evidence-based verdict applies; with the transport stubbed both call styles must agree.
    for use_cache in (False, True):
        result = api.fetch("economy.available-indicators", use_cache=use_cache)
        assert {r.symbol for r in result.records} == static and "source_errors" not in result.metadata
    # Single-line HTML (not a CSV with a header) and a 503 with a parseable CSV are failures.
    _stub_aiohttp(monkeypatch, lambda method, url: (200, None, "<html>oops</html>", ""))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert "source_errors" in result.metadata and result.metadata["source_errors"][0]["source"] == "econdb"
    _stub_aiohttp(monkeypatch, lambda method, url: (503, None, _ECONDB_CSV, "Service Unavailable"))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert "RGDPUS" not in {r.symbol for r in result.records}
    assert result.metadata["source_errors"][0]["source"] == "econdb"


async def test_available_indicators_econdb_503_is_the_documented_empty_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plan §3 known boundary: an upstream 503 that the provider reports as EmptyDataError is an empty success."""
    _stub_aiohttp(monkeypatch, lambda method, url: (503, None, "", "Service Unavailable"))
    result = api.fetch("economy.available-indicators", use_cache=False)
    assert {r.symbol for r in result.records} == {"GDP", "GDP_YOY", "CPI", "CPI_YOY", "PPI", "PMI"}
    assert "econdb" not in {r.source for r in result.records}
    assert "source_errors" not in result.metadata
    assert any("EmptyDataError" in note for note in api.describe("economy.indicators")["notes"])


# --------------------------------------------------------------------------- #
# Direct Fetcher contracts
# --------------------------------------------------------------------------- #


async def test_china_fetchers_skip_disabled_akshare_source_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disabled AKShare source is skipped (nothing requested, nothing recorded) even when the registry returns it."""
    import openbb_finance.models._routed as r

    class _DisabledAkshare:
        name = "akshare"
        enabled = False

        def __getattr__(self, item):
            raise AssertionError(f"disabled source must not be called: {item}")

    class _Reg:
        def get(self, name):
            return _DisabledAkshare() if name == "akshare" else None

        def ordered_by_names(self, names):
            return []

    monkeypatch.setattr(r, "build_default_registry", lambda: _Reg())
    for name, params in (
        ("economy.indicators", {"symbol": "GDP", "country": "china"}),
        ("economy.cpi", {"country": "china"}),
        ("economy.gdp.nominal", {"country": "china"}),
    ):
        result = api.fetch(name, **params)
        assert result.records == [] and "source_errors" not in result.metadata


async def test_china_fetchers_without_akshare_return_empty(akshare_registry) -> None:
    akshare_registry.enabled = False
    monkey_registry = MockRegistry(None)
    import openbb_finance.models._routed as r

    original = r.build_default_registry
    r.build_default_registry = lambda: monkey_registry
    try:
        for name, params in (
            ("economy.indicators", {"symbol": "GDP", "country": "china"}),
            ("economy.cpi", {"country": "china"}),
            ("economy.gdp.nominal", {"country": "china"}),
        ):
            assert api.fetch(name, **params).records == []
    finally:
        r.build_default_registry = original


async def test_cpi_transform_data_accepts_standard_shape() -> None:
    query = FinanceConsumerPriceIndexFetcher.transform_query({"country": "china"})
    result = FinanceConsumerPriceIndexFetcher.transform_data(
        query, {"rows": [{"date": "2024-01-01", "country": "china", "value": 1.0}], "source": "akshare"}
    )
    assert result.result[0].date.isoformat() == "2024-01-01"


def test_fetchers_registered() -> None:
    assert api.describe("economy.cpi")["name"] == "economy.cpi"
    assert FinanceEconomicIndicatorsFetcher.__name__ == "FinanceEconomicIndicatorsFetcher"
    assert FinanceGdpNominalFetcher.__name__ == "FinanceGdpNominalFetcher"
    assert FinanceAvailableIndicatorsFetcher.__name__ == "FinanceAvailableIndicatorsFetcher"


# --------------------------------------------------------------------------- #
# ConvexValue FMP single series (source=auto whitelist / source=convexvalue)
# --------------------------------------------------------------------------- #


async def test_fmp_exclusive_mortgage_series_routes_to_cv_with_365_day_lookback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC4: the mortgage series is served by CV under source=auto; a lone end_date looks back 365 days in
    <=360-day segments, rows are de-duplicated across the year boundary and zeros are kept."""
    from openbb_finance.sources import convexvalue as cv

    calls: list[dict] = []

    async def fake_fmp(endpoint, **params):
        calls.append(params)
        if "from" in params:
            return [{"date": "2026-02-26", "name": "30YearFixedRateMortgageAverage", "value": 5.98}]
        return [{"date": "2026-11-25", "name": "30YearFixedRateMortgageAverage", "value": 0}]

    monkeypatch.setattr(cv, "fetch_fmp", fake_fmp)
    result = await api.afetch(
        "economy.indicators", symbol="30YearFixedRateMortgageAverage", country="US", end_date="2026-02-26"
    )
    assert len(result.records) == 1 and result.records[0].value == 5.98 and result.records[0].source == "convexvalue"
    assert result.records[0].country == "US" and result.records[0].symbol == "30YearFixedRateMortgageAverage"
    assert calls[0]["from"] == "2025-02-27" and calls[0]["to"] == "2026-02-21"  # first segment: 360 closed days
    assert calls[1] == {"name": "30YearFixedRateMortgageAverage", "from": "2026-02-22", "to": "2026-02-26"}  # 5 days
    assert len(calls) == 2  # two segments were requested; "segments" itself is gone from the metadata
    # Both segments answered: no gap. A ``coverage`` entry may still be present for *notes* (e.g. a
    # monthly series has fewer observations than the segment's day count) — its status is complete.
    for entry in result.metadata.get("coverage", []):
        assert entry["status"] == "complete" and not entry.get("gaps"), entry
    calls.clear()
    result = api.fetch("economy.indicators", symbol="30YearFixedRateMortgageAverage")
    assert calls == [{"name": "30YearFixedRateMortgageAverage"}] and result.records[0].value == 0


async def test_source_convexvalue_is_explicit_and_refuses_econdb_only_input() -> None:
    for bad in (
        {"symbol": "main", "source": "convexvalue"},
        {"symbol": "GDP,CPI", "source": "convexvalue"},
        {"symbol": "GDP", "country": "DE", "source": "convexvalue"},
        {"symbol": "GDP", "transform": "toya", "source": "convexvalue"},
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch("economy.indicators", **bad)
    described = api.describe("economy.indicators")
    assert "source" in {p["name"] for p in described["params"]}
