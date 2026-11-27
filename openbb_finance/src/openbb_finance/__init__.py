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
from openbb_finance.sources import futunn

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
            "economy.available_indicators": [
                "Static China catalogue plus the EconDB catalogue; when EconDB fails the static part is returned.",
            ],
            "futures.search": [
                "CFFEX directory is unavailable on tdx; CFFEX searches fall back to akshare by Chinese product name.",
            ],
            "news.company": [
                "Multi-source aggregation; finnhub requires FINNHUB_API_KEY. "
                "Sources without the capability are skipped.",
                "limit is a total across the merged result; each source is asked for its maximum page "
                f"(finnhub: one page of all records, futunn: size {futunn._COMPANY_NEWS_MAX_PAGE_SIZE} "
                "which is the endpoint maximum).",
            ],
            "news.world": [
                "Multi-source aggregation; sources without the capability are skipped. "
                "limit is a total across the merged result; each source is asked for its maximum page "
                f"(finnhub: one page of all records, futunn: pageSize {futunn._WORLD_NEWS_MAX_PAGE_SIZE}).",
            ],
        }
    )


_commands._ensure_models_loaded()
_register_builtin_hooks()
