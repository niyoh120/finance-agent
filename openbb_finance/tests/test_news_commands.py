"""News commands end to end (offline): routing, match labels, window defaults, parity across entry points."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import openbb_finance.models._routed as routed
import pytest
from openbb_finance.config import SourceConfig
from openbb_finance.sources.base import SourceHttpError

from openbb_finance import ParameterValidationError, api

UTC = timezone.utc


def article(day: date, n: int, source: str, **extra) -> list[dict]:
    base = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
    return [
        {
            "date": base + timedelta(minutes=i),
            "title": f"{source} {day.day}-{i}",
            "url": f"https://{source}/{day}/{i}",
            "source": source,
            **extra,
        }
        for i in range(n)
    ]


class Finnhub:
    name = "finnhub"
    enabled = True

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, date | None, date | None]] = []

    def _in(self, r, start_date, end_date):
        # No window = the latest page as is (the real adapters only filter when a bound is given).
        day = r["date"].astimezone(UTC).date()
        return (start_date is None or day >= start_date) and (end_date is None or day <= end_date)

    async def fetch_news(self, query, limit=None, *, start_date=None, end_date=None):
        self.calls.append((query, start_date, end_date))
        return [r for r in self.rows if self._in(r, start_date, end_date)]

    async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
        self.calls.append((None, start_date, end_date))
        return [r for r in self.rows if self._in(r, start_date, end_date)]


class Futu:
    name = "futunn"
    enabled = True

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.keywords: list[str | None] = []

    async def fetch_news(self, query, limit=None, *, start_date=None, end_date=None, keyword=None):
        self.keywords.append(keyword)
        # Futu's search does not tag articles: rows carry only what the provider attached.
        return [
            dict(r)
            for r in self.rows
            if (start_date is None or r["date"].astimezone(UTC).date() >= start_date)
            and (end_date is None or r["date"].astimezone(UTC).date() <= end_date)
        ]

    async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
        return [
            r
            for r in self.rows
            if (start_date is None or r["date"].astimezone(UTC).date() >= start_date)
            and (end_date is None or r["date"].astimezone(UTC).date() <= end_date)
        ]


class CV:
    """ConvexValue news: one page per window (an empty second page ends the chain)."""

    name = "convexvalue"
    enabled = True

    def __init__(self, rows: list[dict], *, latest_rows: list[dict] | None = None) -> None:
        self.rows = rows
        self.latest_rows = latest_rows if latest_rows is not None else rows
        self.calls: list[tuple[str | None, date, date, int, bool]] = []

    async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
        # FMP is asked for New-York dates; the fake answers with rows of the UTC window.
        self.calls.append((symbols, start, end, page, latest))
        if page:
            return []
        return self.latest_rows if latest else self.rows

    async def fetch_world_news_page(self, *, start, end, page):
        return self.latest_rows if page == 0 else []  # general-latest is a latest feed too


class Reg:
    def __init__(self, *sources: object) -> None:
        self.sources = {s.name: s for s in sources}  # type: ignore[attr-defined]

    def ordered_by_names(self, names: list[str]) -> list:
        return [self.sources[n] for n in names if n in self.sources]

    def get(self, name: str):
        return self.sources.get(name)


def use(monkeypatch: pytest.MonkeyPatch, *sources: object) -> None:
    monkeypatch.setattr(routed, "build_default_registry", lambda: Reg(*sources))


def test_us_news_keeps_both_sources_unique_reports_and_dedupes_same_day_same_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 6, 15)
    shared = {
        "date": datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
        "title": "Apple beats Q3",
        "url": "https://finnhub/1",
        "source": "finnhub",
    }
    finnhub = Finnhub([shared, *article(day, 2, "finnhub")])
    cv = CV(
        [
            {
                "date": datetime(2026, 6, 15, 9, 0, tzinfo=UTC),
                "title": "apple beats q3!",
                "url": "https://cv/1",
                "source": "convexvalue",
            },
            *article(day, 3, "convexvalue"),
        ]
    )
    use(monkeypatch, finnhub, cv)

    result = api.fetch("news.company", symbol="AAPL", start_date=day.isoformat(), end_date=day.isoformat())
    rows = result.to_dicts()
    assert {r["source"] for r in rows} == {"finnhub", "convexvalue"}  # both sources' unique reports appear
    assert sum(r["title"].casefold().startswith("apple beats q3") for r in rows) == 1  # the duplicate appears once
    winner = next(r for r in rows if r["title"] == "Apple beats Q3")
    assert (
        winner["source"] == "finnhub"
        and winner["url"] == "https://finnhub/1"
        and winner["_meta"]["duplicates"] == ["convexvalue"]
    )
    assert {r["_meta"]["match"] for r in rows} == {"symbol"}
    # Finnhub was asked for the UTC window; FMP for the New-York dates covering it.
    assert finnhub.calls == [("AAPL", day, day)]
    assert cv.calls[0][1:] == (date(2026, 6, 14), day, 0, False)
    assert result.metadata.get("source_errors") is None


def test_us_news_title_prefix_alone_is_not_a_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    long_title = "Apple reports record third quarter revenue on strong services growth"
    use(
        monkeypatch,
        Finnhub(
            [
                {
                    "date": datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
                    "title": long_title,
                    "url": "https://f/1",
                    "source": "finnhub",
                }
            ]
        ),
        CV(
            [
                {
                    "date": datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
                    "title": long_title + ", shares fall",
                    "url": "https://c/1",
                    "source": "convexvalue",
                }
            ]
        ),
    )
    rows = api.fetch("news.company", symbol="AAPL", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert sorted(r["source"] for r in rows) == ["convexvalue", "finnhub"]
    assert all("duplicates" not in r.get("_meta", {}) for r in rows)


def test_hk_news_sends_plain_digits_and_flags_keyword_match(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    futu = Futu(article(day, 2, "futunn"))
    use(monkeypatch, futu)

    rows = api.fetch("news.company", symbol="00700.HK", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert futu.keywords == ["00700"]
    assert {r["_meta"]["match"] for r in rows} == {"keyword"}
    assert all(r["symbols"] is None for r in rows)  # the echoed query code is not a provider tag


def test_cn_news_keyword_keeps_leading_zeros(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    futu = Futu(article(day, 1, "futunn"))
    use(monkeypatch, futu)
    api.fetch("news.company", symbol="000001.XSHE", start_date=day.isoformat(), end_date=day.isoformat())
    assert futu.keywords == ["000001"]


def test_market_feed_without_symbol_uses_stock_latest_and_labels_market_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    cv = CV([], latest_rows=article(day, 3, "convexvalue", symbols="TOP,KMI"))
    use(monkeypatch, cv)

    rows = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert [r["_meta"]["match"] for r in rows] == ["market_feed"] * 3 and rows[0]["symbols"] == "TOP,KMI"
    assert cv.calls[0][0] is None and cv.calls[0][4] is True  # latest=True, no symbols


def test_news_limit_applies_after_dedupe_and_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    use(monkeypatch, Finnhub(article(day, 5, "finnhub")), CV(article(day, 5, "convexvalue")))
    rows = api.fetch(
        "news.company", symbol="AAPL", start_date=day.isoformat(), end_date=day.isoformat(), limit=4
    ).to_dicts()
    assert len(rows) == 4
    assert [r["date"] for r in rows] == sorted((r["date"] for r in rows), reverse=True)
    assert (
        len(api.fetch("news.company", symbol="AAPL", start_date=day.isoformat(), end_date=day.isoformat()).records)
        == 10
    )


def test_news_default_window_is_the_week_ending_on_utc_today_for_python_cli_and_batch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Same query through ``api.fetch``, the CLI and ``batch --queries`` -> identical upstream boundaries and rows."""
    from openbb_agent_cli import cli

    today = datetime.now(UTC).date()
    finnhub = Finnhub(
        [*article(today - timedelta(days=6), 1, "finnhub"), *article(today - timedelta(days=8), 1, "finnhub")]
    )
    cv = CV(article(today, 1, "convexvalue"))
    use(monkeypatch, finnhub, cv)

    via_api = api.fetch("news.company", symbol="AAPL").to_dicts()
    assert [r["date"][:10] for r in via_api] == [today.isoformat(), (today - timedelta(days=6)).isoformat()]

    with pytest.raises(SystemExit) as exc:
        cli.main(["news.company", "--symbol", "AAPL"])
    assert exc.value.code == 0
    via_cli = json.loads(capsys.readouterr().out)
    assert via_cli["results"] == via_api
    assert set(via_cli["_meta"]) == {"page"} and via_cli["_meta"]["page"]["limit"] == 100  # forced paging, default page

    with pytest.raises(SystemExit) as exc:
        cli.main(
            ["batch", "--queries", json.dumps([{"name": "n", "command": "news.company", "params": {"symbol": "AAPL"}}])]
        )
    assert exc.value.code == 0
    via_batch = json.loads(capsys.readouterr().out)["results"]["n"]
    assert via_batch["results"] == via_api

    # Explicit null dates in a batch query use the same defaults as omitted ones.
    with pytest.raises(SystemExit):
        cli.main(
            [
                "batch",
                "--queries",
                json.dumps(
                    [
                        {
                            "name": "n",
                            "command": "news.company",
                            "params": {"symbol": "AAPL", "start_date": None, "end_date": None},
                        }
                    ]
                ),
            ]
        )
    assert json.loads(capsys.readouterr().out)["results"]["n"]["results"] == via_api

    # Finnhub was asked for the same closed window on every entry point.
    expected = (today - timedelta(days=6), today)
    assert {c[1:] for c in finnhub.calls} == {expected}


def test_historical_end_date_only_uses_the_full_utc_day_and_new_york_from(monkeypatch: pytest.MonkeyPatch) -> None:
    finnhub = Finnhub([])
    cv = CV([])
    use(monkeypatch, finnhub, cv)
    api.fetch("news.company", symbol="AAPL", end_date="2026-06-15")
    # Finnhub: the week ending on D. FMP: New-York from/to covering D's whole UTC day.
    assert finnhub.calls == [("AAPL", date(2026, 6, 9), date(2026, 6, 15))]
    assert cv.calls[0][1:4] == (date(2026, 6, 8), date(2026, 6, 15), 0)


def test_world_news_union_and_market_feed_label_free_of_source_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    day = date(2026, 6, 15)
    use(
        monkeypatch,
        Finnhub([*article(day, 1, "finnhub")]),
        CV([*article(day, 1, "convexvalue")]),
        Futu([*article(day, 1, "futunn")]),
    )
    rows = api.fetch("news.world", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert sorted(r["source"] for r in rows) == ["convexvalue", "finnhub", "futunn"]
    # world news rows carry the standard WorldNewsData fields plus ``source``; no ``match`` anywhere.
    assert "match" not in rows[0] and "match" not in rows[0].get("_meta", {})
    assert {"date", "title", "url", "source"} <= set(rows[0])


def test_news_all_sources_failing_is_an_empty_success_with_source_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down(Finnhub):
        async def fetch_news(self, *args, **kwargs):
            raise RuntimeError("finnhub down")

    class DownCV(CV):
        async def fetch_news_page(self, *args, **kwargs):
            raise RuntimeError("cv down")

    use(monkeypatch, Down([]), DownCV([]))
    result = api.fetch("news.company", symbol="AAPL", start_date="2026-06-15", end_date="2026-06-15")
    assert result.records == []
    assert [e["source"] for e in result.metadata["source_errors"]] == ["finnhub", "convexvalue"]


def test_market_feed_with_only_end_date_asks_for_that_single_utc_day(monkeypatch: pytest.MonkeyPatch) -> None:
    cv = CV([], latest_rows=article(date(2026, 1, 15), 1, "convexvalue"))
    use(monkeypatch, cv)
    rows = api.fetch("news.company", end_date="2026-01-15").to_dicts()
    # FMP latest: from/to cover the whole UTC day 2026-01-15 (New York needs Jan 14 and 15 in winter), not a week back.
    assert cv.calls[0][1:4] == (date(2026, 1, 14), date(2026, 1, 15), 0) and cv.calls[0][4] is True
    assert len(rows) == 1


def test_named_symbol_with_only_end_date_keeps_the_week_window(monkeypatch: pytest.MonkeyPatch) -> None:
    finnhub = Finnhub([])
    cv = CV([])
    use(monkeypatch, finnhub, cv)
    api.fetch("news.company", symbol="AAPL", end_date="2026-01-15")
    assert finnhub.calls == [("AAPL", date(2026, 1, 9), date(2026, 1, 15))]
    assert cv.calls[0][1:4] == (date(2026, 1, 8), date(2026, 1, 15), 0)


def test_fmp_explicit_offset_is_honoured_and_offset_free_is_new_york() -> None:
    from openbb_finance.models._windows import new_york_naive_as_utc

    assert new_york_naive_as_utc("2026-01-14T23:30:00-05:00") == datetime(2026, 1, 15, 4, 30, tzinfo=UTC)
    assert new_york_naive_as_utc("2026-01-14 23:30:00") == datetime(2026, 1, 15, 4, 30, tzinfo=UTC)
    assert new_york_naive_as_utc("2026-07-15 09:30:00") == datetime(2026, 7, 15, 13, 30, tzinfo=UTC)


def test_title_identity_keeps_digit_separators_and_url_is_not_a_news_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from openbb_finance.models._merge import title_key

    assert title_key("CPI 1.2%") != title_key("CPI 12%")
    day = date(2026, 6, 15)
    # Two different articles syndicated under one URL must both survive: news matches on day + full title only.
    use(
        monkeypatch,
        Finnhub(
            [
                {
                    "date": datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
                    "title": "Apple beats",
                    "url": "https://syndicated/1",
                    "source": "finnhub",
                }
            ]
        ),
        CV(
            [
                {
                    "date": datetime(2026, 6, 15, 11, 0, tzinfo=UTC),
                    "title": "Apple guides lower",
                    "url": "https://syndicated/1",
                    "source": "convexvalue",
                }
            ]
        ),
    )
    rows = api.fetch("news.company", symbol="AAPL", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert sorted(r["title"] for r in rows) == ["Apple beats", "Apple guides lower"]


def test_boolean_limit_is_a_parameter_error_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    finnhub = Finnhub([])
    use(monkeypatch, finnhub)
    from openbb_finance import ParameterValidationError

    for command, params in (
        ("news.company", {"symbol": "AAPL", "limit": True}),
        ("news.world", {"limit": False}),
        ("equity.earnings-calendar", {"limit": True}),
    ):
        with pytest.raises(ParameterValidationError):
            api.fetch(command, **params)
    assert finnhub.calls == []


def test_cv_adapter_honours_explicit_offsets_and_new_york_for_offset_free_prints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real CV adapter (HTTP replaced) places an offset-bearing print by its offset and an offset-free print in
    America/New_York: a 2026-01-14T23:30-05:00 article is UTC 2026-01-15 and must be kept for that UTC day."""
    from openbb_finance.sources import convexvalue_source as cv_module
    from openbb_finance.sources.convexvalue_source import ConvexValueSource

    raw = [
        {
            "symbol": "AAPL",
            "publishedDate": "2026-01-14T23:30:00-05:00",  # explicit offset -> 2026-01-15 04:30Z
            "title": "After the close",
            "url": "https://cv/offset",
            "publisher": "Reuters",
            "site": "reuters.com",
            "text": None,
            "image": None,
        },
        {
            "symbol": "AAPL",
            "publishedDate": "2026-01-14 23:30:00",  # offset free -> New York, DST from the zone database
            "title": "Late print",
            "url": "https://cv/ny",
            "publisher": "Bloomberg",
            "site": "bloomberg.com",
            "text": None,
            "image": None,
        },
    ]
    seen: list[dict] = []

    async def fake_post(endpoint, body=None):
        seen.append({"endpoint": endpoint, **(body or {})})
        return raw if (body or {}).get("page", 0) == 0 else []

    monkeypatch.setattr(cv_module._cv, "_post", fake_post)
    monkeypatch.setenv("CV_API_KEY", "k")
    source = ConvexValueSource(SourceConfig(name="convexvalue", enabled=True))
    assert source.enabled
    use(monkeypatch, source)
    result = api.fetch("news.company", symbol="AAPL", start_date="2026-01-15", end_date="2026-01-15")
    assert sorted(r.date for r in result.records) == [datetime(2026, 1, 15, 4, 30, tzinfo=UTC)] * 2
    # F11: the publishing outlet reaches the result as ``publisher`` (distinct from ``source``, the vendor).
    assert sorted(r.publisher for r in result.records) == ["Bloomberg", "Reuters"]
    assert {r.source for r in result.records} == {"convexvalue"}
    assert seen[0]["endpoint"].endswith("news/stock") and seen[0]["symbols"] == "AAPL"  # plural key, one symbol


def test_world_news_fmp_page_merge_keeps_same_title_different_outlet_and_ignores_non_http_url_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = date(2026, 6, 15)
    moment = datetime(2026, 6, 15, 10, 0, tzinfo=UTC)
    # Two FMP records without a URL: same title and time, different outlet and text. They are different records.
    cv = CV(
        [
            {
                "date": moment,
                "title": "Markets rally",
                "url": "",
                "publisher": "A",
                "text": "x",
                "source": "convexvalue",
            },
            {
                "date": moment,
                "title": "Markets rally",
                "url": "",
                "publisher": "B",
                "text": "y",
                "source": "convexvalue",
            },
            # ftp:// is not an article link: it must not become a URL identity (it would hide the https twin).
            {"date": moment, "title": "ftp twin", "url": "ftp://x/1", "source": "convexvalue"},
            {"date": moment, "title": "ftp twin", "url": "https://x/1", "source": "convexvalue"},
            {
                "date": moment,
                "title": "bad host",
                "url": "https://not a host/article",
                "publisher": "A",
                "source": "convexvalue",
            },
            {
                "date": moment,
                "title": "bad host",
                "url": "https://not a host/article",
                "publisher": "B",
                "source": "convexvalue",
            },
        ]
    )
    finnhub = Finnhub([{"date": moment, "title": "Markets rally", "url": "https://fh/1", "source": "finnhub"}])
    use(monkeypatch, finnhub, cv)
    rows = api.fetch("news.world", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    titles = [r["title"] for r in rows]
    assert (
        titles.count("Markets rally") == 3
    )  # finnhub + both FMP outlets: no URL, the title alone is not an identity across outlets
    # ftp:// is not an article link: it is no identity, so it hides nothing (the https twin stays too).
    assert titles.count("ftp twin") == 2
    # A URL without a valid host is no identity either: two different articles under it both stay.
    assert titles.count("bad host") == 2
    assert {r["url"] for r in rows if r["title"] == "ftp twin"} == {"ftp://x/1", "https://x/1"}
    # With a valid URL the cross-source rule applies: the Finnhub row wins over an FMP twin.
    cv2 = CV([{"date": moment, "title": "Markets rally", "url": "https://fh/1", "source": "convexvalue"}])
    use(monkeypatch, finnhub, cv2)
    rows = api.fetch("news.world", start_date=day.isoformat(), end_date=day.isoformat()).to_dicts()
    assert [(r["title"], r["source"]) for r in rows] == [("Markets rally", "finnhub")]


def test_title_key_keeps_word_and_number_boundaries_and_folds_typography() -> None:
    from openbb_finance.models._merge import title_key

    # Word boundaries survive ("Now Here" vs "Nowhere"); CJK needs no spaces.
    assert title_key("Reports Now Here: Earnings") != title_key("Reports Nowhere: Earnings")
    assert title_key("Reports Now Here: Earnings") == title_key("Reports now here earnings")
    assert title_key("腾讯 发布 财报") == title_key("腾讯发布财报")
    # A separator between digits keeps its own reading (1.250 vs 1,250 vs 1250; "1 2" vs "12").
    assert title_key("EPS 1.250") != title_key("EPS 1,250") != title_key("EPS 1250")
    assert title_key("CPI 1.2%") != title_key("CPI 12%") and title_key("Ratio 1 2") != title_key("Ratio 12")
    # Typography and trailing punctuation fold; signs and percent do not.
    assert (
        title_key("Apple: Q3 beats!")
        == title_key("Apple Q3 beats")
        == title_key("Apple beats!!".replace("beats!!", "Q3 beats"))
    )
    assert title_key("Q3 EPS +12%") != title_key("Q3 EPS -12%")


def test_latest_feeds_without_dates_return_the_providers_latest_page_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live: FMP's latest pages hold mostly the *previous* UTC day (183/250 stock, 248/250 general). The default
    (no date) must return that page as is, not filter it to "today" and answer empty."""
    earlier = article(date(2026, 11, 26), 1, "convexvalue")  # yesterday relative to the window's "today"
    cv = CV([], latest_rows=[*earlier, *article(date(2026, 11, 27), 2, "convexvalue")])
    finnhub = Finnhub(
        [
            {
                "date": datetime(2026, 11, 26, 20, 0, tzinfo=UTC),
                "title": "yesterday",
                "url": "https://fh/y",
                "source": "finnhub",
            }
        ]
    )
    use(monkeypatch, finnhub, cv)
    rows = api.fetch("news.company").to_dicts()  # no dates at all: the market feed is FMP's latest page
    assert {r["title"] for r in rows} == {"convexvalue 26-0", "convexvalue 27-0", "convexvalue 27-1"}
    assert {r["_meta"]["match"] for r in rows} == {"market_feed"}
    assert [c[4] for c in cv.calls] == [True, True] and [c[3] for c in cv.calls] == [
        0,
        1,
    ]  # latest feed, page 0 then the confirming page 1 (its repeat ends the chain)
    rows = api.fetch("news.world").to_dicts()
    assert {r["title"] for r in rows} == {"yesterday", "convexvalue 26-0", "convexvalue 27-0", "convexvalue 27-1"}


def test_news_with_missing_or_invalid_publication_time_is_dropped_not_stamped_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbb_finance.sources.finnhub import FinnhubSource
    from openbb_finance.sources.futunn import _normalize_news as futu_news

    class NoTime(FinnhubSource):
        def __init__(self) -> None:
            super().__init__(SourceConfig(name="finnhub", enabled=True, api_key="k"))

        async def fetch_news(self, query, limit=None, *, start_date=None, end_date=None):
            return [
                {"date": None, "title": "no time", "url": "https://fh/1", "source": "finnhub"},
                {
                    "date": datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
                    "title": "timed",
                    "url": "https://fh/2",
                    "source": "finnhub",
                },
            ]

        async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
            return await self.fetch_news(None, limit, start_date=start_date, end_date=end_date)

    use(monkeypatch, NoTime())
    rows = api.fetch("news.company", symbol="AAPL", start_date="2026-11-27", end_date="2026-11-27").to_dicts()
    assert [r["title"] for r in rows] == ["timed"]  # the row without an instant is dropped, never stamped "now"
    rows = api.fetch("news.world").to_dicts()
    assert [r["title"] for r in rows] == ["timed"]
    # The adapters themselves return None for a missing / unparseable instant.
    from openbb_finance.sources.finnhub import _parse_datetime

    assert (
        _parse_datetime("") is None and _parse_datetime("garbage") is None and _parse_datetime(1764220800) is not None
    )
    assert futu_news({"title": "T"})["date"] is None and futu_news({"title": "T", "time": "not a time"})["date"] is None


def test_us_class_share_news_asks_fmp_with_its_dash_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live: ``news/stock?symbols=BRK.B`` answers 0 rows, ``symbols=BRK-B`` answers 20."""
    cv = CV([*article(date(2026, 11, 27), 1, "convexvalue")])
    use(monkeypatch, Finnhub([]), cv)
    api.fetch("news.company", symbol="BRK.B", start_date="2026-11-27", end_date="2026-11-27")
    assert cv.calls[0][0] == "BRK-B"


def test_undated_snapshot_sends_no_date_bounds_but_a_dated_query_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """F16 (live 2026-11-28): ``general-latest?from=..&to=..`` answers only that window (61 rows) while the
    undated page holds 250, 189 of them absent from the dated answer. The default must send no bounds."""
    from openbb_finance.sources import convexvalue as cv_module
    from openbb_finance.sources.convexvalue_source import ConvexValueSource

    bodies: list[dict] = []

    async def fake_post(endpoint, body=None):
        b = dict(body or {})
        bodies.append({"endpoint": endpoint.rsplit("/", 1)[-1], **b})
        url = f"https://x/{len(bodies)}"
        return [
            {
                "symbol": None,
                "publishedDate": "2026-11-27T20:00:00-05:00",
                "title": f"t{len(bodies)}",
                "url": url,
                "publisher": "w",
                "site": "x",
                "text": None,
                "image": None,
            }
        ]

    monkeypatch.setattr(cv_module, "_post", fake_post)
    monkeypatch.setenv("CV_API_KEY", "k")
    use(monkeypatch, ConvexValueSource(SourceConfig(name="convexvalue", enabled=True)))
    api.fetch("news.world")  # no dates: the provider's latest page
    first = bodies[0]
    assert first["endpoint"] == "general-latest" and "from" not in first and "to" not in first
    n = len(bodies)
    api.fetch("news.world", end_date="2026-11-27")
    dated = bodies[n]
    assert dated["endpoint"] == "general-latest" and (dated["from"], dated["to"]) == ("2026-11-26", "2026-11-27")
    n = len(bodies)
    api.fetch("news.company")  # market feed, no dates
    feed = next(b for b in bodies[n:] if b["endpoint"] == "stock-latest")
    assert "from" not in feed and "to" not in feed


def test_futu_news_page_with_a_null_entry_keeps_the_valid_articles(monkeypatch: pytest.MonkeyPatch) -> None:
    """F17: one ``null`` in a news list must not cost the page its articles."""

    import httpx
    from openbb_finance.sources.futunn import FutunnSource

    moment = datetime(2026, 11, 27, 10, 0, tzinfo=UTC).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        if "get-flash-list" in str(request.url):
            body = {"code": 0, "data": {"news": [{"title": "flash", "time": moment, "url": "https://f/1"}, None]}}
        else:
            body = {"code": 0, "data": [{"title": "hit", "time": moment, "url": "https://f/2"}, None]}
        return httpx.Response(200, json=body)

    real_init = httpx.AsyncClient.__init__

    class PatchedClient(httpx.AsyncClient):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            real_init(self, *a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", PatchedClient)
    futu = FutunnSource(SourceConfig(name="futunn", enabled=True))
    futu.enabled = True
    use(monkeypatch, futu)
    result = api.fetch("news.world", start_date="2026-11-27", end_date="2026-11-27")
    assert [r.title for r in result.records] == ["flash"]
    gaps = [(g["scope"], g["message"]) for g in result.metadata["coverage"][0]["gaps"]]
    assert gaps == [("malformed rows", "1 non-article entries were dropped")]  # F17: the drop is visible
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-11-27", end_date="2026-11-27")
    assert [r.title for r in result.records] == ["hit"]
    assert result.metadata["coverage"][0]["gaps"][0]["scope"] == "malformed rows"


_REAL_HTTP_CLIENT: list = []  # the pristine httpx.AsyncClient, captured once before any patching


def _futu_with_transport(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    import httpx

    if not _REAL_HTTP_CLIENT:
        _REAL_HTTP_CLIENT.append(httpx.AsyncClient)
    base = _REAL_HTTP_CLIENT[0]
    real_init = base.__init__

    class PatchedClient(base):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            real_init(self, *a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", PatchedClient)
    from openbb_finance.sources.futunn import FutunnSource

    futu = FutunnSource(SourceConfig(name="futunn", enabled=True))
    futu.enabled = True
    use(monkeypatch, futu)


def test_futu_dropped_count_is_per_request_and_world_status_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    """F17: the dropped-entry count belongs to one request (never shared state on the adapter), a
    clean page after a dirty one reports nothing, and a page that answered is ``partial`` not ``failed``."""
    import httpx

    moment = datetime(2026, 11, 27, 10, 0, tzinfo=UTC).isoformat()
    dirty = {"flash": False, "search": False}

    def handler(request: httpx.Request) -> httpx.Response:
        is_flash = "get-flash-list" in str(request.url)
        key = "flash" if is_flash else "search"
        row = {"title": ("flash" if is_flash else "hit"), "time": moment, "url": f"https://f/{key}"}
        items = [row, None] if not dirty[key] else [row]  # first request dirty, then clean
        dirty[key] = True
        return httpx.Response(200, json={"code": 0, "data": {"news": items} if is_flash else items})

    _futu_with_transport(monkeypatch, handler)
    result = api.fetch("news.world", start_date="2026-11-27", end_date="2026-11-27")
    cov = result.metadata["coverage"][0]
    assert [r.title for r in result.records] == ["flash"]
    assert cov["status"] == "partial" and cov["requests"] == 1 and cov["rows"] == 1  # answered, not failed
    assert [(g["scope"], g["message"]) for g in cov["gaps"]] == [
        ("malformed rows", "1 non-article entries were dropped")
    ]
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-11-27", end_date="2026-11-27")
    assert [r.title for r in result.records] == ["hit"]
    assert result.metadata["coverage"][0]["gaps"][0]["scope"] == "malformed rows"  # its own request, reported
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-11-27", end_date="2026-11-27")
    assert result.metadata == {"page": result.metadata["page"]}  # a clean page after a dirty one: nothing carried over


def test_futu_unexpected_data_shape_is_a_failed_request_but_a_no_hit_search_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F25: ``data`` as an object is unsupported (reported); a search with no hit omits ``data`` (valid empty)."""
    import httpx
    from openbb_finance.sources.base import SourceError
    from openbb_finance.sources.futunn import _flash_news_records_of, _news_records_of

    assert _news_records_of({"code": 0}, "x") == [] and _news_records_of({"code": 0, "data": None}, "x") == []
    with pytest.raises(SourceError, match="dict instead of a record list"):
        _news_records_of({"code": 0, "data": {"unexpected": "object"}}, "x")
    with pytest.raises(SourceError, match="no record list under the keys"):
        _flash_news_records_of({"code": 0, "data": {"unexpected": "object"}})
    with pytest.raises(SourceError, match="no record list under the keys"):
        _flash_news_records_of({"code": 0, "data": {}})  # F25: an empty object is no "empty page" either
    # F28: the repository's original search shape (a top-level ``list``) is still read.
    assert _news_records_of({"code": 0, "list": [{"title": "legacy"}]}, "x") == [{"title": "legacy"}]
    with pytest.raises(SourceError, match="dict instead of a record list"):
        _news_records_of({"code": 0, "list": {"not": "a list"}}, "x")
    with pytest.raises(SourceError, match="NoneType instead of a record list"):
        _news_records_of({"code": 0, "list": None}, "x")  # F30: an explicit null container is invalid
    assert _news_records_of({"code": 0, "data": None}, "x") == []  # data: null stays the documented empty answer
    with pytest.raises(SourceError, match="dict instead of a record list"):
        _flash_news_records_of({"code": 0, "data": {"news": {"not": "a list"}}})
    assert _flash_news_records_of({"code": 0, "data": {"data": {"news": []}}}) == []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "data": {"unexpected": "object"}})

    _futu_with_transport(monkeypatch, handler)
    result = api.fetch("news.world", start_date="2026-11-27", end_date="2026-11-27")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["futunn"]
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-11-27", end_date="2026-11-27")
    assert [e["source"] for e in result.metadata["source_errors"]] == ["futunn"]

    # F25 / F28 through the public commands: an empty object is reported; a legacy top-level list is read.
    def handler2(request: httpx.Request) -> httpx.Response:
        if "get-flash-list" in str(request.url):
            return httpx.Response(200, json={"code": 0, "data": {}})
        moment = datetime(2026, 11, 27, 10, 0, tzinfo=UTC).isoformat()
        return httpx.Response(
            200, json={"code": 0, "list": [{"title": "legacy hit", "time": moment, "url": "https://f/l"}]}
        )

    _futu_with_transport(monkeypatch, handler2)
    result = api.fetch("news.world", start_date="2026-11-27", end_date="2026-11-27")
    assert result.records == [] and [e["source"] for e in result.metadata["source_errors"]] == ["futunn"]
    result = api.fetch("news.company", symbol="00700.HK", start_date="2026-11-27", end_date="2026-11-27")
    assert [r.title for r in result.records] == ["legacy hit"] and result.metadata == {"page": result.metadata["page"]}


def test_default_world_snapshot_never_returns_a_row_without_an_instant(monkeypatch: pytest.MonkeyPatch) -> None:
    """F26: the undated snapshot bypasses the window filter; a ``date=None`` article would sort first and
    spend ``limit`` on nothing. Both Futu news paths drop it before the merge."""
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        row = {"title": "undated", "time": "9999-12-31T23:59:59-05:00", "url": "https://f/1"}
        return httpx.Response(200, json={"code": 0, "data": {"news": [row]}})

    _futu_with_transport(monkeypatch, handler)
    result = api.fetch("news.world", limit=1)
    assert result.records == []  # the only row had no valid instant: nothing to return
    assert result.metadata["coverage"][0]["gaps"][0]["scope"] == "malformed rows"


def test_fmp_news_timestamp_that_overflows_in_utc_drops_that_row_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """F18: ``9999-12-31T23:59:59-05:00`` parses but has no UTC representation; it follows the
    no-valid-instant path instead of failing the whole page."""
    from openbb_finance.models._windows import new_york_naive_as_utc

    assert new_york_naive_as_utc("9999-12-31T23:59:59-05:00") is None
    assert new_york_naive_as_utc("9999-12-31T23:59:59+05:00") == datetime(9999, 12, 31, 18, 59, 59, tzinfo=UTC)

    class Overflow(CV):
        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            self.calls.append((symbols, start, end, page, latest))
            if page:
                return []
            return [
                article(date(2026, 11, 27), 1, "convexvalue")[0],
                {
                    **article(date(2026, 11, 27), 2, "convexvalue")[0],
                    "date": new_york_naive_as_utc("9999-12-31T23:59:59-05:00"),
                },
            ]

    cv = Overflow([])
    use(monkeypatch, cv)
    rows = api.fetch("news.company", symbol="AAPL", start_date="2026-11-27", end_date="2026-11-27").to_dicts()
    assert [r["title"] for r in rows] == ["convexvalue 27-0"]  # the overflowed row (date None) is dropped


def test_news_limit_is_forced_and_offset_pages_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """``limit`` cannot be lifted (default 100, cap 500); ``offset`` pages through the merged union."""
    day = date(2026, 11, 27)
    cv = CV([*article(day, 350, "convexvalue")])  # newest-first: 06:00..11:49 (minute i -> 00:00 + i)
    use(monkeypatch, cv)
    first = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat())
    # One routed source: the row cap is safe (no cross-source re-order), so the chain stops at
    # offset + limit rows and the total is unknown; the pages still tile the union exactly once.
    assert len(first.records) == 100 and first.metadata["page"] == {
        "offset": 0,
        "limit": 100,
        "returned": 100,
        "total": None,
        "has_more": True,
    }
    second = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), offset=100)
    assert len(second.records) == 100 and second.metadata["page"]["offset"] == 100
    third = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), offset=200)
    assert third.metadata["page"]["total"] is None  # need = 300 < 350
    last = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), offset=300)
    assert len(last.records) == 50 and last.metadata["page"] == {
        "offset": 300,
        "limit": 100,
        "returned": 50,
        "total": 350,
        "has_more": False,
    }  # need = 400 > 350: the chain ran to its end, so the total is known
    titles = [r.title for r in [*first.records, *second.records, *third.records, *last.records]]
    assert len(set(titles)) == 350  # the four pages tile the union exactly once
    assert (
        api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=None).metadata["page"][
            "limit"
        ]
        == 100
    )
    for bad in ({"limit": 501}, {"limit": 0}, {"offset": -1}, {"offset": True}):
        with pytest.raises(ParameterValidationError):
            api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), **bad)


def test_news_fmp_chain_stops_paging_once_the_page_is_covered(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forced paging saves upstream requests: with ``offset + limit`` = 120 and 250 rows a page, page 0
    alone covers the page — page 1 (the window's lower bound) is never requested."""
    day = date(2026, 11, 27)
    cv = CV([*article(day, 250, "convexvalue")])
    use(monkeypatch, cv)
    result = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=100, offset=20)
    assert [c[3] for c in cv.calls] == [0]  # one source: 250-row page 0 covers offset + limit = 120
    assert len(result.records) == 100 and result.metadata["page"]["total"] is None  # capped at 120 rows
    assert "coverage" not in result.metadata  # the cap is the caller's page boundary, not a gap
    cv.calls.clear()
    api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=500)  # needs 500 > 250/page
    assert [c[3] for c in cv.calls] == [0, 1]  # 500 > 250/page: one continuation page is needed


def test_snapshot_sources_are_taken_whole_and_paged_after_the_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    """F6: a snapshot source that sizes its raw page with ``limit`` before filtering on the window
    would hide the window's rows behind newer out-of-window rows. The library asks for the whole
    (bounded) snapshot and cuts ``[offset, offset + limit)`` after the filter, sort and merge."""
    day = date(2026, 11, 27)

    class RawSnapshot:
        """Behaves like the live adapters: the raw newest-first snapshot is cut to ``limit`` first."""

        name = "futunn"
        enabled = True

        def __init__(self, rows: list[dict]) -> None:
            self.rows = rows
            self.limits: list[int | None] = []

        async def fetch_news(self, query, limit=None, *, start_date=None, end_date=None, keyword=None):
            self.limits.append(limit)
            raw = self.rows if limit is None else self.rows[:limit]
            return [r for r in raw if start_date <= r["date"].astimezone(UTC).date() <= end_date]

    rows = [*article(day - timedelta(days=1), 3, "futunn"), *article(day, 2, "futunn")]  # newest first? no:
    rows = sorted(rows, key=lambda r: r["date"], reverse=True)  # the live snapshot is newest-first
    futu = RawSnapshot(rows)
    use(monkeypatch, futu)
    first = api.fetch("news.company", symbol="00700.HK", start_date=day.isoformat(), end_date=day.isoformat(), limit=1)
    second = api.fetch(
        "news.company", symbol="00700.HK", start_date=day.isoformat(), end_date=day.isoformat(), limit=1, offset=1
    )
    # Only the two in-window rows are visible to the caller; the out-of-window rows never occupy a page.
    assert [r.title for r in first.records] == ["futunn 27-1"] and [r.title for r in second.records] == ["futunn 27-0"]
    assert second.metadata["page"]["has_more"] is False and futu.limits == [None, None]


def test_news_fmp_row_cap_counts_only_in_window_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """F5: the per-source row cap counts rows inside the caller's window. A first upstream page
    holding only out-of-window rows must not end the chain as "capped" with an empty page."""
    day = date(2026, 11, 27)
    # The feed answers with a row *newer* than the window (a provider-side day boundary off by a few
    # hours): newest-first, it does not prove the lower bound was reached, so the chain must go on.
    outside = article(day + timedelta(days=5), 1, "convexvalue")
    inside = article(day, 1, "convexvalue")

    class TwoPages(CV):
        """Page 0: one out-of-window row; page 1: the window's row; page 2: empty."""

        def __init__(self) -> None:
            super().__init__([*outside, *inside])

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            self.calls.append((symbols, start, end, page, latest))
            if page == 0:
                return list(outside)
            if page == 1:
                return list(inside)
            return []

    cv = TwoPages()
    use(monkeypatch, cv)
    result = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=1)
    assert [r.title for r in result.records] == ["convexvalue 27-0"]
    # The cap counts in-window rows only: page 0 (out of window) does not satisfy it, page 1's row does.
    assert [c[3] for c in cv.calls] == [0, 1]
    assert result.metadata["page"] == {"offset": 0, "limit": 1, "returned": 1, "total": None, "has_more": True}


def test_extracted_rows_metadata_reaches_result_metadata() -> None:
    from openbb_finance.models._coverage import ExtractedRows, extraction_metadata

    rows = ExtractedRows([{"a": 1}], {"coverage": [{"source": "x"}]})
    assert list(rows) == [{"a": 1}] and extraction_metadata(rows) == {"coverage": [{"source": "x"}]}
    assert extraction_metadata([{"a": 1}]) == {}


def test_route_helpers_pick_capable_sources_only() -> None:
    from openbb_finance.models.company_news import route_company_news
    from openbb_finance.models.world_news import route_world_news

    class Openbb:
        name = "openbb"
        enabled = True

    registry = Reg(Finnhub([]), CV([]), Futu([]), Openbb())
    assert [s.name for s in route_company_news(registry, "AAPL")] == ["finnhub", "convexvalue"]
    assert [s.name for s in route_company_news(registry, "00700.HK")] == ["futunn"]
    assert [s.name for s in route_company_news(registry, None)] == ["convexvalue"]
    assert [s.name for s in route_world_news(registry)] == ["finnhub", "convexvalue", "futunn"]


# --------------------------------------------------------------------------- #
# Reviewer probes (round 13)
# --------------------------------------------------------------------------- #


def test_single_source_cap_counts_deduped_dated_window_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """F5: the single-source row cap counts rows that survive the window filter and the command's
    identity — two page-0 rows that the merge collapses into one must not end the chain before the
    next page's distinct article."""
    day = date(2026, 11, 27)

    class TwoPages(CV):
        """Page 0: the same article twice (a provider repeat); page 1: a distinct article."""

        def __init__(self) -> None:
            dup = article(day, 1, "convexvalue")[0]
            self.page0 = [dict(dup), dict(dup)]
            self.page1 = article(day, 1, "convexvalue")
            self.page1[0]["title"] = "a distinct article"
            self.page1[0]["url"] = "https://convexvalue/distinct"
            super().__init__(self.page0)

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            self.calls.append((symbols, start, end, page, latest))
            return [dict(r) for r in (self.page0 if page == 0 else self.page1)] if page < 2 else []

    cv = TwoPages()
    use(monkeypatch, cv)
    second = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=1, offset=1)
    assert [r.title for r in second.records] == ["a distinct article"]
    assert [c[3] for c in cv.calls] == [0, 1]  # the duplicate on page 0 did not fill the 2-row need


def test_dateless_news_rows_never_fill_the_row_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """F5 (no-date variant): a page of dateless rows must not satisfy the cap before the next page's
    dated article."""
    day = date(2026, 11, 27)

    class Dateless(CV):
        def __init__(self) -> None:
            self.page0 = [{**article(day, 1, "convexvalue")[0], "date": None}]
            self.page1 = article(day, 1, "convexvalue")
            super().__init__([])

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            self.calls.append((symbols, start, end, page, latest))
            return [dict(r) for r in (self.page0 if page == 0 else self.page1)] if page < 2 else []

    cv = Dateless()
    use(monkeypatch, cv)
    first = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=1)
    assert [r.title for r in first.records] == ["convexvalue 27-0"]
    assert [c[3] for c in cv.calls] == [0, 1]


def test_a_budget_spent_on_the_last_successful_request_is_not_a_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F5: ``has_more`` must reflect a read that was actually cut short. A budget that reaches zero
    while the chain completes normally is a complete read (total known, no gap)."""
    day = date(2026, 11, 27)
    cv = CV([*article(day, 5, "convexvalue")])  # page 0 + an empty page 1
    use(monkeypatch, cv)
    from openbb_finance.models import _paging as paging

    original = paging.NewsBudget

    class Exactly(original):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.requests = 2  # one data page + the empty page that proves the end

    monkeypatch.setattr(paging, "NewsBudget", Exactly)
    # limit 10 > the 5 rows available: the row cap never fires and the chain runs to its real end.
    result = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=10)
    assert len(result.records) == 5
    assert result.metadata["page"]["total"] == 5  # the read completed: the count is known
    assert "coverage" not in result.metadata  # nothing was truncated


def test_a_refused_source_is_a_coverage_gap_not_only_a_source_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4: a source refused by the request budget must appear in ``coverage`` with its own scope —
    ``source_errors`` alone does not tell a caller which dates or snapshot were never read."""
    day = date(2026, 11, 27)

    class ChargingFutu(Futu):
        """A snapshot source reserves its one request before the HTTP dispatch, like the real adapter."""

        async def fetch_world_news(self, limit=None, start_date=None, end_date=None):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_world_news(limit, start_date, end_date)

    class ChargingCV(CV):
        """The FMP adapter reserves a request per page too."""

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_news_page(symbols, start=start, end=end, page=page, latest=latest)

        async def fetch_world_news_page(self, *, start, end, page):
            from openbb_finance.models._paging import charge_active

            charge_active()
            return await super().fetch_world_news_page(start=start, end=end, page=page)

    # World news reads the general-latest feed: page 0 carries the rows, page 1 is empty (2 requests).
    cv = ChargingCV([], latest_rows=article(day, 2, "convexvalue"))
    futu = ChargingFutu([*article(day, 1, "futunn")])
    use(monkeypatch, cv, futu)
    from openbb_finance.models import _paging as paging
    from openbb_finance.models import world_news

    original = paging.NewsBudget

    class Tight(original):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.requests = 2  # FMP's two pages use it up; the snapshot source is refused

    # The command module imported the class by name: patch it there, not only in the module.
    monkeypatch.setattr(world_news, "NewsBudget", Tight)
    # news.world routes every configured source, so a refused one is a real case.
    result = api.fetch("news.world", start_date=day.isoformat(), end_date=day.isoformat())
    assert [r.source for r in result.records] == ["convexvalue", "convexvalue"]  # the answered source is kept
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
    scopes = [g["scope"] for entry in result.metadata["coverage"] for g in entry["gaps"]]
    assert any("futunn" in scope or "request" in scope for scope in scopes), scopes


def test_a_stopped_news_chain_leaves_the_total_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """F2: a 429 on a continuation page stops the source, but the window was cut mid-read: the page
    must not publish a definite total."""
    day = date(2026, 11, 27)

    class Stopped(CV):
        """Page 0 has one row; page 1 answers 429 (the source stops there)."""

        def __init__(self) -> None:
            super().__init__(article(day, 1, "convexvalue"))

        async def fetch_news_page(self, symbols, *, start, end, page, latest=False):
            self.calls.append((symbols, start, end, page, latest))
            if page == 0:
                return [dict(r) for r in self.rows]
            raise SourceHttpError("HTTP 429", status_code=429)

    cv = Stopped()
    use(monkeypatch, cv)
    result = api.fetch("news.company", start_date=day.isoformat(), end_date=day.isoformat(), limit=50)
    assert len(result.records) == 1  # the row read before the stop is kept
    assert [c[3] for c in cv.calls] == [0, 1]  # nothing was narrowed or retried
    assert result.metadata["page"]["total"] is None and result.metadata["page"]["has_more"] is True
    assert any("429" in e["message"] for e in result.metadata["source_errors"])
