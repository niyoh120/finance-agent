"""OpenBB finance: a library of finance data commands for AI-written code.

Import ``openbb_finance.api`` for ``list_commands`` / ``describe`` / ``fetch``
/ ``afetch``. Commands are the Fetchers under :mod:`openbb_finance.models`
decorated with ``@command``; importing this package loads them. Per-source
configuration lives in ``openbb_finance.toml`` (see ``config.py``).
"""

from __future__ import annotations

from openbb_finance import api as _api
from openbb_finance import commands as _commands
from openbb_finance.errors import ErrorDetail, FinanceError, ParameterValidationError, QueryError

__all__ = ["ErrorDetail", "FinanceError", "ParameterValidationError", "QueryError", "api"]


def _register_builtin_hooks() -> None:
    """Wire the command metadata/reference hooks that depend on library internals."""

    def _screener_reference(_fetcher):
        from openbb_finance.sources.tradingview import stock_fields_catalog, tvscreener_version

        fields = stock_fields_catalog()
        return {
            "kind": "tradingview_stock_fields",
            "tvscreener_version": tvscreener_version(),
            "count": len(fields),
            "fields": [{"name": name, "label": label} for name, label in fields],
        }

    _api.register_reference("equity.screener", _screener_reference)

    _api.CONDITIONAL_REQUIREMENTS.update(
        {
            "derivatives.options.chain": {
                "expiration": "Optional. Mutually exclusive with the DTE window; when omitted the window mode "
                "applies (dte_min/dte_max, defaulting to 0–45).",
                "dte_min": "Optional DTE window lower bound (default 0). Mutually exclusive with expiration.",
                "dte_max": "Optional DTE window upper bound (default 45). Mutually exclusive with expiration.",
            },
            "equity.screener": {
                "filters": "At least one predicate (price/volume/market_cap/rsi/sector/filters) is required.",
            },
            "derivatives.options.historical": {
                "start_date": "Required.",
                "end_date": "Required.",
            },
            "derivatives.options.daily": {
                "date": "One of date/start_date/end_date is required.",
            },
            "economy.indicators": {
                "country": "symbol='main' accepts at most one country.",
            },
        }
    )

    _api.COMMAND_NOTES.update(
        {
            "derivatives.options.chain": [
                "Schwab is the only contract-set source (SCHWAB_API_BASE_URL required); "
                "ConvexValue only fills missing fields.",
                "A ConvexValue enrichment failure returns the Schwab rows and is listed in metadata.source_errors.",
            ],
            "derivatives.options.query": [
                "Result columns are dynamic (SQL output); empty strings are meaningful values and preserved.",
                "Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.",
            ],
            "economy.indicators": [
                "China uses AKShare (GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI); other countries use EconDB.",
                "Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.",
            ],
            "economy.cpi": [
                "China uses AKShare; other countries use the OECD provider "
                "(country accepts comma-separated names and 'all').",
            ],
            "economy.gdp.nominal": [
                "China uses AKShare; other countries use the OECD provider "
                "(country accepts comma-separated names and 'all').",
            ],
            "economy.available-indicators": [
                "Static China catalogue plus the EconDB catalogue; when EconDB fails the static part is returned.",
            ],
            "futures.search": [
                "CFFEX directory is unavailable on tdx; CFFEX searches fall back to akshare by Chinese product name.",
            ],
            "news.company": [
                "US tickers query Finnhub (FINNHUB_API_KEY) and FMP through ConvexValue (CV_API_KEY); both tag "
                "articles with the security (match=symbol). HK/CN codes are searched on Futu by their plain digits "
                "(00700.HK -> 00700, 000001.XSHE -> 000001) and flagged match=keyword: the echoed query code is "
                "dropped from `symbols`. Without `symbol` the whole-market FMP stock news feed is returned "
                "(match=market_feed).",
                "Whole-row union: the same UTC publication day + the same full title is one article (URLs are "
                "no identity here: one link can carry different articles) and the row of the first source (finnhub, "
                "convexvalue, futunn) survives with every field; `_meta.duplicates` lists the sources it absorbed. A "
                "shared title prefix alone is not a duplicate. `publisher` is the outlet, `source` the data vendor.",
                "Dates are UTC publication days, closed on both ends. With a symbol: a missing start_date means the "
                "week ending on end_date (or UTC today). Without a symbol (market feed): no date at all returns the "
                "provider's latest page whole; a lone end_date D asks for D's whole UTC day. Forced paging: `limit` "
                "defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through the merged "
                "union; _meta.page carries offset/limit/returned/total/has_more. Finnhub/Futu serve a current snapshot "
                "filtered on the window; "
                "FMP pages newest-first from page=0 and narrows the window when the page cap or a cursor stall "
                "leaves dates uncovered (a request failure is a gap, never narrowed); uncovered dates are reported "
                "in metadata.coverage and source_errors.",
            ],
            "news.world": [
                "Finnhub general headlines + FMP general news (ConvexValue) + Futu Chinese flash news. The same "
                "effective http(s) article URL is one article: finnhub wins, then convexvalue, then futunn; rows "
                "without a valid URL are all kept (a shared title alone is no identity: titles are translated).",
                "Dates are UTC publication days, closed on both ends; a lone end_date D asks for D's whole UTC "
                "day (every source here is a current snapshot), and no date at all returns the providers' latest "
                "pages whole (the live first pages hold mostly the previous UTC day). Forced paging: `limit` "
                "defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through; _meta.page "
                "carries offset/limit/returned/total/has_more. `limit` applies after the merge; snapshot sources "
                "are taken whole and paged after it; one invocation issues at most 400 upstream page requests.",
            ],
            "economy.calendar": [
                "source=auto: FMP economic calendar (ConvexValue) and Futu economic data as a whole-row union; the "
                "same UTC minute + normalized region + full indicator name keeps the FMP row (translations differ: "
                "both rows stay; rows of one source merge only when identical). source=convexvalue or futunn: that "
                "source only; it is QUERY_ERROR when it is not configured or no request succeeds, and rows plus "
                "metadata.coverage when some requests succeed.",
                "country is optional: normalized to an ISO code, mapped to Futu's nation, and rows are filtered on "
                "their real region (Futu returns CN, HK and TW together). Dates are UTC days, closed on both ends, "
                "default UTC today. FMP keeps speeches, holidays and pending releases (actual null); a real 0 is "
                "data. FMP is read in <=7-day segments (the endpoint does not paginate: a page repeating the "
                "previous one is the end); Futu along its cursor to the last page, and without `country` the "
                "combined answer is checked against one chain per nation code (missing regional events are "
                "added). Failed segments, pages or region chains are reported in metadata.coverage (source, date "
                "range, page, region) and source_errors. Forced paging: `limit` defaults to 500 (cap 2000) and "
                "cannot be lifted, `offset` (at most 2000) pages through; the FMP segments are read in date "
                "order only as far as offset + limit dated rows that pass the country filter, and one "
                "invocation issues at most 400 upstream page requests (a visible gap beyond).",
            ],
            "stocks.earnings-calendar": [
                "market=us: FMP earnings calendar (ConvexValue) filtered by listing venue via available-exchanges "
                "and profile.exchange (class shares and unknown dotted codes only, looked up concurrently); "
                "US-listed ADRs stay, suffixed foreign listings (GRG.L, 0700.HK) are dropped. "
                "US class shares use the dotted form: symbol=BRK.B matches FMP BRK-B and is output as BRK.B.",
                "market=hk / cn: Futu earnings calendar by listing market, read in <=7-day segments (longer "
                "windows are silently truncated upstream) with the segment's pages fetched concurrently; codes "
                "keep their suffix and leading zeros (00700.HK, 000001.XSHE); name, pub_type (raw code), "
                "change_ratio and change_price are Futu's; EPS/revenue fields are null.",
                "Dates are report dates as the provider publishes them (inclusive): none = UTC today, one end = "
                "that day. Forced paging: `limit` defaults to 200 (cap 1000) and cannot be lifted, `offset` (at "
                "most 1000) pages through; with sort_by=report_date the upstream is read in date order only as "
                "far as offset + limit rows that pass the symbol filter, and a Futu segment is never cut by row "
                "count (upstream order is not the final sort key). One invocation issues at most 400 upstream "
                "page requests: beyond that the read stops with a visible gap and the rows read so far. "
                "FMP is read in <=7-day segments from page=0 to the empty page (a page repeating the previous "
                "one stops the chain and is reported as a gap); rows are de-duplicated, sorted by report date "
                "then standard symbol (asc by default; sort_dir applies to the primary key). A zero-success "
                "source is QUERY_ERROR; partial failures return the rows plus metadata.coverage naming the "
                "failed report-date ranges; a row with "
                "an invalid report date or a non-numeric cell (N/A) never fails the command (null / dropped).",
            ],
        }
    )


_commands._ensure_models_loaded()
_register_builtin_hooks()
