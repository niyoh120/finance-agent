"""Economic calendar: routing, union, country filter, source selection and coverage.

Offline: sources are fakes with the adapter contract the Fetcher calls.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import openbb_finance.models._routed as routed
import pytest
from openbb_finance.config import SourceConfig
from openbb_finance.models.economic_calendar import (
    resolve_calendar_window,
)
from openbb_finance.sources.base import SourceHttpError
from openbb_finance.sources.futunn import NATION_BY_REGION, FutunnSource

from openbb_finance import ParameterValidationError, QueryError, api


def ev(day: date, *, source: str, country: str = "US", event: str = "CPI YoY", hour: int = 12) -> dict:
    moment = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=hour)
    return {
        "date": moment,
        "country": country,
        "category": None,
        "event": event,
        "importance": "High",
        "source": source,
        "currency": "USD",
        "unit": "%",
        "consensus": 0.0,
        "previous": None,
        "revised": None,
        "actual": None,
    }


class FakeCV:
    """ConvexValue calendar: one row per day of each requested segment, optional failing segment."""

    name = "convexvalue"
    enabled = True

    def __init__(self, *, fail_segment: tuple[date, date] | None = None, status: int = 429, rows_for=None) -> None:
        self.fail_segment = fail_segment
        self.status = status
        self.rows_for = rows_for or (
            lambda start, end: [
                ev(start + timedelta(days=i), source="convexvalue") for i in range((end - start).days + 1)
            ]
        )
        self.calls: list[tuple[date, date, int]] = []

    async def fetch_economic_calendar_page(self, *, start: date, end: date, page: int, country=None):
        self.calls.append((start, end, page))
        if self.fail_segment and (start, end) == self.fail_segment:
            raise SourceHttpError(f"HTTP {self.status}", status_code=self.status)
        return self.rows_for(start, end) if page == 0 else []


class FakeFutu(FutunnSource):
    """Futu calendar through the real adapter: only the HTTP page is replaced.

    Rows are given as library rows (``ev(...)``) and wrapped back into the raw
    ``itemData`` shape the live endpoint returns. ``nation[]`` is honoured
    like the live endpoint (a region chain sees only its own region);
    ``combined_drops`` removes regions from the *combined* chain, which the
    live endpoint has been seen to do, so the per-region check has to add
    them back.
    """

    def __init__(
        self,
        rows: list[dict] | None = None,
        *,
        error: Exception | None = None,
        fail_page: int | None = None,
        combined_drops: set[str] | None = None,
        region_error: dict[str, Exception] | None = None,
        region_fail_pages: dict[str, int] | None = None,
    ) -> None:
        super().__init__(SourceConfig(name="futunn", enabled=True))
        self.rows = rows if rows is not None else []
        self.error = error
        self.fail_page = fail_page
        self.combined_drops = combined_drops or set()
        self.region_error = region_error or {}
        self.region_fail_pages = region_fail_pages or {}
        self.pages = 0
        self.chains: list[list[str]] = []  # nation codes requested per chain

    @staticmethod
    def _raw(rows: list[dict]) -> dict:
        """Library rows -> the live payload's ``data.list`` (grouped by UTC date; date-only rows have no timestamp)."""
        labels = {"US": "美國", "CN": "中國", "HK": "中國香港", "TW": "中國臺灣", "GB": "英國", "EU": "EU"}
        groups: dict[str, list[dict]] = {}
        for row in rows:
            moment = row["date"]
            day = moment if not hasattr(moment, "timestamp") else moment.date()
            data = {
                "articleId": f"{row['source']}:{row['event']}:{id(row) % 100000}",
                "title": row["event"],
                "star": 3,
                "country": labels.get(row.get("country"), row.get("country")),
            }
            if hasattr(moment, "timestamp"):
                data["timestamp"] = str(int(moment.timestamp()))
            groups.setdefault(day.strftime("%Y/%m/%d"), []).append({"itemType": 1004, "itemData": data})
        return groups

    def _rows_for(self, params) -> list[dict]:
        nations = [v for k, v in params if k == "nation[]"]
        if len(nations) == 1:
            code = nations[0]
            return [r for r in self.rows if NATION_BY_REGION.get(r.get("country")) == code]
        return [r for r in self.rows if r.get("country") not in self.combined_drops]

    async def calendar_page(self, params, seq_mark):
        self.pages += 1
        nations = [v for k, v in params if k == "nation[]"]
        if not self.chains or self.chains[-1] != nations:
            self.chains.append(nations)
            self.pages_in_chain = 0
        self.pages_in_chain = getattr(self, "pages_in_chain", 0) + 1
        region = nations[0] if len(nations) == 1 else None
        rows = self._rows_for(params)
        if self.error is not None or (self.fail_page is not None and self.pages_in_chain > self.fail_page):
            raise self.error or RuntimeError("HTTP 503")
        if region is not None and region in self.region_error and self.pages_in_chain > 1:
            raise self.region_error[region]
        if (
            region is not None
            and region in self.region_fail_pages
            and self.pages_in_chain > self.region_fail_pages[region]
        ):
            raise self.region_error.get(region, RuntimeError("HTTP 503"))
        has_more = (self.fail_page is not None and self.pages_in_chain <= self.fail_page) or (
            region is not None
            and region in self.region_fail_pages
            and self.pages_in_chain <= self.region_fail_pages[region]
        )
        return {
            "list": self._raw(rows),
            "seqMark": "next" if has_more else "",
            "hasMore": 1 if has_more else 0,
            "total": str(len(rows)),
        }


class Reg:
    def __init__(self, *sources: object) -> None:
        self.sources = {s.name: s for s in sources}  # type: ignore[attr-defined]

    def ordered_by_names(self, names: list[str]) -> list:
        return [self.sources[n] for n in names if n in self.sources]

    def get(self, name: str):
        return self.sources.get(name)


def use(monkeypatch: pytest.MonkeyPatch, *sources: object) -> None:
    monkeypatch.setattr(routed, "build_default_registry", lambda: Reg(*sources))


def test_calendar_defaults_to_utc_today_and_rejects_reversed_window():
    assert resolve_calendar_window(None, None, today=date(2026, 6, 30)) == (date(2026, 6, 30), date(2026, 6, 30))
    assert resolve_calendar_window(None, date(2026, 6, 10)) == (date(2026, 6, 10), date(2026, 6, 10))
    assert resolve_calendar_window(date(2026, 6, 10), None) == (date(2026, 6, 10), date(2026, 6, 10))
    with pytest.raises(ParameterValidationError):
        api.fetch("economy.calendar", start_date="2026-06-10", end_date="2026-06-01")
    with pytest.raises(ParameterValidationError):
        api.fetch("economy.calendar", source="nope")


def test_calendar_single_source_requests_only_that_source(monkeypatch: pytest.MonkeyPatch) -> None:
    cv, futu = FakeCV(), FakeFutu([ev(date(2026, 6, 18), source="futunn", country="CN", event="中國CPI")])
    use(monkeypatch, cv, futu)
    only_cv = api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026-06-18", source="convexvalue")
    assert {r.source for r in only_cv.records} == {"convexvalue"} and futu.pages == 0
    assert [c[2] for c in cv.calls] == [0, 1]  # page 0 answered, page 1 empty = verified end
    only_futu = api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026-06-18", source="futunn")
    assert {r.source for r in only_futu.records} == {"futunn"} and len(cv.calls) == 2  # only the earlier call
    # The combined nation[]=0..11 chain plus one check chain per known region code (9 distinct codes).
    assert futu.pages == 1 + 12  # the combined chain + one check chain per nation code (all 12, data or not)
    assert futu.chains[0] == [str(c) for c in range(12)] and all(len(c) == 1 for c in futu.chains[1:])


def test_calendar_union_keeps_fmp_row_on_strong_match_and_both_on_translation_difference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 6, 18)
    cv = FakeCV(
        rows_for=lambda s, e: [
            ev(day, source="convexvalue", event="CPI YoY"),
            ev(day, source="convexvalue", event="Fed Chair Speech", hour=14),
        ]
    )
    futu = FakeFutu(
        [
            # same minute + region + indicator name -> duplicate of the FMP row
            ev(day, source="futunn", event="cpi y/y"),
            # translated title -> identity uncertain, both rows stay
            ev(day, source="futunn", country="CN", event="中國CPI年率", hour=13),
        ]
    )
    use(monkeypatch, cv, futu)

    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat())
    rows = result.to_dicts()
    assert [(r["event"], r["source"]) for r in rows] == [
        ("CPI YoY", "convexvalue"),
        ("中國CPI年率", "futunn"),
        ("Fed Chair Speech", "convexvalue"),
    ]
    assert rows[0]["_meta"]["duplicates"] == ["futunn"]
    # a real 0 is data, a pending release keeps null
    assert (
        rows[0]["consensus"] == 0.0
        and rows[0]["actual"] is None
        and rows[0]["currency"] == "USD"
        and rows[0]["unit"] == "%"
    )


def test_calendar_same_minute_two_indicators_and_date_only_rows_are_never_minute_matched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 6, 18)
    cv = FakeCV(
        rows_for=lambda s, e: [
            ev(day, source="convexvalue", event="CPI YoY"),
            ev(day, source="convexvalue", event="CPI MoM"),
        ]
    )
    futu = FakeFutu(
        [
            ev(day, source="futunn", event="CPI YoY"),
            {"date": day, "country": "US", "event": "CPI YoY", "source": "futunn"},
        ]
    )
    use(monkeypatch, cv, futu)

    rows = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    # futu's timed "CPI YoY" duplicates the FMP row; the date-only futu row never minute-matches.
    assert sorted((r["event"], r["source"], "T" in r["date"]) for r in rows) == [
        ("CPI MoM", "convexvalue", True),
        ("CPI YoY", "convexvalue", True),
        ("CPI YoY", "futunn", False),  # serialized date-only
    ]


def test_calendar_country_filters_on_real_region_for_both_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 18)
    cv = FakeCV(
        rows_for=lambda s, e: [
            ev(day, source="convexvalue", country="US"),
            ev(day, source="convexvalue", country="CN", event="Industrial Production YoY", hour=13),
        ]
    )
    futu = FakeFutu(
        [
            ev(day, source="futunn", country="CN", event="中國CPI"),
            ev(day, source="futunn", country="HK", event="香港CPI", hour=13),
        ]
    )
    use(monkeypatch, cv, futu)

    rows = api.fetch(
        "economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), country="china"
    ).to_dicts()
    assert {(r["country"], r["source"]) for r in rows} == {("CN", "convexvalue"), ("CN", "futunn")}
    assert futu.pages == 1 and futu.chains == [["1"]]  # one region: its own chain, no per-region check


def test_calendar_single_source_failure_is_query_error_but_union_keeps_healthy_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = FakeFutu(error=RuntimeError("futu down"))
    use(monkeypatch, FakeCV(), down)
    with pytest.raises(QueryError):
        api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026-06-18", source="futunn")

    result = (
        api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026--18")
        if False
        else api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026-06-18")
    )
    assert [r.source for r in result.records] == ["convexvalue"]
    assert [e["source"] for e in result.metadata["source_errors"]] == ["futunn"]
    assert result.metadata["coverage"][0]["status"] == "failed"


def test_calendar_explicit_unconfigured_source_is_query_error_and_auto_with_one_source_is_a_union(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 6, 18)
    futu = FakeFutu([ev(day, source="futunn", country="CN", event="中國CPI")])
    use(monkeypatch, futu)  # convexvalue not registered at all
    with pytest.raises(QueryError) as excinfo:
        api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="convexvalue")
    assert excinfo.value.detail.source == "convexvalue" and futu.pages == 0
    # auto with a single healthy source is a plain union success (no error, no coverage entry).
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat())
    assert [r.source for r in result.records] == ["futunn"] and result.metadata == {"page": result.metadata["page"]}


def test_calendar_futu_page_failure_keeps_the_pages_already_read(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 18)
    futu = FakeFutu([ev(day, source="futunn", country="US", event="CPI YoY")], fail_page=1)
    use(monkeypatch, futu)
    for source in ("futunn", "auto"):
        futu.pages = 0  # replay the same scenario for each route
        result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source=source)
        assert [r.source for r in result.records] == ["futunn"]
        coverage = result.metadata["coverage"][0]
        # Every chain (combined and per-region) loses its page 1: each is a real gap with its own scope.
        assert coverage["status"] == "partial" and coverage["gaps"][0]["scope"] == "2026-06-18/page 1"
        assert len(coverage["gaps"]) == 13 and all(g["scope"].endswith("page 1") for g in coverage["gaps"])
        assert [e["message"] for e in result.metadata["source_errors"]] == ["HTTP 503"] * 13


def test_calendar_futu_combined_chain_gap_filled_by_complete_region_chains_is_not_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The combined chain's failed page is a cause, not a missing event, when every region chain reads to its end."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="US", event="CPI YoY"),
        ev(day, source="futunn", country="CN", event="中國CPI", hour=13),
    ]

    class CombinedFails(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    page = await super().calendar_page(params, seq_mark)
                    return {**page, "hasMore": 1, "seqMark": "c2", "total": "2"}  # a second page follows...
                self.failed_pages = getattr(self, "failed_pages", 0) + 1
                raise RuntimeError("HTTP 503")  # ...and it fails
            return await super().calendar_page(params, seq_mark)

    futu = CombinedFails(rows)
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert futu.combined_pages == 2 and futu.failed_pages == 1  # the second page was really requested and failed
    assert {r.country for r in result.records} == {"US", "CN"}
    assert result.metadata == {"page": result.metadata["page"]}  # complete: the region chains covered the loss


def test_calendar_futu_combined_chain_missing_a_region_is_filled_by_the_region_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live behaviour seen by the reviewer: the combined nation[]=0..11 answer can omit a region."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="CN", event="中國CPI"),
        ev(day, source="futunn", country="US", event="CPI YoY", hour=13),
    ]
    futu = FakeFutu(rows, combined_drops={"US"})
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert {(r.country, r.event) for r in result.records} == {("CN", "中國CPI"), ("US", "CPI YoY")}
    assert result.metadata == {"page": result.metadata["page"]}


def test_calendar_unmapped_country_recovers_the_combined_chain_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """F15: an unmapped country triggers the per-code check, so the combined chain's page failure must be held
    as a recoverable cause — a fully successful check leaves no gap."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="BR", event="BCB rate decision")]

    class CombinedFails(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    page = await super().calendar_page(params, seq_mark)
                    return {**page, "hasMore": 1, "seqMark": "c2"}
                self.failed_pages = getattr(self, "failed_pages", 0) + 1
                raise RuntimeError("HTTP 503")
            return await super().calendar_page(params, seq_mark)

    futu = CombinedFails(rows)
    use(monkeypatch, futu)
    result = api.fetch(
        "economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), country="brazil", source="futunn"
    )
    assert futu.combined_pages == 2 and futu.failed_pages == 1  # the failure really happened, then was recovered
    assert [r.event for r in result.records] == ["BCB rate decision"]
    assert result.metadata == {"page": result.metadata["page"]}  # complete: the per-code chains covered it
    assert futu.chains[0] == [str(c) for c in range(12)]  # the combined chain, then the per-code checks


def test_calendar_futu_has_more_null_is_not_a_confirmed_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """F9: a ``null`` flag (or any value other than a boolean / 0 / 1) cannot confirm the end of the chain."""
    day = date(2026, 6, 18)

    class NullFlag(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            return {"list": self._raw(self.rows), "seqMark": "", "hasMore": None, "total": "1"}

    futu = NullFlag([ev(day, source="futunn", country="US", event="CPI YoY")])
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    assert "hasMore" in result.metadata["coverage"][0]["gaps"][0]["message"]


def test_calendar_futu_non_object_entries_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """F14: a ``null`` among valid events keeps the events and reports the dropped entry."""
    day = date(2026, 6, 18)
    valid = ev(day, source="futunn", country="US", event="CPI YoY")

    class WithNull(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            page = self._raw([valid])
            for items in page.values():
                items.append(None)
            return {"list": page, "seqMark": "", "hasMore": 0, "total": "2"}  # two raw entries

    use(monkeypatch, WithNull([]))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert ("2026-06-18/malformed rows", "1 non-event entries were dropped") in gaps  # the combined chain's own page
    # Every per-region chain saw the same null too (the fake appends it to each page); each is named.
    assert sum(scope.endswith("/malformed rows") for scope, _ in gaps) == 1 + 12


def test_calendar_object_cells_do_not_fail_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """F12: a provider cell that arrives as an object reads as missing instead of failing the whole result."""
    day = date(2026, 6, 18)

    class ObjectCells(FutunnSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            return {
                "list": {
                    "2026/06/18": [
                        {
                            "itemType": 1004,
                            "itemData": {
                                "articleId": "evt-1",
                                "title": {"nested": "oops"},
                                "country": ["美國"],
                                "star": 3,
                                "timestamp": "1781800000",
                                "actual": {"v": 1},
                            },
                        },
                        {
                            "itemType": 1004,
                            "itemData": {
                                "articleId": "evt-2",
                                "title": "real event",
                                "country": "美國",
                                "star": 3,
                                "timestamp": "1781800000",
                                "actual": 2,
                            },
                        },
                    ]
                },
                "seqMark": "",
                "hasMore": 0,
                "total": "2",
            }

    use(monkeypatch, ObjectCells())
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [(r.event, r.country, r.actual) for r in result.records] == [(None, None, None), ("real event", "US", 2)]


def test_calendar_futu_page_without_has_more_is_an_unconfirmed_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """F9: a page carrying a next cursor but no ``hasMore`` flag cannot be called the last page."""
    day = date(2026, 6, 18)

    class NoFlag(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            return {"list": self._raw(self.rows), "seqMark": "next", "total": "999"}

    futu = NoFlag([ev(day, source="futunn", country="US", event="CPI YoY")])
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]  # the rows read are kept
    coverage = result.metadata["coverage"][0]
    assert coverage["status"] == "partial" and "hasMore" in coverage["gaps"][0]["message"]


def test_calendar_futu_region_check_covers_every_nation_code_including_the_other_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live: ``nation=0`` answers EU / New Zealand / India / Spain...; a check limited to mapped region names
    would leave them silently uncovered when the combined chain omits them."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="EU", event="ECB rate decision"),
        ev(day, source="futunn", country="NZ", event="RBNZ rate decision", hour=13),
        ev(day, source="futunn", country="SG", event="MAS rate decision", hour=14),
        ev(day, source="futunn", country="KR", event="BoK rate decision", hour=15),
    ]
    futu = FakeFutu(rows, combined_drops={"EU", "NZ", "SG", "KR"})
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert {r.country for r in result.records} == {"EU", "NZ", "SG", "KR"}
    assert futu.chains[1:] == [[c] for c in ("0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11")]


def test_calendar_futu_live_labels_normalize_to_iso_codes() -> None:
    """Futu prints ``韓國`` and ``新西蘭`` under clientLang=1; ``country=kr`` / ``nz`` must select them."""
    from openbb_finance.sources.futunn import futu_region_code

    assert futu_region_code("韓國") == "KR" and futu_region_code("新西蘭") == "NZ"
    assert futu_region_code("西班牙") == "ES" and futu_region_code("瑞士") == "CH"
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="KR", event="BoK"),
        ev(day, source="futunn", country="NZ", event="RBNZ", hour=13),
    ]
    raw = FakeFutu._raw(rows)
    for group, items in raw.items():
        for item in items:
            item["itemData"]["country"] = {"KR": "韓國", "NZ": "新西蘭"}[item["itemData"]["country"]]
    from openbb_finance.sources.futunn import _normalize_economic

    assert {
        _normalize_economic({"itemType": 1004, "itemData": {"country": "韓國", "title": "x", "star": 3}})["country"]
    } == {"KR"}


def test_calendar_explicit_country_in_the_other_group_stays_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    """F6: India/Spain/Switzerland/Russia/Italy live in nation=0; an explicit country must map to its own
    chain instead of falling back to the combined answer (the request that omits them)."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="IN", event="RBI repo rate"),
        ev(day, source="futunn", country="ES", event="Spain CPI", hour=13),
        ev(day, source="futunn", country="CH", event="SNB rate", hour=14),
        ev(day, source="futunn", country="RU", event="CBR rate", hour=15),
        ev(day, source="futunn", country="IT", event="Italy CPI", hour=16),
    ]
    futu = FakeFutu(rows, combined_drops={"IN", "ES", "CH", "RU", "IT"})
    use(monkeypatch, futu)
    for country, event in (("india", "RBI repo rate"), ("西班牙", "Spain CPI"), ("switzerland", "SNB rate")):
        result = api.fetch(
            "economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), country=country, source="futunn"
        )
        assert [r.event for r in result.records] == [event]
        assert futu.chains[-1] == ["0"]  # one exact chain for the "other" group, no combined fallback


def test_calendar_futu_revised_event_of_the_same_id_is_not_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """F7: the same event id on one page with a revised value (actual 0 -> 1) must not be collapsed to the
    first value; an exact repeat of the same content is still dropped."""
    day = date(2026, 6, 18)

    class SameId(FutunnSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_page(self, params, seq_mark):
            item = {
                "itemType": 1004,
                "itemData": {
                    "articleId": "evt-1",
                    "title": "CPI YoY",
                    "country": "美國",
                    "star": 3,
                    "timestamp": "1781800000",
                },
            }
            revised = {
                "itemType": 1004,
                "itemData": {
                    "articleId": "evt-1",
                    "title": "CPI YoY",
                    "country": "美國",
                    "star": 3,
                    "timestamp": "1781800000",
                    "actual": "1.0",
                },
            }
            return {"list": {"2026/06/18": [item, dict(item), revised]}, "seqMark": "", "hasMore": 0, "total": "3"}

    use(monkeypatch, SameId())
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert len(result.records) == 2  # the exact copy is dropped; the revision survives as its own row
    assert sorted(str(r.actual) for r in result.records) == ["1.0", "None"]


def test_calendar_fmp_date_only_row_does_not_absorb_a_midnight_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """F8: an FMP row printed without a time (a day-long holiday/banner) keeps day granularity, so it never
    minute-matches a real Futu event that is published at 00:00 UTC."""
    day = date(2026, 6, 18)
    from openbb_finance.sources.convexvalue_source import normalize_fmp_economic_event

    date_only = normalize_fmp_economic_event(
        {"date": "2026-06-18", "country": "US", "event": "Independence Day", "impact": "Holiday"}
    )
    assert isinstance(date_only["date"], date) and not isinstance(date_only["date"], datetime)
    timed = normalize_fmp_economic_event(
        {"date": "2026-06-18 00:00:00", "country": "US", "event": "CPI YoY", "impact": "High"}
    )
    assert isinstance(timed["date"], datetime)

    cv = FakeCV(rows_for=lambda s, e: [date_only])
    futu = FakeFutu([ev(day, source="futunn", country="US", event="Independence Day", hour=0)])
    use(monkeypatch, cv, futu)
    rows = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert sorted(r["source"] for r in rows) == ["convexvalue", "futunn"]  # two rows: no minute match


def test_calendar_futu_has_more_two_is_not_a_confirmed_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """F9: only 0/1 (or a boolean) is a usable flag; ``hasMore=2`` leaves the chain's end unconfirmed."""
    day = date(2026, 6, 18)

    class Two(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            return {"list": self._raw(self.rows), "seqMark": "next", "hasMore": 2, "total": "999"}

    use(monkeypatch, Two([ev(day, source="futunn", country="US", event="CPI YoY")]))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    assert "hasMore" in result.metadata["coverage"][0]["gaps"][0]["message"]


def test_calendar_futu_null_group_keeps_the_other_dates_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """F19: a ``null`` group for one date must not cost the other dates their events."""
    day = date(2026, 6, 18)

    class NullGroup(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            page = self._raw([ev(day, source="futunn", country="US", event="CPI YoY")])
            page["2026/06/19"] = None  # a broken container: a dropped entry, not a delivered position
            return {"list": page, "seqMark": "", "hasMore": 0, "total": "2"}

    use(monkeypatch, NullGroup([]))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]  # never a QueryError for one broken group
    gaps = result.metadata["coverage"][0]["gaps"]
    scopes = [g["scope"] for g in gaps]
    assert "2026-06-18/malformed rows" in scopes  # the broken group is reported as a dropped entry
    # ... and it never stands in for the row the page declared: the page is short, visibly.
    assert any(scope == "2026-06-18/page 0" for scope in scopes), scopes


def test_calendar_futu_region_malformed_entries_are_named_per_region(monkeypatch: pytest.MonkeyPatch) -> None:
    """F14: a region chain's dropped entries are reported under that region's scope."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]

    class NullInRegions(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            page = await super().calendar_page(params, seq_mark)
            if len(nations) == 1 and nations[0] == "5":
                for items in page["list"].values():
                    items.append(None)
                    page = {**page, "total": str(len(rows) + 1)}  # two raw entries now
            return page

    use(monkeypatch, NullInRegions(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    assert "2026-06-18/region US/malformed rows" in {g["scope"] for g in result.metadata["coverage"][0]["gaps"]}


def test_calendar_region_with_dropped_entries_cannot_vouch_for_the_combined_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F14: a region chain that dropped entries has an incomplete answer, so the combined chain's staged
    failure is committed rather than retracted."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]

    class CombinedFailsUsDrops(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    return {**await super().calendar_page(params, seq_mark), "hasMore": 1, "seqMark": "c2"}
                raise RuntimeError("HTTP 500")
            page = await super().calendar_page(params, seq_mark)
            if len(nations) == 1 and nations[0] == "5":
                for items in page["list"].values():
                    items.append(None)
                    page = {**page, "total": str(len(rows) + 1)}  # two raw entries now
            return page

    use(monkeypatch, CombinedFailsUsDrops(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert ("2026-06-18/page 1", "HTTP 500") in gaps  # committed, not retracted
    assert ("2026-06-18/region US/malformed rows", "1 non-event entries were dropped") in gaps
    assert result.metadata["coverage"][0]["status"] == "partial"


def test_calendar_region_with_a_null_item_data_cannot_vouch_for_the_combined_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F14 (nested): ``{"itemData": null}`` passes the page parser as an object, so the dropped count must
    reach the region check *before* it decides whether the combined chain's failure was recovered."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]

    class CombinedFails(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    return {**await super().calendar_page(params, seq_mark), "hasMore": 1, "seqMark": "c2"}
                raise RuntimeError("HTTP 500")
            page = await super().calendar_page(params, seq_mark)
            if len(nations) == 1 and nations[0] == "5":
                for items in page["list"].values():
                    items.append({"itemType": 1004, "itemData": None})
                    page = {**page, "total": str(len(rows) + 1)}  # two raw entries now
            return page

    use(monkeypatch, CombinedFails(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert ("2026-06-18/page 1", "HTTP 500") in gaps  # committed: the US chain's answer was incomplete
    assert ("2026-06-18/region US/malformed rows", "1 non-event entries were dropped") in gaps


def test_calendar_region_event_rejected_by_normalisation_cannot_vouch_for_the_combined_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F27: an event whose instant overflows in UTC passes the page parser and is only rejected at
    normalisation. It must count against its region before the recovery decision, so the combined
    chain's failure stays reported."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]

    class CombinedFails(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    return {**await super().calendar_page(params, seq_mark), "hasMore": 1, "seqMark": "c2"}
                raise RuntimeError("HTTP 500")
            if len(nations) == 1 and nations[0] == "6":  # Canada: an event only normalisation can reject
                return {
                    "list": {
                        "2026/06/18": [
                            {
                                "itemType": 1004,
                                "itemData": {
                                    "articleId": "ca-bad",
                                    "title": "BoC",
                                    "country": "加拿大",
                                    "star": 3,
                                    "timestamp": "9999-12-31T23:59:59-05:00",
                                },
                            }
                        ]
                    },
                    "seqMark": "",
                    "hasMore": 0,
                    "total": "1",
                }
            page = await super().calendar_page(params, seq_mark)
            return page

    use(monkeypatch, CombinedFails(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert ("2026-06-18/page 1", "HTTP 500") in gaps  # committed: the CA chain lost a row
    assert ("2026-06-18/region CA/malformed rows", "1 malformed event(s) were dropped") in gaps


def test_calendar_combined_chain_own_normalisation_loss_keeps_its_page_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """F27 (this round's rule): a row only normalisation rejects in the **combined chain alone** makes that
    chain's answer incomplete, so its page failure is committed even when every region chain is clean.

    Discriminating fixture (verified against the previous rule in memory): with the bad row only in the
    combined chain, the old retract decision (region chains clean => retract) dropped the HTTP 500.
    """
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]
    bad = {
        "itemType": 1004,
        "itemData": {
            "articleId": "us-bad",
            "title": "Bad",
            "country": "美國",
            "star": 3,
            "timestamp": "9999-12-31T23:59:59-05:00",
        },
    }

    class CombinedOnly(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            page = await super().calendar_page(params, seq_mark)
            if len(nations) > 1:  # the combined chain: page 0 carries the bad row, page 1 fails
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    next(iter(page["list"].values())).append(dict(bad))
                    page = {**page, "total": "2"}  # the bad entry occupies a raw position
                    # The page now carries two raw entries, so its declared total is two: a row beyond
                    # the declared range counts as next-day overflow, never as a malformed row.
                    return {**page, "hasMore": 1, "seqMark": "c2", "total": "2"}
                raise RuntimeError("HTTP 500")
            return page  # every region chain answers a normal page

    use(monkeypatch, CombinedOnly(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]  # the bad item is dropped from the output
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert gaps == {
        ("2026-06-18/page 1", "HTTP 500"),  # committed: the combined chain's own answer was incomplete
        ("2026-06-18/malformed rows", "1 malformed event(s) were dropped"),
    }
    assert result.metadata["coverage"][0]["status"] == "partial"


def test_calendar_same_bad_row_in_both_chains_reports_both_losses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same bad row in the combined chain and the US chain: both losses are reported and the page
    failure stays (the fixture injects only into those two chains; every other chain is a clean page)."""
    day = date(2026, 6, 18)
    rows = [ev(day, source="futunn", country="US", event="CPI YoY")]
    bad = {
        "itemType": 1004,
        "itemData": {
            "articleId": "us-bad",
            "title": "Bad",
            "country": "美國",
            "star": 3,
            "timestamp": "9999-12-31T23:59:59-05:00",
        },
    }

    class BothChains(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            page = await super().calendar_page(params, seq_mark)
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    next(iter(page["list"].values())).append(dict(bad))
                    page = {**page, "total": "2"}  # the bad entry occupies a raw position
                    # The page now carries two raw entries, so its declared total is two: a row beyond
                    # the declared range counts as next-day overflow, never as a malformed row.
                    return {**page, "hasMore": 1, "seqMark": "c2", "total": "2"}
                raise RuntimeError("HTTP 500")
            if nations == ["5"]:
                next(iter(page["list"].values())).append(dict(bad))
                page = {**page, "total": "2"}  # the bad entry occupies a raw position
                return {**page, "total": "2"}  # two raw entries on the page, so its total is two
            return page

    use(monkeypatch, BothChains(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert [r.event for r in result.records] == ["CPI YoY"]
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert gaps == {
        ("2026-06-18/page 1", "HTTP 500"),
        ("2026-06-18/malformed rows", "1 malformed event(s) were dropped"),
        ("2026-06-18/region US/malformed rows", "1 malformed event(s) were dropped"),
    }
    assert result.metadata["coverage"][0]["status"] == "partial"


def test_calendar_coverage_counts_rows_of_every_futu_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    """F23: ``coverage.rows`` sums the rows each chain answered (the page count alone said nothing)."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="US", event="CPI YoY"),
        ev(day, source="futunn", country="CN", event="中國CPI", hour=13),
    ]
    use(monkeypatch, FakeFutu(rows, region_error={"5": RuntimeError("HTTP 503")}, region_fail_pages={"5": 1}))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    coverage = result.metadata["coverage"][0]
    assert coverage["rows"] >= len(result.records) + 1  # the combined chain's two rows, plus every region chain's page


def test_calendar_futu_fatal_last_region_keeps_the_combined_chain_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """F15: a fatal error on the last region chain must still commit the combined chain's staged failure."""
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="US", event="CPI YoY"),
        ev(day, source="futunn", country="KR", event="BoK", hour=15),
    ]

    class KrFatal(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            nations = [v for k, v in params if k == "nation[]"]
            if len(nations) == 1 and nations[0] == "11":
                self.pages += 1
                raise SourceHttpError("HTTP 429", status_code=429)
            if len(nations) > 1:
                self.combined_pages = getattr(self, "combined_pages", 0) + 1
                if self.combined_pages == 1:
                    page = await super().calendar_page(params, seq_mark)
                    return {**page, "hasMore": 1, "seqMark": "c2", "total": "2"}  # a second page follows...
                raise RuntimeError("HTTP 500")  # ...and it fails
            return await super().calendar_page(params, seq_mark)

    use(monkeypatch, KrFatal(rows))
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    gaps = {(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]}
    assert ("2026-06-18/page 1", "HTTP 500") in gaps  # the combined chain's failure is committed, not retracted
    assert any(scope.startswith("2026-06-18/region KR") and msg == "HTTP 429" for scope, msg in gaps)
    assert result.metadata["coverage"][0]["status"] == "partial"


def test_calendar_limit_is_forced_and_fmp_segments_stop_at_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """``limit`` defaults to 500 (cap 2000); with no country filter the FMP segments are read in date
    order only until ``offset + limit`` rows are in hand — the later segments are never requested."""
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(28)]  # 4 segments
    cv = FakeCV(
        rows_for=lambda s, e: [
            ev(d, source="convexvalue", event=f"E{i}") for d in days if s <= d <= e for i in range(40)
        ]
    )  # 280/segment
    use(monkeypatch, cv)
    result = api.fetch("economy.calendar", start_date="2026-06-01", end_date="2026-06-28", source="convexvalue")
    assert len(result.records) == 500
    assert result.metadata["page"] == {"offset": 0, "limit": 500, "returned": 500, "total": None, "has_more": True}
    assert {(c[0], c[1]) for c in cv.calls} == {
        (date(2026, 6, 1), date(2026, 6, 7)),
        (date(2026, 6, 8), date(2026, 6, 14)),
    }  # 560 rows
    # The skipped segments are one closed interval (a 100-year page would otherwise report thousands).
    assert [g["scope"] for g in result.metadata["coverage"][0]["gaps"]] == ["2026-06-15..2026-06-28"]
    for bad in ({"limit": 2001}, {"limit": 0}, {"offset": -1}):
        with pytest.raises(ParameterValidationError):
            api.fetch("economy.calendar", start_date="2026-06-01", end_date="2026-06-28", **bad)


def test_calendar_budget_counts_only_dated_kept_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """F7: rows without a date sort last, so they never fill a page before dated rows — a first
    segment holding only undated events does not satisfy the budget. The country filter runs per
    row before the count as well (a segment of other countries never ends the read)."""
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(21)]
    undated = [{**ev(days[0], source="convexvalue"), "date": None, "event": f"U{i}"} for i in range(50)]

    def rows_for(s: date, e: date) -> list[dict]:
        out: list[dict] = []
        for d in days:
            if s <= d <= e:
                if d < date(2026, 6, 8):
                    out.extend(undated[:5])
                else:
                    out.extend(ev(d, source="convexvalue", event=f"E{i}", hour=i) for i in range(10))
        return out

    cv = FakeCV(rows_for=rows_for)
    use(monkeypatch, cv)
    r = api.fetch("economy.calendar", start_date="2026-06-01", end_date="2026-06-21", source="convexvalue", limit=1)
    assert [x.event for x in r.records] == ["E0"] and r.records[0].date.date() == date(2026, 6, 8)
    assert ("2026-06-08" <= r.records[0].date.date().isoformat()) and r.metadata["page"]["has_more"] is True
    r2 = api.fetch(
        "economy.calendar", start_date="2026-06-01", end_date="2026-06-21", source="convexvalue", limit=1, offset=1
    )
    assert [x.event for x in r2.records] == ["E1"]
    # country filter: a first segment of other countries never satisfies the budget
    cv2 = FakeCV(
        rows_for=lambda s, e: (
            [
                {**ev(d, source="convexvalue", country="JP", event=f"J{i}"), "country": "JP"}
                for d in days
                if s <= d <= e and d < date(2026, 6, 8)
                for i in range(100)
            ]
            + [
                ev(d, source="convexvalue", country="US", event=f"US{i}")
                for d in days
                if s <= d <= e and d >= date(2026, 6, 8)
                for i in range(3)
            ]
        )
    )
    use(monkeypatch, cv2)
    r3 = api.fetch(
        "economy.calendar", start_date="2026-06-01", end_date="2026-06-21", source="convexvalue", country="US", limit=1
    )
    assert [x.country for x in r3.records] == ["US"] and len(r3.records) == 1
    assert len({(c[0], c[1]) for c in cv2.calls}) >= 2  # the JP-only segment did not end the read


def test_calendar_futu_page_without_list_is_a_failed_page_not_an_empty_one(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 18)

    class NoList(FakeFutu):
        async def calendar_page(self, params, seq_mark):
            self.pages += 1
            return {"seqMark": "", "hasMore": 0, "total": "0"}  # no "list" key at all

    futu = NoList([ev(day, source="futunn", country="US", event="CPI YoY")])
    use(monkeypatch, futu)
    with pytest.raises(QueryError):  # single source, zero valid pages
        api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")


def test_calendar_futu_region_check_failure_names_the_region(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 18)
    rows = [
        ev(day, source="futunn", country="US", event="CPI YoY"),
        ev(day, source="futunn", country="CN", event="中國CPI", hour=13),
    ]
    futu = FakeFutu(rows, region_error={"5": RuntimeError("HTTP 503")}, region_fail_pages={"5": 1})
    use(monkeypatch, futu)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="futunn")
    assert {r.country for r in result.records} == {"US", "CN"}  # page 0 of the US chain and the combined chain are kept
    gaps = [g["scope"] for g in result.metadata["coverage"][0]["gaps"]]
    assert gaps == ["2026-06-18/region US/page 1"] and result.metadata["coverage"][0]["status"] == "partial"


def test_calendar_single_source_partial_coverage_reports_failed_segment_and_skips_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cv = FakeCV(fail_segment=(date(2026, 6, 8), date(2026, 6, 14)))
    use(monkeypatch, cv)
    result = api.fetch("economy.calendar", start_date="2026-06-01", end_date="2026-06-21", source="convexvalue")

    assert [r.date.day for r in result.records] == list(range(1, 8))  # first segment's rows survive
    coverage = result.metadata["coverage"][0]
    assert coverage["status"] == "partial"
    gaps = [(g["scope"], g["message"]) for g in coverage["gaps"]]
    assert gaps[0] == ("2026-06-08..2026-06-14/page 0", "HTTP 429")
    assert gaps[1][0] == "2026-06-15..2026-06-21" and gaps[1][1].startswith("skipped:")
    assert [(c[0], c[1], c[2]) for c in cv.calls] == [
        (date(2026, 6, 1), date(2026, 6, 7), 0),
        (date(2026, 6, 1), date(2026, 6, 7), 1),  # empty page = verified end of segment 1
        (date(2026, 6, 8), date(2026, 6, 14), 0),  # fails with 429
    ]  # nothing is requested for the remaining segment after the 429
    assert [e["source"] for e in result.metadata["source_errors"]] == ["convexvalue"] * 2


def test_calendar_fmp_endpoint_that_ignores_page_ends_on_the_identical_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live FMP ``economic-calendar`` answers every ``page`` with the same rows: the repeat is the real end."""
    day = date(2026, 11, 18)

    class SameEveryPage(FakeCV):
        async def fetch_economic_calendar_page(self, *, start, end, page, country=None):
            self.calls.append((start, end, page))
            return [ev(day, source="convexvalue")]  # identical for every page, never empty

    cv = SameEveryPage(rows_for=lambda s, e: [])
    use(monkeypatch, cv)
    result = api.fetch("economy.calendar", start_date=day.isoformat(), end_date=day.isoformat(), source="convexvalue")
    assert [r.source for r in result.records] == ["convexvalue"]  # one row, not the page repeated 50 times
    assert [(c[2]) for c in cv.calls] == [0, 1]  # page 1 identical -> stop; no request for page 2
    assert result.metadata == {"page": result.metadata["page"]}  # a verified end, no coverage gap


def test_calendar_empty_but_complete_is_a_plain_success(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, FakeCV(rows_for=lambda s, e: []))
    result = api.fetch("economy.calendar", start_date="2026-06-18", end_date="2026-06-18")
    assert result.records == [] and result.metadata == {"page": result.metadata["page"]}


def test_calendar_budget_ignores_repeated_same_source_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """F7: the final merge folds identical same-source rows (a repeated page), so a repeat must not
    satisfy the page budget before the next segment's distinct event."""
    d1, d2 = date(2026, 6, 3), date(2026, 6, 10)
    event = ev(d1, source="convexvalue", event="A")
    cv = FakeCV(
        rows_for=lambda s, e: (
            ([dict(event), dict(event)] if s <= d1 <= e else [])
            + ([ev(d2, source="convexvalue", event="B")] if s <= d2 <= e else [])
        )
    )
    use(monkeypatch, cv)
    result = api.fetch(
        "economy.calendar", start_date=d1.isoformat(), end_date=d2.isoformat(), source="convexvalue", limit=2
    )
    assert [r.event for r in result.records] == ["A", "B"]  # the duplicate did not consume the second slot
    # The first segment alone held the repeat + A: the duplicate did not end the read, B's segment was still asked.
    assert len({(c[0], c[1]) for c in cv.calls}) >= 2


def test_mapped_region_reads_only_the_segments_the_page_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    """F7: an exact ``nation`` chain (``country=US``) is read in date order only as far as the page
    needs, instead of reading the whole 500-day window for one row."""
    start, end = date(2024, 1, 1), date(2025, 5, 15)  # ~500 days
    seen: list[tuple[str, str]] = []

    class Wide(FutunnSource):
        """One exact region chain: every answer is that region's events for the requested window."""

        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_records(self, params, *, max_pages=400, max_requests=None):
            p = dict(params)
            seen.append((p["startTime"], p["endTime"]))
            first = p["startTime"]
            y, m, d = (int(part) for part in first.split("/"))
            seg_day = date(y, m, d)
            epoch = int(datetime(seg_day.year, seg_day.month, seg_day.day, 12, tzinfo=timezone.utc).timestamp())
            rows = [{"timestamp": epoch + i, "title": f"E{i}", "country": "US"} for i in range(3)]
            from openbb_finance.sources.futunn import FutuPageResult

            return FutuPageResult(rows, 1, True, None, None, 0, attempts=1)

    use(monkeypatch, Wide())
    result = api.fetch(
        "economy.calendar",
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        source="futunn",
        country="US",
        limit=1,
    )
    assert len(result.records) == 1 and result.metadata["page"]["has_more"] is True
    assert len(seen) <= 2, seen  # not the whole 72-segment window


def test_futu_calendar_without_a_country_reads_only_the_segments_it_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F7: the combined chain (with its per-region check) is read per <=7-day segment in date order
    and stops once the page is covered — a 500-day one-row query must not read the whole window."""
    start, end = date(2024, 1, 1), date(2025, 5, 15)
    windows: list[tuple[str, str]] = []

    class Wide(FutunnSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="futunn", enabled=True))

        async def calendar_records(self, params, *, max_pages=400, max_requests=None):
            p = dict(params)
            windows.append((p["startTime"], p["endTime"]))
            from openbb_finance.sources.futunn import FutuPageResult

            y, m, d = (int(part) for part in p["startTime"].split("/"))
            epoch = int(datetime(y, m, d, 12, tzinfo=timezone.utc).timestamp())
            rows = [{"timestamp": epoch + i, "title": f"E{i}", "country": "US"} for i in range(2)]
            return FutuPageResult(rows, 1, True, None, None, 0, attempts=1)

    use(monkeypatch, Wide())
    result = api.fetch(
        "economy.calendar", start_date=start.isoformat(), end_date=end.isoformat(), source="futunn", limit=1
    )
    assert len(result.records) == 1 and result.metadata["page"]["has_more"] is True
    # One segment is read (combined chain + its region checks) and the read stops there: the window
    # is never walked segment by segment for a one-row page.
    assert len(set(windows)) == 1 and len(windows) <= 13, windows


def test_a_null_inside_the_last_page_window_does_not_pull_in_the_next_day() -> None:
    """F1: each offset owns ``min(page size, total - offset)`` **raw** positions. A malformed entry in
    that range still consumes its slot, so the next-day overflow must never be absorbed in its place."""
    from openbb_finance.sources.futunn import _extract_calendar_page

    page = {
        "list": {
            "2026/06/18": [
                None,  # the last page's own slot: a malformed entry still occupies it
                {"itemType": 1004, "itemData": {"articleId": "next-day"}},  # overflow, out of range
            ]
        }
    }
    import pytest as _pytest
    from openbb_finance.sources.base import SourceError

    # Clipping to raw positions means the overflow row is never reached: the null absorbs the page's
    # only slot, so the page yields nothing valid and is a failed page (never a next-day row).
    with _pytest.raises(SourceError):
        _extract_calendar_page(page, raw_cap=1)
    # With room for both positions the valid row is kept and the null is counted as dropped.
    records, malformed, _ = _extract_calendar_page(page, raw_cap=2)
    assert len(records) == 1 and malformed == 1


def test_a_negative_total_is_not_a_slice_bound() -> None:
    """F2: a hostile ``total`` must not become a slice bound (``rows[:-1]`` would drop a valid row)."""
    from openbb_finance.sources.futunn import _page_total

    assert _page_total({"total": "-1"}) is None
    assert _page_total({"total": "45"}) == 45
    assert _page_total({"total": None}) is None
    assert _page_total({"total": "n/a"}) is None
