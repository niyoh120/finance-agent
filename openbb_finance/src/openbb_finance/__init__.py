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
                "China uses AKShare (GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI); FMP-exclusive US single series "
                "(30YearFixedRateMortgageAverage, 15YearFixedRateMortgageAverage) use ConvexValue; other "
                "countries use EconDB.",
                "Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.",
                "source=auto (default): China -> AKShare; an FMP-exclusive US single series without "
                "frequency/transform (30YearFixedRateMortgageAverage, 15YearFixedRateMortgageAverage) -> "
                "ConvexValue economic-indicators; everything else -> EconDB.",
                "source=convexvalue: any single FMP series name, US only (country=US or omitted), refuses "
                "main, multiple indicators and frequency/transform. Rows are requested by name: date/name/value "
                "map to the standard record with country=US, source=convexvalue, zeros kept. Without dates the "
                "upstream's latest stretch is read; with dates at most 360 days per segment (a lone end_date "
                "looks back 365 days), de-duplicated by date and series.",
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
                "kind=press-releases reads FMP news/press-releases (symbols) or news/press-releases-latest "
                "(no symbol) through ConvexValue only, with the same UTC window, de-duplication and forced "
                "paging as the default route.",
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
                "category=forex / crypto read FMP news/<category> (dated, symbols = the pair, e.g. EURUSD / "
                "BTCUSD) through ConvexValue only; without a symbol they read news/<category>-latest. "
                "category=articles reads FMP's editorial "
                "fmp-articles (ConvexValue only): date/link/content/author/image/site map to the "
                "publication time, URL, body, author, image and publisher, source=convexvalue. The article "
                "feed ignores upstream dates: pages are read into history and filtered locally on the UTC day; "
                "an offset-free stamp is America/New_York for this stream; the feed is not window-narrowed.",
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
            "equity.earnings-calendar": [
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
            "equity.filings": [
                "symbol or cik (mutually exclusive) reads sec-filings-search/{symbol,cik}: every form type, "
                "filtered locally by form_type. Without a security: form_type -> sec-filings-search/form-type, "
                "has_financials=True -> sec-filings-financials, neither -> sec-filings-8k. The financial-"
                "disclosures stream is mutually exclusive with form_type.",
                "Dates are UTC closed intervals on the acceptance day (acceptedDate): a lone to_date=D looks "
                "back 365 days with a security and 90 days without (from = D-(W-1)); a lone from_date reads to "
                "UTC today. filing_date is the filing calendar day and may fall outside the window.",
                "accepted_date / filing_date keep date precision; accepted_at carries the full upstream instant "
                "(null for a date-only row). An offset-free upstream stamp is read as UTC by convention; an "
                "explicit offset is honoured.",
                "Single-entity (symbol/cik) lists: limit None (default) reads everything within the budget. "
                "Cross-market (form-type / financials / 8-K): forced paging, limit defaults to 200 (cap 1000), "
                "offset 0..1000, _meta.page = {offset, limit, returned, total, has_more}. Pages are read from "
                "page 0 (request size 100 per security, 200 cross-market), filtered and de-duplicated, sorted "
                "once and sliced at "
                "[offset, offset+limit). Only sort_by=accepted_date desc (the endpoint's own order) stops early; "
                "other sorts read to the empty page. An explicit page is the raw upstream page (mutually "
                "exclusive with offset > 0) and is recorded in _meta (upstream_page, upstream_page_size, "
                "omitted_on_page). Every main request failing is QUERY_ERROR; partial failures keep the rows "
                "read with metadata.coverage and total=null.",
            ],
            "government.trades": [
                "chamber=senate (default) / house / all. With symbol: each chamber's *-trades endpoint (request "
                "size 100). Without symbol: each chamber's *-latest feed (fixed 250 rows/page; the *-trades "
                "endpoints answer 502 without a symbol). Each chamber is paged on its own, rows carry chamber, "
                "the merged list is sorted and limit/offset is applied once.",
                "chamber=all with a symbol: global continuation — without page, limit 1..1000 and offset "
                "0..1000 slice the complete merged order (_meta.page); limit=None keeps the per-symbol default "
                "list within the request budget (offset must be 0). A single chamber with a symbol keeps "
                "limit=None = read everything. Without symbol the feed is forced-paged (default 200, cap 1000).",
                "An explicit page is the raw upstream page read from every selected chamber; _meta records "
                "upstream_page, chamber_page_size and omitted_on_page (valid rows the global limit dropped "
                "after the merge sort). Only sort_by=disclosure_date desc stops early. date is the transaction "
                "day; disclosure_date, link and capital_gains_over_200_usd are kept.",
            ],
            "equity.insider-trading": [
                "symbol and/or reporting_cik: insider-trading/search paged from page 0 (request size 100) to "
                "the empty page; after (inclusive; transaction day, filing day as the fallback) and "
                "transaction_type are applied locally on every page before counting. url -> filing_url, "
                "companyCik -> company_cik.",
                "reporting_name (mutually exclusive with reporting_cik): the reporting-name directory is read "
                "once (the endpoint ignores page), exact matches come first, at most 10 distinct CIKs are "
                "queried through search and the rest are reported as a coverage gap; symbol narrows the trades.",
                "No selector: insider-trading/latest (forced paging, default 200, cap 1000). statistics=True "
                "requires symbol, refuses the trade filters, and sorts by year then quarter. An explicit page "
                "is allowed only for a single-stream route (symbol or reporting_cik alone).",
            ],
            "equity.fundamental.ratios": [
                "period=annual (default) / quarter read ratios; period=ttm reads ratios-ttm (one row): the "
                "TTM suffix is stripped onto the standard field names (netIncomePerEBTTTM -> net_income_per_ebt), "
                "fiscal_period=TTM and the period end is left empty because the endpoint prints none.",
            ],
            "index.available": [
                "tickflow universe first, then the ConvexValue index-list (429 rows live) as the fallback; the "
                "static catalogue is merged by symbol in both cases.",
            ],
            "equity.search": [
                "mode=search (default): schwab -> tdx -> tickflow -> eastmoney -> akshare -> ConvexValue "
                "(search-symbol with is_symbol, else search-name; one page, capped at 500 rows upstream; a blank "
                "keyword skips CV without a request). The first source with results wins and keeps its "
                "relevance order; limit/offset slice that order. When ConvexValue wins, a full page "
                "(upstream cap 500) answers with total=null and has_more only meaning more rows are "
                "readable from that snapshot.",
                "mode=directory: the ConvexValue stock-list snapshot (96k rows live) fetched once, filtered "
                "locally on the keyword (is_symbol: symbol prefix/exact; else substring on symbol or name; "
                "empty keyword = the whole directory), sorted by symbol then name and paged with offset/limit "
                "(limit=None = to the end; _meta.page carries the exact total).",
            ],
            "etf.search": [
                "mode=search (default): Eastmoney only, relevance order, limit/offset slice it. "
                "mode=directory: the ConvexValue etf-list snapshot (17k rows live) fetched once, filtered on "
                "symbol/name, sorted by symbol then name and paged with offset/limit.",
            ],
            "equity.fundamental.metrics": [
                "period=annual (default) / quarter read key-metrics; period=ttm reads key-metrics-ttm (one row, "
                "TTM suffix stripped onto the standard names, fiscal_period=TTM, period end empty). The CV "
                "misspelling researchAndDevelopementToRevenue is mapped onto research_and_development_to_revenue.",
            ],
            "equity.fundamental.income-growth": [
                "income-statement-growth, period=annual (default) / quarter; the endpoint is not paged server-side.",
            ],
            "equity.fundamental.balance-growth": [
                "balance-sheet-statement-growth, period=annual (default) / quarter; the upstream "
                "reportedCurrency maps onto the standard currency field.",
            ],
            "equity.fundamental.cash-growth": [
                "cash-flow-statement-growth, period=annual (default) / quarter; the upstream 'Activites' "
                "spellings of four activity keys are corrected.",
            ],
            "equity.fundamental.reported": [
                "statement_type=income / balance (default) / cash / full select the *-as-reported endpoint "
                "(financial-statement-full-as-reported for full); period=annual / quarter. The result schema is "
                "dynamic: the filing's data columns are flattened onto the record and 0, 0.0, False and null "
                "each keep their value and type; the standard header (period_ending, fiscal_period, "
                "fiscal_year) comes from the row and wins on a key collision. A row without the header is "
                "dropped and reported in source_errors.",
            ],
            "equity.fundamental.revenue-geographic": [
                "revenue-geographic-segmentation (structure=flat), period=annual / quarter: one row per period "
                "and region (the 'Segment' suffix is removed); null revenues are skipped, 0 is kept.",
            ],
            "equity.fundamental.revenue-segment": [
                "revenue-product-segmentation (structure=flat), period=annual / quarter: one row per period "
                "and business line; null revenues are skipped, 0 is kept.",
            ],
            "equity.fundamental.historical-eps": [
                "earnings, keeping the records disclosed as of UTC today: report date today or earlier and "
                "epsActual or revenueActual a valid number (an actual EPS of 0 counts). Estimate-only rows and "
                "future report dates belong to equity.earnings-calendar and are filtered before sorting.",
            ],
            "equity.fundamental.transcript": [
                "earning-call-transcript. With year and quarter both given the transcript is read directly; "
                "otherwise the earning-call-transcript-dates directory is read once and the latest entry along "
                "the given dimension is used. An empty directory or no match is an empty success; a fully "
                "specified period is never replaced.",
            ],
            "equity.profile": [
                "exactly one of symbol (profile) or cik (profile-cik); view=sec reads sec-profile instead "
                "(registrantName -> legal_name, isActive -> entity_status, fiftyTwoWeekRange/price range -> "
                "year_low/year_high), keeping the registry identifiers and filing links.",
            ],
            "equity.peers": ["stock-peers, sorted by market cap descending; limit truncates locally."],
            "equity.executives": ["key-executives; limit truncates locally."],
            "equity.compensation": [
                "governance-executive-compensation; year=-1 (default) keeps the most recent year, 0 keeps every "
                "year (sorted by year desc), otherwise that year. accepted_date is read as UTC.",
            ],
            "equity.employees": [
                "historical-employee-count (the history, optionally bounded by start_date/end_date on the "
                "report period, newest first); latest=True reads employee-count and keeps only the newest "
                "reporting period.",
            ],
            "equity.market-cap": [
                "symbol without dates: market-capitalization (latest snapshot). symbol with dates: "
                "historical-market-capitalization in <=1825-day segments (a lone end_date looks back 1825 days, "
                "a lone start_date reads to today, de-duplicated by date). symbols=[...]: "
                "market-capitalization-batch (explicit multi-symbol snapshot; history is single-symbol only).",
            ],
            "equity.share-statistics": [
                "symbol: shares-float (one row). Without symbol: the whole-market shares-float-all snapshot "
                "(1000 rows/page, read to the empty page, sorted by symbol) paged locally with offset/limit "
                "(default 200, cap 1000; the server-paginated feed's offset bound is 0..1000). free_float is the "
                "percentage as published (e.g. 99.88).",
            ],
            "equity.lookup": [
                "exactly one of cik / cusip / isin / symbol selects search-cik / search-cusip / search-isin / "
                "search-exchange-variants. Output: the security code, standard name and whichever identifiers "
                "the endpoint provides; CIK/CUSIP/ISIN keep their leading zeros.",
            ],
            "equity.ownership.institutional": [
                "institutional-ownership/symbol-positions-summary. year/quarter select the 13F period; both "
                "omitted = the most recent ended UTC quarter, only one given is a parameter error (the "
                "endpoint answers 502 for a half-specified period). ownership_percent* are normalized fractions.",
            ],
            "equity.ownership.holders": [
                "institutional-ownership/extract-analytics/holder, paged (request size 100), sorted and sliced "
                "at [offset, offset+limit) (default 200, cap 1000). Percent fields are normalized fractions; "
                "a real 0 is kept.",
            ],
            "equity.ownership.form-13f": [
                "institutional-ownership/extract by institution CIK and period. Any period dimension missing "
                "(none, year alone, or quarter alone) resolves against institutional-ownership/dates first and "
                "takes the latest match along the given dimension — never a calendar guess. Paged (upstream 30 "
                "rows/page) and sliced with offset/limit. Rows follow the standard 13F holding record "
                "(Form13FHRData: issuer name/CUSIP, security class, shares, value, option type, put/call) with the "
                "filing's identifiers (institution CIK/name, period end, acceptance stamp) as extensions.",
            ],
            "equity.ownership.filings": [
                "Default: institutional-ownership/latest (13F-HR filings, forced paging; symbol or cik "
                "optional; institutions without a ticker are listed). dates=True requires cik and reads "
                "institutional-ownership/dates, optionally filtered by year and/or quarter (newest first).",
            ],
            "etf.info": ["etf/info: issuer, AUM, NAV, expense ratio (percent points as published), holdings count."],
            "etf.countries": [
                "etf/country-weightings: the queried ETF is attached to every row and '99.5%' becomes 0.995.",
            ],
            "etf.equity-exposure": [
                "etf/asset-exposure: input a stock, output the ETFs that hold it (the reverse of etf.holdings); "
                "weight is a normalized fraction and 0 is kept.",
            ],
            "etf.nport-disclosure": [
                "funds/disclosure. With year and quarter both given the holdings are read directly; otherwise "
                "the funds/disclosure-dates directory is read once and the latest match along the given "
                "dimension (year) is used. symbol accepts a fund ticker or a numeric CIK. The fund, period and "
                "holding identifiers (cusip/isin/lei) are kept; weight is the normalized pctVal.",
            ],
            "index.constituents": [
                "symbol=sp500 (default) / nasdaq / dowjones -> <index>-constituent; historical=True -> "
                "historical-<index>-constituent, keeping added/removed symbols, the event date and the reason "
                "(a pure removal still has a symbol). The snapshot is sorted locally and paged with "
                "offset/limit (_meta.page carries the exact total).",
            ],
            "economy.treasury-rates": [
                "treasury-rates in <=90-day closed segments (a lone end_date looks back 90 days, a lone "
                "start_date reads to today, no dates = the latest stretch), de-duplicated by date, newest "
                "first. Every rate is a fraction (4.94% -> 0.0494); a real 0 stays 0.",
            ],
            "economy.yield-curve": [
                "treasury-rates for the requested date or, when that day has no observation, the latest "
                "earlier trading day; the actual observation date is returned on every row. date defaults to "
                "the latest available trading day. rate is a fraction; a missing tenor is null.",
            ],
            "economy.risk-premium": [
                "market-risk-premium: the whole snapshot (174 countries live) read once, optionally filtered by "
                "country (case-insensitive exact name), sorted and paged locally with offset/limit. Premiums "
                "are percent points as published.",
            ],
        }
    )


_commands._ensure_models_loaded()
_register_builtin_hooks()
