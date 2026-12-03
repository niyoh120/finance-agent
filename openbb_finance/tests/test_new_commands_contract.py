"""Plan AC4/AC5: every new command agrees across ``fetch`` / ``afetch`` / CLI / ``batch --queries``; the budget,
fatal answers and snapshot paging behave as specified.

The scripted CV transport answers each endpoint with one fixed row set, so the four entry points must
produce identical records and metadata. The ``fetch_fmp`` stub is placed on ``cv.fetch_fmp`` (the only
CV call site of every new command).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from openbb_finance.sources import convexvalue as cv

from openbb_finance import QueryError, api

pytestmark = pytest.mark.anyio

#: (command, params) of every new command plus the extended branches, with a one-row scripted answer.
NEW_COMMANDS: list[tuple[str, dict[str, Any], str, list[dict[str, Any]]]] = [
    (
        "equity.fundamental.metrics",
        {"symbol": "AAPL", "period": "ttm"},
        "key-metrics-ttm",
        [{"symbol": "AAPL", "evToEBITDATTM": 30.4}],
    ),
    (
        "equity.fundamental.income-growth",
        {"symbol": "AAPL"},
        "income-statement-growth",
        [{"symbol": "AAPL", "date": "2026-09-26", "period": "FY", "calendarYear": 2026, "growthEPS": 0.2}],
    ),
    (
        "equity.fundamental.balance-growth",
        {"symbol": "AAPL"},
        "balance-sheet-statement-growth",
        [{"symbol": "AAPL", "date": "2026-09-26", "period": "FY", "calendarYear": 2026, "growthTotalAssets": 0.07}],
    ),
    (
        "equity.fundamental.cash-growth",
        {"symbol": "AAPL"},
        "cash-flow-statement-growth",
        [{"symbol": "AAPL", "date": "2026-09-26", "period": "FY", "calendarYear": 2026, "growthNetIncome": 0.1}],
    ),
    (
        "equity.fundamental.reported",
        {"symbol": "AAPL", "statement_type": "income"},
        "income-statement-as-reported",
        [{"symbol": "AAPL", "date": "2026-09-26", "fiscalYear": 2026, "period": "FY", "data": {"revenues": 0}}],
    ),
    (
        "equity.fundamental.revenue-geographic",
        {"symbol": "AAPL"},
        "revenue-geographic-segmentation",
        [{"symbol": "AAPL", "date": "2026-09-26", "fiscalYear": 2026, "period": "FY", "data": {"USSegment": 1}}],
    ),
    (
        "equity.fundamental.revenue-segment",
        {"symbol": "AAPL"},
        "revenue-product-segmentation",
        [{"symbol": "AAPL", "date": "2026-09-26", "fiscalYear": 2026, "period": "FY", "data": {"iPhone": 1}}],
    ),
    (
        "equity.fundamental.historical-eps",
        {"symbol": "AAPL"},
        "earnings",
        [{"symbol": "AAPL", "date": "2026-07-31", "epsActual": 1.6, "revenueActual": 1}],
    ),
    (
        "equity.fundamental.transcript",
        {"symbol": "AAPL", "year": 2026, "quarter": 3},
        "earning-call-transcript",
        [{"symbol": "AAPL", "year": 2026, "period": "Q3", "date": "2026-07-30", "content": "x"}],
    ),
    (
        "equity.profile",
        {"symbol": "AAPL"},
        "profile",
        [{"symbol": "AAPL", "companyName": "Apple Inc.", "exchange": "NASDAQ", "range": "1-2"}],
    ),
    ("equity.peers", {"symbol": "AAPL"}, "stock-peers", [{"symbol": "MSFT", "companyName": "Microsoft", "mktCap": 1}]),
    ("equity.executives", {"symbol": "AAPL"}, "key-executives", [{"title": "CEO", "name": "T", "symbol": "AAPL"}]),
    (
        "equity.compensation",
        {"symbol": "AAPL"},
        "governance-executive-compensation",
        [{"symbol": "AAPL", "nameAndPosition": "T - CEO", "year": 2025, "filingDate": "2025-11-01"}],
    ),
    (
        "equity.employees",
        {"symbol": "AAPL"},
        "historical-employee-count",
        [{"symbol": "AAPL", "periodOfReport": "2026-09-26", "employeeCount": 1, "formType": "10-K"}],
    ),
    (
        "equity.market-cap",
        {"symbol": "AAPL"},
        "market-capitalization",
        [{"symbol": "AAPL", "date": "2026-11-27", "marketCap": 1}],
    ),
    ("equity.share-statistics", {"symbol": "AAPL"}, "shares-float", [{"symbol": "AAPL", "freeFloat": 1.0}]),
    (
        "equity.lookup",
        {"cik": "0000320193"},
        "search-cik",
        [{"cik": "0000320193", "companyName": "Apple Inc.", "exchange": "NASDAQ", "symbol": "AAPL"}],
    ),
    (
        "equity.ownership.institutional",
        {"symbol": "AAPL", "year": 2026, "quarter": 3},
        "institutional-ownership/symbol-positions-summary",
        [{"cik": "1", "date": "2026-09-30", "investorsHolding": 1, "ownershipPercent": 50.0}],
    ),
    (
        "equity.ownership.holders",
        {"symbol": "AAPL", "year": 2026, "quarter": 3},
        "institutional-ownership/extract-analytics/holder",
        [{"cik": "1", "date": "2026-09-30", "symbol": "AAPL", "sharesNumber": 1, "weightPercentage": 1.0}],
    ),
    (
        "equity.ownership.form-13f",
        {"cik": "1", "year": 2026, "quarter": 3},
        "institutional-ownership/extract",
        [{"cik": "1", "date": "2026-09-30", "nameOfIssuer": "X", "shares": 1, "value": 1, "sharesType": "SH"}],
    ),
    (
        "equity.ownership.filings",
        {"cik": "1", "dates": True, "year": 2026, "quarter": 3},
        "institutional-ownership/dates",
        [{"date": "2026-09-30", "year": 2026, "quarter": 3}],
    ),
    (
        "etf.info",
        {"symbol": "SPY"},
        "etf/info",
        [{"symbol": "SPY", "name": "SPY", "etfCompany": "SS", "assetsUnderManagement": 1}],
    ),
    ("etf.countries", {"symbol": "SPY"}, "etf/country-weightings", [{"country": "US", "weightPercentage": "99%"}]),
    (
        "etf.equity-exposure",
        {"symbol": "AAPL"},
        "etf/asset-exposure",
        [{"asset": "AAPL", "symbol": "SPY", "weightPercentage": 1.0}],
    ),
    (
        "etf.nport-disclosure",
        {"symbol": "SPY", "year": 2026, "quarter": 3},
        "funds/disclosure",
        [{"cik": "1", "date": "2026-09-30", "pctVal": 0.1, "name": "X"}],
    ),
    ("index.constituents", {}, "sp500-constituent", [{"symbol": "AAPL", "name": "Apple Inc."}]),
    (
        "economy.treasury-rates",
        {"start_date": "2026-11-01", "end_date": "2026-11-30"},
        "treasury-rates",
        [{"date": "2026-11-27", "month1": 4.27, "year10": 4.94}],
    ),
    (
        "economy.yield-curve",
        {"date": "2026-11-27"},
        "treasury-rates",
        [{"date": "2026-11-27", "month1": 4.27, "year10": 4.94}],
    ),
    (
        "economy.risk-premium",
        {},
        "market-risk-premium",
        [
            {
                "country": "United States",
                "continent": "North America",
                "totalEquityRiskPremium": 4.6,
                "countryRiskPremium": 0.0,
            }
        ],
    ),
]


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch):
    answers: dict[str, list[dict[str, Any]]] = {}
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_fetch_fmp(endpoint: str, **params: Any) -> Any:
        calls.append((endpoint, params))
        if endpoint in answers:
            return answers[endpoint] if not params.get("page") else []
        return []

    monkeypatch.setattr(cv, "fetch_fmp", fake_fetch_fmp)
    return answers, calls


@pytest.mark.parametrize(("name", "params", "endpoint", "rows"), NEW_COMMANDS)
async def test_new_commands_agree_across_library_async_cli_and_batch(
    scripted, capsys, name, params, endpoint, rows
) -> None:
    answers, calls = scripted
    answers[endpoint] = rows
    pytest.importorskip("openbb_agent_cli")
    from openbb_agent_cli.batch import run_batch_queries
    from openbb_agent_cli.cli import main

    lib = api.fetch(name, **params)
    lib_async = await api.afetch(name, **params)
    assert lib.to_dicts() == lib_async.to_dicts() and lib.metadata == lib_async.metadata
    cli_args = [name]
    for key, value in params.items():
        flag = "--" + key.replace("_", "-")
        if isinstance(value, bool):
            cli_args.append(flag if value else f"--no-{flag[2:]}")
        else:
            cli_args.extend([flag, str(value)])
    with pytest.raises(SystemExit) as exc:
        main(cli_args)
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"] == lib.to_dicts(), name
    assert payload["_meta"] == lib.metadata or {k: v for k, v in payload["_meta"].items()} == lib.metadata
    batch = run_batch_queries([{"name": "q", "command": name, "params": params}])
    assert batch["results"]["q"]["results"] == lib.to_dicts(), name
    assert endpoint in {c[0] for c in calls}
    # describe lists every parameter with its description and the fields (no Annotated leakage).
    described = api.describe(name)
    assert all(p["description"] for p in described["params"]) and all(
        "typing." not in p["type"] for p in described["params"]
    )
    assert all("typing." not in f["type"] for f in described["fields"])


async def test_describe_expands_annotated_types() -> None:
    """AC4: ``Annotated`` fields (e.g. ``ForceInt``-style) render as their inner type, never ``Annotated[...]``."""
    for entry in api.list_commands():
        described = api.describe(entry["name"])
        for item in [*described["params"], *described["fields"]]:
            assert "Annotated" not in item["type"] and "typing." not in item["type"], (entry["name"], item)


async def test_empty_answer_is_an_empty_success_with_schema_everywhere(scripted, capsys) -> None:
    answers, _ = scripted
    answers["stock-peers"] = []
    lib = api.fetch("equity.peers", symbol="AAPL")
    assert lib.records == [] and "source_errors" not in lib.metadata
    pytest.importorskip("openbb_agent_cli")
    from openbb_agent_cli.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["equity.peers", "--symbol", "AAPL"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"] == [] and "symbol" in payload["_schema"] and payload["_meta"]["returned"] == 0


async def test_fatal_answer_stops_the_source_and_single_source_failure_is_query_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbb_finance.sources.base import SourceHttpError

    calls: list[str] = []

    async def fake(endpoint: str, **params: Any) -> Any:
        calls.append(endpoint)
        raise SourceHttpError(f"ConvexValue {endpoint} returned HTTP 401", status_code=401)

    monkeypatch.setattr(cv, "fetch_fmp", fake)
    with pytest.raises(QueryError) as exc:
        api.fetch("equity.ownership.holders", symbol="AAPL", year=2026, quarter=3)
    assert exc.value.detail.source == "convexvalue"
    assert calls == ["institutional-ownership/extract-analytics/holder"]  # one dispatch: 401 is never retried
    with pytest.raises(QueryError):
        api.fetch("equity.filings", symbol="AAPL", from_date="2026-01-01", to_date="2026-12-31")
    assert len(calls) == 2


async def test_budget_exhaustion_keeps_rows_read_and_marks_total_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: a chain cut by the request budget keeps the rows read, ``total=None``, and the cause is visible;
    a chain that merely finished on its last allowed request is complete."""
    from openbb_finance.models import _fmp_paging as paging

    async def fake(endpoint: str, **params: Any) -> Any:
        page = int(params.get("page") or 0)
        if page >= 3:
            raise paging.RequestBudgetSpent("request budget exhausted")
        return [
            {
                "acceptedDate": f"2026-01-{page + 1:02d} {10 + i % 10:02d}:{i % 60:02d}:{i % 60:02d}",
                "filingDate": "2026-01-01 00:00:00",
                "link": f"l{page}-{i}",
                "finalLink": f"f{page}-{i}",
                "formType": "8-K",
            }
            for i in range(100)
        ]

    monkeypatch.setattr(cv, "fetch_fmp", fake)
    result = api.fetch(
        "equity.filings", symbol="AAPL", from_date="2026-01-01", to_date="2026-01-31", limit=1000, sort_by="symbol"
    )
    assert len(result.records) == 300
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
    assert result.metadata["coverage"][0]["status"] == "partial"
    assert any("budget" in g["message"] for g in result.metadata["coverage"][0]["gaps"])


async def test_fixed_snapshot_adjacent_pages_concatenate_to_the_full_sort(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: adjacent pages of a fixed whole-snapshot endpoint concatenate to the complete sorted result."""
    rows = [{"symbol": f"S{i:05d}", "name": f"C{i}"} for i in range(2500)]
    monkeypatch.setattr(cv, "fetch_fmp", lambda endpoint, **p: rows if endpoint == "stock-list" else [])
    import openbb_finance.models._routed as routed
    from test_news_feeds import Reg
    from test_search_directory import CVSource

    monkeypatch.setattr(routed, "build_default_registry", lambda: Reg(CVSource(directory=rows)))
    pages = [api.fetch("equity.search", query="", mode="directory", limit=1000, offset=o) for o in (0, 1000, 2000)]
    assert [len(p.records) for p in pages] == [1000, 1000, 500]
    assert [r.symbol for p in pages for r in p.records] == sorted(r["symbol"] for r in rows)
    assert [p.metadata["page"]["has_more"] for p in pages] == [True, True, False]
    # Adjacent pages never overlap and never leave a gap.
    assert (
        pages[0].records[-1].symbol
        < pages[1].records[0].symbol
        < pages[1].records[-1].symbol
        < pages[2].records[0].symbol
    )


async def test_filings_adjacent_offsets_stable_across_upstream_page_orders(scripted) -> None:
    """F162 regression: rows differing only in the report link (finalLink) sort apart — the same
    offset returns the same record under either upstream page order, and adjacent offsets return
    different records (no repeat, no hole)."""
    answers, _ = scripted
    base = {
        "cik": "0001067983",
        "name": "Example manager",
        "date": "2025-06-30",
        "filingDate": "2025-07-20",
        "acceptedDate": "2025-07-20T12:00:00Z",
        "link": "https://example.test/13f-index.htm",
    }
    with_report = base | {"finalLink": "https://example.test/13f-report.xml"}
    answers["institutional-ownership/latest"] = [base, with_report]
    first = await api.afetch("equity.ownership.filings", cik="0001067983", limit=1, offset=0)
    answers["institutional-ownership/latest"] = [with_report, base]
    same_first = await api.afetch("equity.ownership.filings", cik="0001067983", limit=1, offset=0)
    answers["institutional-ownership/latest"] = [with_report, base]
    second = await api.afetch("equity.ownership.filings", cik="0001067983", limit=1, offset=1)
    assert first.to_dicts() == same_first.to_dicts()  # one fixed record per offset, either order
    assert first.records[0].report_url == "https://example.test/13f-report.xml"
    assert second.records[0].report_url is None  # the adjacent offset is the OTHER record
    assert first.to_dicts() != second.to_dicts()


async def test_form13f_tie_break_is_independent_of_upstream_page_order(scripted) -> None:
    """F170 regression: records with an equal primary sort value (``value``) order by their whole
    public content, so the offset slices are identical under either upstream page order."""
    answers, _ = scripted
    line = {
        "cik": "0001067983",
        "date": "2025-06-30",
        "nameOfIssuer": "APPLE INC",
        "securityCusip": "037833100",
        "value": 1000,
        "shares": 10,
    }
    om1, om2 = line | {"otherManager": "1"}, line | {"otherManager": "2"}
    seen = []
    for pages in ([om1, om2], [om2, om1]):
        answers["institutional-ownership/extract"] = pages
        result = await api.afetch(
            "equity.ownership.form-13f",
            cik="0001067983",
            year=2025,
            quarter=2,
            sort_by="value",
            sort_dir="desc",
            limit=1,
            offset=0,
        )
        seen.append(result.to_dicts())
    assert seen[0] == seen[1]  # the same offset returns the same record under either page order
    assert seen[0][0]["otherManager"] == "1"  # the deterministic tie-break, not arrival order


async def test_tie_keys_ignore_nested_json_key_order(scripted) -> None:
    """F172 regression: the canonical key serializes nested extension objects with recursively
    sorted keys, so swapping the KEY ORDER inside a record's JSON changes no slice."""
    answers, _ = scripted
    filing_a = {
        "cik": "0001067983",
        "name": "Example manager",
        "date": "2025-06-30",
        "filingDate": "2025-07-20",
        "acceptedDate": "2025-07-20T12:00:00Z",
        "formType": "13F-HR",
        "link": "https://example.test/index.htm",
        "extraDetails": {"a": 1, "z": 9},
    }
    filing_b = {
        "cik": "0001067983",
        "name": "Example manager",
        "date": "2025-06-30",
        "filingDate": "2025-07-20",
        "acceptedDate": "2025-07-20T12:00:00Z",
        "formType": "13F-HR",
        "link": "https://example.test/index.htm",
        "extraDetails": {"z": 0, "a": 2},  # same shape, values differ, key order swapped
    }
    # the defect's trigger: the SAME records re-printed with each nested object's keys swapped
    swapped_a = filing_a | {"extraDetails": dict(reversed(list(filing_a["extraDetails"].items())))}
    swapped_b = filing_b | {"extraDetails": dict(reversed(list(filing_b["extraDetails"].items())))}
    seen = []
    for pages in ([filing_a, filing_b], [swapped_b, swapped_a]):
        answers["institutional-ownership/latest"] = pages
        result = await api.afetch("equity.ownership.filings", cik="0001067983", limit=200, offset=0)
        seen.append([r.report_url for r in result.records])
    assert seen[0] == seen[1] and len(seen[0]) == 2  # one fixed order under both key orders
    answers["institutional-ownership/latest"] = [swapped_b, swapped_a]
    off0 = await api.afetch("equity.ownership.filings", cik="0001067983", limit=1, offset=0)
    off1 = await api.afetch("equity.ownership.filings", cik="0001067983", limit=1, offset=1)
    stitched = off0.to_dicts() + off1.to_dicts()
    answers["institutional-ownership/latest"] = [swapped_b, swapped_a]
    whole = await api.afetch("equity.ownership.filings", cik="0001067983", limit=200, offset=0)
    assert stitched == whole.to_dicts()  # adjacent offsets concatenate to the complete sort
    assert off0.to_dicts() != off1.to_dicts()  # the two offsets return different records
    holding = {
        "cik": "0001067983",
        "date": "2025-06-30",
        "nameOfIssuer": "APPLE INC",
        "securityCusip": "037833100",
        "value": 1000,
        "shares": 10,
    }
    om_a = holding | {"otherManager": "1", "extraDetails": {"a": 1, "z": 9}}
    om_b = holding | {"otherManager": "2", "extraDetails": {"z": 0, "a": 2}}
    swapped_a = om_a | {"extraDetails": {"z": 9, "a": 1}}  # key order flipped inside the object
    swapped_b = om_b | {"extraDetails": {"a": 2, "z": 0}}
    seen = []
    for pages in ([om_a, om_b], [swapped_b, swapped_a]):
        answers["institutional-ownership/extract"] = pages
        result = api.fetch("equity.ownership.form-13f", cik="0001067983", year=2025, quarter=2)
        seen.append([d["otherManager"] for d in result.to_dicts()])
    assert seen[0] == seen[1] == ["1", "2"]  # canonical key order, never the arrival spelling


async def test_filings_tie_break_is_independent_of_upstream_page_order(scripted) -> None:
    """F162 regression (model-accepted spellings): rows differing only in ``reportUrl`` (an
    alias the hand-written primary keys never see) sort deterministically — the same offset
    returns the same record under either upstream page order."""
    answers, _ = scripted
    base = {
        "cik": "0001067983",
        "name": "Example manager",
        "date": "2025-06-30",
        "filingDate": "2025-07-20",
        "acceptedDate": "2025-07-20T12:00:00Z",
        "formType": "13F-HR",
        "link": "https://example.test/index.htm",
    }
    rows = [base | {"reportUrl": u} for u in ("https://example.test/a.xml", "https://example.test/b.xml")]
    seen = []
    for pages in (rows, rows[::-1]):
        answers["institutional-ownership/latest"] = pages
        result = await api.afetch("equity.ownership.filings", cik="0001067983", limit=200, offset=0)
        seen.append([r.report_url for r in result.records])
    # both rows survive, in one page-order-independent fixed order
    assert seen[0] == seen[1] and len(seen[0]) == 2 and all(seen[0])


async def test_form13f_positions_differing_only_in_public_fields_stay_distinct(scripted) -> None:
    """F169 regression: rows differing in an alias-spelled voting split or the otherManager
    extension are distinct records (validated WHOLE record is the dedup key), in either order."""
    answers, _ = scripted
    line = {
        "cik": "0001067983",
        "date": "2025-06-30",
        "nameOfIssuer": "APPLE INC",
        "securityCusip": "037833100",
        "value": 1000,
        "shares": 10,
    }
    sole = line | {"votingAuthoritySole": 10, "votingAuthorityShared": 0}
    shared = line | {"votingAuthoritySole": 0, "votingAuthorityShared": 10}
    for pages in ([sole, shared], [shared, sole]):
        answers["institutional-ownership/extract"] = pages
        result = api.fetch("equity.ownership.form-13f", cik="0001067983", year=2025, quarter=2)
        splits = sorted((r.voting_authority_sole, r.voting_authority_shared) for r in result.records)
        assert splits == [(0, 10), (10, 0)]  # both rows survive, either page order
        assert result.metadata["page"]["total"] == 2
    om1, om2 = line | {"otherManager": "1"}, line | {"otherManager": "2"}
    for pages in ([om1, om2], [om2, om1]):
        answers["institutional-ownership/extract"] = pages
        result = api.fetch("equity.ownership.form-13f", cik="0001067983", year=2025, quarter=2)
        assert sorted(d["otherManager"] for d in result.to_dicts()) == ["1", "2"]


async def test_form13f_identical_positions_from_distinct_filings_stay_whole(scripted) -> None:
    """F167 regression: two filings printing the SAME position line are two records, each carrying
    ONLY its own filing context (dates/links) — a record's fields never mix with a sibling's, in
    either page order (pass-through semantics)."""
    answers, _ = scripted
    line = {
        "cik": "0001067983",
        "name": "HOLDING CO",
        "nameOfIssuer": "APPLE INC",
        "securityCusip": "037833100",
        "value": 1000,
        "shares": 10,
        "date": "2025-06-30",
        "investmentDiscretion": "SOLE",
    }
    filing_a = line | {"filingDate": "2025-07-20", "link": "https://sec.gov/a-idx.htm"}
    filing_b = line | {
        "filingDate": "2025-07-21",
        "link": "https://sec.gov/b-idx.htm",
        "finalLink": "https://sec.gov/b-doc.xml",
    }
    for pages in ([filing_a, filing_b], [filing_b, filing_a]):
        answers["institutional-ownership/extract"] = pages
        result = api.fetch("equity.ownership.form-13f", cik="0001067983", year=2025, quarter=2, limit=200, offset=0)
        assert len(result.records) == 2
        by_date = {str(r.filing_date)[:10]: r for r in result.records}
        assert set(by_date) == {"2025-07-20", "2025-07-21"}
        assert by_date["2025-07-20"].filing_url == "https://sec.gov/a-idx.htm"
        assert by_date["2025-07-20"].document_url is None  # the record keeps ITS OWN row's links
        assert by_date["2025-07-21"].filing_url == "https://sec.gov/b-idx.htm"
        assert by_date["2025-07-21"].document_url == "https://sec.gov/b-doc.xml"
