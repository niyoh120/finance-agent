"""Row schemas: the standard ``Data`` model every CV endpoint's records are validated into.

Imported by the command discovery scan (``openbb_finance.commands._ensure_models_loaded``) after
the model modules, this registers each endpoint's model with :data:`openbb_finance.models._fmp.ROW_SCHEMAS`
so the shared shape check (:func:`openbb_finance.models._fmp.payload_rows`) validates each row
against it *before the page counts as success*. A row the model cannot validate is a malformed row
and goes through the mixed-page mechanism (the valid rows of the page are kept, the hole is named);
before this, one bad value failed the whole page at modelling time.

Keyed by CV path prefix, longest match first. The model's own ``validation_alias`` names the
upstream keys (camelCase), so a schema never drifts from the model it validates into.

Endpoints whose records are *not* modelled one-to-one (directories, the as-reported statements with
their dynamic ``data`` column, lookup lists) rely on ``KEY_FIELDS`` alone or on a dedicated schema
declared here.
"""

from __future__ import annotations

from openbb_finance.models._fmp import (
    ROW_SCHEMAS,
    DirectoryRow,
    ReportedHeader,
    TranscriptRow,
)

# -- ETF / funds ----------------------------------------------------------------------------- #
from openbb_finance.models.analyst_estimates import FinanceAnalystEstimatesData

# -- fundamentals ---------------------------------------------------------------------------- #
from openbb_finance.models.balance_sheet_statement import FinanceBalanceSheetData
from openbb_finance.models.cash_flow_statement import FinanceCashFlowData

# -- SEC / trades / news --------------------------------------------------------------------- #
from openbb_finance.models.company_filings import FinanceFilingsData
from openbb_finance.models.earnings_history import FinanceHistoricalEpsData

# -- economy / index ----------------------------------------------------------------------- #
from openbb_finance.models.economic_indicators import FinanceEconomicIndicatorsData

# -- ownership / 13F ------------------------------------------------------------------------- #
from openbb_finance.models.equity_ownership import (
    FinanceFiling13FData,
    FinanceForm13FData,
    FinanceHoldersData,
    FinanceInstitutionalOwnershipData,
)

# -- equity reference ------------------------------------------------------------------------ #
from openbb_finance.models.equity_reference import (
    FinanceCompensationData,
    FinanceEmployeesData,
    FinanceExecutivesData,
    FinanceLookupData,
    FinanceMarketCapData,
    FinancePeersData,
    FinanceProfileData,
    FinanceShareStatisticsData,
)
from openbb_finance.models.etf_holdings import FinanceEtfHoldingsData
from openbb_finance.models.etf_reference import (
    FinanceEtfCountriesData,
    FinanceEtfExposureData,
    FinanceEtfInfoData,
    FinanceNportData,
)
from openbb_finance.models.etf_sectors import FinanceEtfSectorsData
from openbb_finance.models.financial_ratios import FinanceFinancialRatiosData
from openbb_finance.models.fundamental_growth import (
    FinanceBalanceGrowthData,
    FinanceCashGrowthData,
    FinanceIncomeGrowthData,
)
from openbb_finance.models.fundamental_metrics import FinanceKeyMetricsData
from openbb_finance.models.government_trades import FinanceGovernmentTradesData
from openbb_finance.models.income_statement import FinanceIncomeStatementData
from openbb_finance.models.index_economy import (
    FinanceIndexConstituentsData,
    FinanceRiskPremiumData,
    FinanceTreasuryRatesData,
)
from openbb_finance.models.insider_trading import FinanceInsiderTradingData
from openbb_finance.models.revenue_segments import FinanceRevenueGeographicData, FinanceRevenueSegmentData

ROW_SCHEMAS.update(
    {
        # directories (the symbol is the record; an ill-typed one is a malformed entry)
        "stock-list": DirectoryRow,
        "etf-list": DirectoryRow,
        "index-list": DirectoryRow,
        # TTM variants print the standard fields suffixed TTM: the fetcher strips the suffix before
        # the model sees them, so the schema is judged after that transform (exact names, so the plain
        # statement schemas never claim them).
        "key-metrics-ttm": FinanceKeyMetricsData,
        "ratios-ttm": FinanceFinancialRatiosData,
        # economy / index
        "economic-indicators": FinanceEconomicIndicatorsData,
        "treasury-rates": FinanceTreasuryRatesData,
        "market-risk-premium": FinanceRiskPremiumData,
        "sp500-constituent": FinanceIndexConstituentsData,
        "nasdaq-constituent": FinanceIndexConstituentsData,
        "dowjones-constituent": FinanceIndexConstituentsData,
        "historical-sp500-constituent": FinanceIndexConstituentsData,
        "historical-nasdaq-constituent": FinanceIndexConstituentsData,
        "historical-dowjones-constituent": FinanceIndexConstituentsData,
        # equity reference
        "governance-executive-compensation": FinanceCompensationData,
        "historical-employee-count": FinanceEmployeesData,
        "employee-count": FinanceEmployeesData,
        "key-executives": FinanceExecutivesData,
        "search-cik": FinanceLookupData,
        "search-cusip": FinanceLookupData,
        "search-isin": FinanceLookupData,
        "search-exchange-variants": FinanceLookupData,
        "historical-market-capitalization": FinanceMarketCapData,
        "market-capitalization": FinanceMarketCapData,
        "market-capitalization-batch": FinanceMarketCapData,
        "stock-peers": FinancePeersData,
        "profile": FinanceProfileData,
        "profile-cik": FinanceProfileData,
        "sec-profile": FinanceProfileData,
        "shares-float": FinanceShareStatisticsData,
        "shares-float-all": FinanceShareStatisticsData,
        # ownership / 13F
        # ``institutional-ownership/dates`` / ``earning-call-transcript-dates`` have no schema here on
        # purpose: the fetchers' period resolvers read the directory *whole* (valid, malformed and
        # empty entries) to tell "nothing filed" from "a malformed directory" from "a mixed page".
        "institutional-ownership/latest": FinanceFiling13FData,
        "institutional-ownership/extract": FinanceForm13FData,
        "institutional-ownership/extract-analytics/holder": FinanceHoldersData,
        "institutional-ownership/symbol-positions-summary": FinanceInstitutionalOwnershipData,
        # fundamentals
        "balance-sheet-statement": FinanceBalanceSheetData,
        # The TTM variants print the standard fields suffixed TTM; the fetchers strip the suffix inside
        # the shape check (transform), so the same models judge the normalized rows.
        "income-statement-ttm": FinanceIncomeStatementData,
        "balance-sheet-statement-ttm": FinanceBalanceSheetData,
        "cash-flow-statement-ttm": FinanceCashFlowData,
        "cash-flow-statement": FinanceCashFlowData,
        "income-statement": FinanceIncomeStatementData,
        "key-metrics": FinanceKeyMetricsData,
        "ratios": FinanceFinancialRatiosData,
        "income-statement-growth": FinanceIncomeGrowthData,
        "balance-sheet-statement-growth": FinanceBalanceGrowthData,
        "cash-flow-statement-growth": FinanceCashGrowthData,
        "revenue-geographic-segmentation": FinanceRevenueGeographicData,
        "revenue-product-segmentation": FinanceRevenueSegmentData,
        "earnings": FinanceHistoricalEpsData,
        # The transcript body *is* the record: a missing or non-text ``content`` is a malformed row
        # (the standard model would only fail it at modelling time).
        "earning-call-transcript": TranscriptRow,
        # As-reported statements: the standard header under the upstream's keys + the dynamic column.
        # As-reported statements: flattened inside the shape check; the header is judged by the
        # dedicated header schema (the dynamic columns never enter the model's alias validation —
        # they are validated as finite metrics by the flatten step itself).
        "income-statement-as-reported": ReportedHeader,
        "balance-sheet-statement-as-reported": ReportedHeader,
        "cash-flow-statement-as-reported": ReportedHeader,
        "financial-statement-full-as-reported": ReportedHeader,
        # ETF / funds
        "etf/info": FinanceEtfInfoData,
        "etf/holdings": FinanceEtfHoldingsData,
        "etf/sector-weightings": FinanceEtfSectorsData,
        "analyst-estimates": FinanceAnalystEstimatesData,
        "etf/country-weightings": FinanceEtfCountriesData,
        "etf/asset-exposure": FinanceEtfExposureData,
        "funds/disclosure": FinanceNportData,
        # SEC / trades
        "sec-filings-search/": FinanceFilingsData,
        "sec-filings-financials": FinanceFilingsData,
        "sec-filings-8k": FinanceFilingsData,
        "senate-trades": FinanceGovernmentTradesData,
        "house-trades": FinanceGovernmentTradesData,
        "senate-latest": FinanceGovernmentTradesData,
        "house-latest": FinanceGovernmentTradesData,
        "insider-trading/search": FinanceInsiderTradingData,
        "insider-trading/latest": FinanceInsiderTradingData,
    }
)

__all__ = ["ROW_SCHEMAS"]
