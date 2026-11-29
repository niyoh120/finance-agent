# OpenBB Agent CLI

`openbb-agent-cli` 是 `openbb_finance` 库的薄封装：命令列表、参数说明和执行都来自库的 `api.list_commands()` / `api.describe()` / `api.fetch()`。所有输出为 JSON，便于程序解析。新增一个带 `@command` 的 Fetcher 即自动获得 CLI 命令、帮助和本文档条目。

## 安装

在仓库根目录安装整个 workspace：

```bash
mise run install
```

## 使用

所有命令输出均为 JSON 格式。成功的数据查询返回 `{results, _schema, _meta?}` 对象；失败时返回包含 `error` 和 `code` 字段的 JSON 对象。stderr 只输出经过脱敏的日志与警告。

### 退出码

| 退出码 | 含义 |
| :--- | :--- |
| `0` | 成功（包括空结果） |
| `1` | 查询失败（`QUERY_ERROR`：上游请求失败、返回记录校验失败） |
| `2` | 参数校验失败（`PARAMETER_ERROR`）或命令行解析错误（`CLI_ERROR`） |
| `130` | 用户中断 |

### 输出协议

```json
{
  "results": [{"symbol": "600519.XSHG", "last_price": 1287.53}],
  "_schema": {"symbol": "Symbol representing the entity requested in the data.", "last_price": "Last traded price."},
  "_meta": {"returned": 1, "filtered": 1}
}
```

- `results`: 数据记录数组，与 `api.fetch(...).to_dicts()` 逐条一致：`null` 原样输出（JSON `null`），空字符串、`0`、`false`、空数组和空对象保留，`derivatives.options.query` 的 SQL `NULL` 列不会被丢弃。
- `_schema`: 字段名到含义的短描述映射，来自库的 `describe()`。动态列命令（`equity.screener`、`derivatives.options.screener`、`derivatives.options.query`）省略 `_schema`。
- `_meta`: 元信息。列表类命令带 `returned`/`filtered`（截断时 `truncated=true`）；多源命令在 `source_errors` 列出实际请求失败的源（`{source, category, message}`，已脱敏）；新闻与日历命令的分段/分页故障另带 `coverage`（`{source, status, gaps: [{scope, category, message}]}`，`scope` 定位到日期段与页号）；历史行情盘中触发时带 `last_bar_partial=true`。
- 新闻与财经日历是整行并集：每行字段全部来自单一 `source`。`news.company` 的 `symbols` 只放供应商给文章附加的证券标签；行为什么被选中由 `_meta.match` 说明（`symbol` 供应商标签 / `keyword` 关键词命中 / `market_feed` 全市场信息流）。`_meta.duplicates` 列出被折叠的重复来源。
- 空结果是成功：`results` 为空数组。
- `batch` 成功子查询各自携带 `{results, _schema?, _meta?}`，错误集中在 `errors`。

### 错误对象

```json
{"error": "schwab source is required for derivatives.options.chain but is disabled; set SCHWAB_API_BASE_URL (and optional SCHWAB_API_KEY)", "code": "QUERY_ERROR"}
```

错误信息只含脱敏摘要（去掉 URL query string / userinfo，配置中的凭据替换为 `***`），不输出 traceback。参数错误在请求任何上游之前抛出，例如：`equity.screener` 没有过滤条件、`derivatives.options.historical` 缺起止日期、`derivatives.options.daily` 三种日期都没传、`economy.indicators --symbol main` 搭配多国家。

### 多源回退与 `source_errors`

| 路由类型 | 行为 |
| :--- | :--- |
| 单源（`etf.search`、`index.search`、`futures.price.quote`、`derivatives.options.chain` 的 Schwab 主查询） | 请求失败抛 `QUERY_ERROR` |
| 多源回退（行情、报价、新闻、日历、搜索、快照） | 任一源有数据即返回；全部失败返回空 `results`；两种情况都在 `_meta.source_errors` 列出失败源 |
| 有兜底数据的路由（`index.available` 静态目录、期权链 CV 补字段） | 返回兜底/主源数据，`source_errors` 列出失败请求 |

请求前被跳过的源（未启用、无对应能力）不出现在 `source_errors` 中。

## 常用示例

```bash
# 股票历史价格（limit 取最新 N 根；不传 limit 不截断）
openbb-agent-cli equity.price.historical AAPL --start-date 2026-04-01 --end-date 2026-04-24 --limit 20
# 实时报价 / 搜索
openbb-agent-cli equity.price.quote 600519.XSHG
openbb-agent-cli equity.search 茅台 --is-symbol
# 筛选器（必须提供真实过滤条件；字段名用 equity.screener.fields 发现）
openbb-agent-cli equity.screener --market america --change-percent-min 5 --limit 50
openbb-agent-cli equity.screener --filters '{"PE_RATIO_TTM": {"min": 10, "max": 25}}' --fields '["SYMBOL","NAME","PRICE"]'
openbb-agent-cli equity.screener.fields --search dividend
openbb-agent-cli equity.screener.fields --all
# 指数 / ETF / 期货
openbb-agent-cli index.snapshots --region us
openbb-agent-cli index.price.historical SPX --interval 5m --limit 100
openbb-agent-cli etf.historical SPY --limit 5
openbb-agent-cli futures.price.historical rb.SHFE --expiration 2026-10
openbb-agent-cli futures.search 工业硅
# 宏观（中国走 AKShare，其他国家走 OECD / EconDB provider）
openbb-agent-cli economy.indicators --symbol PMI --country china
openbb-agent-cli economy.indicators --symbol main --country US
openbb-agent-cli economy.cpi --country united_states --transform yoy
openbb-agent-cli economy.gdp.nominal --country china
openbb-agent-cli economy.available-indicators
# 技术指标
openbb-agent-cli technical.indicators 600519.XSHG --indicators rsi --indicators macd --limit 30
# 期权（ConvexValue；chain 另需 SCHWAB_API_BASE_URL）
openbb-agent-cli derivatives.options.chain SPY --dte-min 0 --dte-max 45 --atm 20 --limit 50
openbb-agent-cli derivatives.options.screener --min-open-interest 100000 --min-iv 0.5 --limit 20
openbb-agent-cli derivatives.options.query --sql "SELECT underlying_ticker, SUM(open_interest) AS oi FROM options_snapshots GROUP BY underlying_ticker ORDER BY oi DESC LIMIT 10"
# 基本面 / FMP（不传 limit 返回全部）
openbb-agent-cli stocks.fundamental.income AAPL --period quarter --limit 4
openbb-agent-cli etf.holdings SPY --limit 20
```

## 命令参考

<!-- BEGIN GENERATED: commands -->
| 命令 | 说明 |
| :--- | :--- |
| `derivatives.options.chain` | 期权链：Schwab 唯一合约源 + ConvexValue 补空字段，含窗口/ATM 选择 |
| `derivatives.options.daily` | 期权合约单日 OHLCV（ConvexValue /mas/open-close），date/start_date/end_date 至少一个 |
| `derivatives.options.historical` | 期权合约历史 K 线（ConvexValue /mas/aggs），起止日期必填 |
| `derivatives.options.query` | 期权自由 SQL 聚合查询（ConvexValue /query，DuckDB 只读）；每个结果行一条记录，列为动态列（动态列，保留空串） |
| `derivatives.options.screener` | 期权跨标的筛选（ConvexValue /screen），服务端过滤排序（动态列） |
| `economy.available-indicators` | 可用宏观指标目录：中国 AKShare 静态目录 + EconDB 目录 |
| `economy.calendar` | 财经日历（FMP ∪ 富途经济数据并集，可选国家与单源） |
| `economy.cpi` | CPI：中国走 AKShare，其他国家走 OECD provider；默认 united_states / yoy |
| `economy.gdp.nominal` | 名义 GDP：中国走 AKShare，其他国家走 OECD provider；默认 china |
| `economy.indicators` | 宏观经济指标：中国走 AKShare，其他国家走 EconDB provider；country 默认 None |
| `equity.price.historical` | 股票历史 K 线（多源回退路由）；limit 取最新 N 根 |
| `equity.price.quote` | 股票实时报价（多源回退路由） |
| `equity.screener` | 股票筛选（TradingView）；需至少一个真实过滤条件，字段名用 equity.screener.fields 发现（动态列） |
| `equity.screener.fields` | 发现 equity.screener 可用的 StockField 过滤字段名（--search 模糊匹配 / --all 全量） |
| `equity.search` | 股票搜索（多源回退路由） |
| `etf.historical` | ETF 历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根 |
| `etf.holdings` | ETF 持仓明细（ConvexValue/FMP）；limit 本地截断，sort_by 先全量排序 |
| `etf.search` | ETF 搜索（单源：eastmoney） |
| `etf.sectors` | ETF 行业权重（ConvexValue/FMP） |
| `futures.price.historical` | 期货历史 K 线（tdx → akshare 回退）；limit 取最新 N 根 |
| `futures.price.quote` | 期货实时报价（单源：tdx） |
| `futures.search` | 期货合约搜索（tdx → akshare 回退）：品种码 / 用户 symbol / 中文名 |
| `government.trades` | 参议院交易披露（ConvexValue/FMP），按 transaction_date 降序 |
| `index.available` | 可用指数列表（tickflow 宇宙 + 静态目录兜底） |
| `index.price.historical` | 指数历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根 |
| `index.search` | 指数搜索（单源：eastmoney） |
| `index.snapshots` | 指数快照（多源回退：tickflow → eastmoney）；region 默认 us |
| `news.company` | 公司新闻（美股 Finnhub + FMP 并集，中港富途关键词搜索，省略 symbol 取全市场） |
| `news.world` | 全球新闻（Finnhub + FMP + 富途快讯按有效 URL 并集） |
| `stocks.earnings-calendar` | 财报日历（美股 FMP 按挂牌地筛选，中港富途） |
| `stocks.estimates` | 分析师预测（ConvexValue/FMP），按 date 降序 |
| `stocks.filings` | SEC 8-K 文件（ConvexValue/FMP），按 filing_date 降序 |
| `stocks.fundamental.balance` | 资产负债表（ConvexValue/FMP），按 period_ending 降序 |
| `stocks.fundamental.cash` | 现金流量表（ConvexValue/FMP），按 period_ending 降序 |
| `stocks.fundamental.income` | 利润表（ConvexValue/FMP），按 period_ending 降序 |
| `stocks.fundamental.ratios` | 财务比率（ConvexValue/FMP），按 period_ending 降序 |
| `stocks.insider-trading` | 内部人交易（ConvexValue/FMP），按 filing_date 降序 |
| `technical.indicators` | 技术指标（基于路由历史价格计算）；limit 取最新 N 根 |
<!-- END GENERATED: commands -->

## 参数与返回字段

<!-- BEGIN GENERATED: details -->
### `derivatives.options.chain`

期权链：Schwab 唯一合约源 + ConvexValue 补空字段，含窗口/ATM 选择

- Schwab is the only contract-set source (SCHWAB_API_BASE_URL required); ConvexValue only fills missing fields.
- A ConvexValue enrichment failure returns the Schwab rows and is listed in metadata.source_errors.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Underlying ticker, e.g. SPY. |
| `--expiration` | str | 否 | — | Single expiration YYYY-MM-DD (today UTC or later). Mutually exclusive with dte_min/dte_max. Optional. Mutually exclusive with the DTE window; when omitted the window mode applies (dte_min/dte_max, defaulting to 0–45). |
| `--dte-min` | int | 否 | — | DTE window start (inclusive); defaults to 0. Optional DTE window lower bound (default 0). Mutually exclusive with expiration. |
| `--dte-max` | int | 否 | — | DTE window end (inclusive); defaults to 45. Span <= 365. Optional DTE window upper bound (default 45). Mutually exclusive with expiration. |
| `--atm` | int | 否 | `20` | Strike levels kept per expiration, nearest the underlying price (call/put share the set). |
| `--option-type` | 'call' \| 'put' | 否 | — | Keep only calls or puts (after ATM selection). |
| `--sort-by` | 'expiration' \| 'strike' \| 'open_interest' \| 'volume' \| 'implied_volatility' \| 'delta' \| 'bid' \| 'ask' \| 'vwap' | 否 | `open_interest` | Field to sort by locally (None values last). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction. |
| `--limit` | int | 否 | `50` | Rows to return after sorting. 0 returns all filtered contracts. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Underlying ticker. |
| `contract_symbol` | str | OCC-style option contract symbol. |
| `expiration` | date | Contract expiration date. |
| `strike` | float | Strike price. |
| `option_type` | str | 'call' or 'put'. |
| `delta` | float | delta |
| `gamma` | float | gamma |
| `theta` | float | theta |
| `vega` | float | vega |
| `implied_volatility` | float | implied_volatility |
| `bid` | float | bid |
| `bid_size` | float | bid_size |
| `ask` | float | ask |
| `ask_size` | float | ask_size |
| `mark` | float | Mid-price (CV midpoint). |
| `theoretical_price` | float | Model price (CV fair_market_value). |
| `break_even_price` | float | break_even_price |
| `open_interest` | float | open_interest |
| `volume` | float | Day volume (CV day_volume). |
| `open` | float | Day open (CV day_open). |
| `high` | float | Day high (CV day_high). |
| `low` | float | Day low (CV day_low). |
| `close` | float | Day close (CV day_close). |
| `prev_close` | float | CV day_previous_close. |
| `change` | float | change |
| `change_percent` | float | change_percent |
| `vwap` | float | Day VWAP (CV day_vwap). |
| `exercise_style` | str | exercise_style |
| `contract_size` | float | Shares per contract (CV shares_per_contract). |
| `underlying_symbol` | str | underlying_symbol |
| `underlying_price` | float | underlying_price |
| `underlying_change_to_break_even` | float | underlying_change_to_break_even |
| `last_trade_price` | float | CV trade_price. |
| `dte` | int | Days to expiration (computed). |
| `fetched_at` | datetime | fetched_at |

### `derivatives.options.daily`

期权合约单日 OHLCV（ConvexValue /mas/open-close），date/start_date/end_date 至少一个

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--date` | str | 否 | — | Trading day YYYY-MM-DD. Defaults to start_date or end_date when omitted. One of date/start_date/end_date is required. |
| `--start-date` | str | 否 | — | Alternative to date: read as the trading day. |
| `--end-date` | str | 否 | — | Alternative to date: read as the trading day. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date \| datetime | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | float \| int | The trading volume. |
| `vwap` | float | Volume Weighted Average Price over the period. |
| `symbol` | str | symbol |
| `pre_market` | float | Pre-market price. |
| `after_hours` | float | After-hours price. |

### `derivatives.options.historical`

期权合约历史 K 线（ConvexValue /mas/aggs），起止日期必填

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--start-date` | date | 是 | — | Start date (required). YYYY-MM-DD. Required. |
| `--end-date` | date | 是 | — | End date (required). YYYY-MM-DD. Required. |
| `--multiplier` | int | 否 | `1` | Bar multiplier (e.g. 1, 5). |
| `--timespan` | 'second' \| 'minute' \| 'hour' \| 'day' \| 'week' \| 'month' \| 'quarter' \| 'year' | 否 | `day` | Bar timespan: second\|minute\|hour\|day\|week\|month\|quarter\|year. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date \| datetime | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | float \| int | The trading volume. |
| `vwap` | float | Volume Weighted Average Price over the period. |
| `symbol` | str | Option contract ticker. |
| `transactions` | int | Trade count (CV n). |

### `derivatives.options.query`

期权自由 SQL 聚合查询（ConvexValue /query，DuckDB 只读）；每个结果行一条记录，列为动态列

- Result columns are dynamic (SQL output); empty strings are meaningful values and preserved.
- Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--sql` | str | 是 | — | Read-only SELECT or WITH query against the options_snapshots table. DDL/DML are rejected server-side. |
| `--max-rows` | int | 否 | `5000` | Result row cap (server-side). |

返回字段由查询决定（动态列）。

### `derivatives.options.screener`

期权跨标的筛选（ConvexValue /screen），服务端过滤排序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--underlying-symbol` | str | 否 | — | Restrict to one underlying ticker (e.g. SPY). |
| `--option-type` | 'call' \| 'put' | 否 | — | 'call' or 'put'. |
| `--min-open-interest` | float | 否 | — | min_open_interest |
| `--max-open-interest` | float | 否 | — | max_open_interest |
| `--min-volume` | float | 否 | — | Min day volume. |
| `--min-iv` | float | 否 | — | Min implied volatility. |
| `--max-iv` | float | 否 | — | Max implied volatility. |
| `--delta-min` | float | 否 | — | delta_min |
| `--delta-max` | float | 否 | — | delta_max |
| `--expiration-date` | str | 否 | — | YYYY-MM-DD expiration filter. |
| `--sort-by` | str | 否 | `open_interest` | CV field name to sort by (server-side). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | 'asc' or 'desc' (server-side). |
| `--limit` | int | 否 | `50` | Server-side row cap for the screen request. |
| `--columns` | list[str] | 否 | — | CV fields to return. Defaults to DEFAULT_COLUMNS. |
| `--extra-filters` | list[dict] | 否 | — | Raw CV filter objects, AND-merged with the predefined predicates. Each entry is {"field": <cv_field>, "op": <eq\|ne\|gt\|gte\|lt\|lte\|eq_field\|ne_field\|gt_field\|gte_field\|lt_field\|lte_field>, "value": <number\|string>}. |

返回字段由查询决定（动态列）。

### `economy.available-indicators`

可用宏观指标目录：中国 AKShare 静态目录 + EconDB 目录

- Static China catalogue plus the EconDB catalogue; when EconDB fails the static part is returned.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--use-cache` | bool | 否 | true | EconDB: cache the catalogue for one week. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol_root` | str | Indicator root symbol. |
| `symbol` | str | Indicator symbol usable in economy.indicators. |
| `country` | str | Country / entity of the series. |
| `iso` | str | ISO code of the country. |
| `description` | str | description |
| `frequency` | str | frequency |
| `currency` | str | The currency, or unit, the data is based in. |
| `scale` | str | The scale of the data. |
| `multiplier` | int | Multiplier to arrive at whole units. |
| `transformation` | str | Transformation type. |
| `source` | str | Data source: akshare (static) or econdb. |

### `economy.calendar`

财经日历（FMP ∪ 富途经济数据并集，可选国家与单源）

- source=auto: FMP economic calendar (ConvexValue) and Futu economic data as a whole-row union; the same UTC minute + normalized region + full indicator name keeps the FMP row (translations differ: both rows stay; rows of one source merge only when identical). source=convexvalue or futunn: that source only; it is QUERY_ERROR when it is not configured or no request succeeds, and rows plus metadata.coverage when some requests succeed.
- country is optional: normalized to an ISO code, mapped to Futu's nation, and rows are filtered on their real region (Futu returns CN, HK and TW together). Dates are UTC days, closed on both ends, default UTC today. FMP keeps speeches, holidays and pending releases (actual null); a real 0 is data. FMP is read in <=7-day segments (the endpoint does not paginate: a page repeating the previous one is the end); Futu along its cursor to the last page, and without `country` the combined answer is checked against one chain per nation code (missing regional events are added). Failed segments, pages or region chains are reported in metadata.coverage (source, date range, page, region) and source_errors. Forced paging: `limit` defaults to 500 (cap 2000) and cannot be lifted, `offset` (at most 2000) pages through; the FMP segments are read in date order only as far as offset + limit dated rows that pass the country filter, and one invocation issues at most 400 upstream page requests (a visible gap beyond).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--start-date` | date | 否 | — | Start date (inclusive, UTC). Default: UTC today. |
| `--end-date` | date | 否 | — | End date (inclusive, UTC). Default: start_date. |
| `--country` | str | 否 | — | ISO code or country name (US, CN, china, 德国...). Omit for every available region. |
| `--limit` | int | 否 | `500` | Max records returned (after merging and sorting); default 500, at most 2000. Page through with offset. |
| `--offset` | int | 否 | `0` | Rows to skip after merging and sorting (page through with limit). |
| `--source` | 'auto' \| 'convexvalue' \| 'futunn' | 否 | `auto` | auto = FMP ∪ Futu whole-row union; convexvalue or futunn = that source only. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | Any | Event instant, UTC (date-only when the source gives no time). |
| `country` | str | Country of event. |
| `category` | str | Category of event. |
| `event` | str | Event name. |
| `importance` | str | The importance level for the event. |
| `source` | str | Data source of this whole row: convexvalue / futunn. |
| `currency` | str | Currency of the data. |
| `unit` | str | Unit of the data. |
| `consensus` | str \| float | Average forecast among a representative group of economists. |
| `previous` | str \| float | Value for the previous period after the revision (if revision is applicable). |
| `revised` | str \| float | Revised previous value, if applicable. |
| `actual` | str \| float | Latest released value. |

### `economy.cpi`

CPI：中国走 AKShare，其他国家走 OECD provider；默认 united_states / yoy

- China uses AKShare; other countries use the OECD provider (country accepts comma-separated names and 'all').

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--country` | str | 否 | `united_states` | Country name. China (china/cn/中国) uses AKShare; other countries use OECD. OECD accepts comma-separated countries and 'all'. |
| `--transform` | 'index' \| 'yoy' \| 'period' | 否 | `yoy` | Transformation of the CPI data (period = month-over-month). |
| `--frequency` | 'annual' \| 'quarter' \| 'monthly' | 否 | `monthly` | Frequency of the data. |
| `--harmonized` | bool | 否 | false | If true, returns harmonized data (OECD HICP). |
| `--start-date` | date | 否 | — | Start date (YYYY-MM-DD). |
| `--end-date` | date | 否 | — | End date (YYYY-MM-DD). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | The date of the data. |
| `country` | str | country |
| `value` | float | CPI index value or period change. |
| `source` | str | Data source: akshare or oecd. |

### `economy.gdp.nominal`

名义 GDP：中国走 AKShare，其他国家走 OECD provider；默认 china

- China uses AKShare; other countries use the OECD provider (country accepts comma-separated names and 'all').

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--country` | str | 否 | `china` | Country name. China (china/cn/中国) uses AKShare; other countries use OECD. OECD accepts comma-separated countries and 'all'. |
| `--frequency` | 'quarter' \| 'annual' | 否 | `quarter` | Frequency (OECD branch). |
| `--units` | 'level' \| 'index' \| 'capita' | 否 | `level` | OECD units; level/capita in USD. |
| `--price-base` | 'current_prices' \| 'volume' | 否 | `current_prices` | OECD price base; volume is chain-linked volume. |
| `--start-date` | date | 否 | — | Start date (YYYY-MM-DD). |
| `--end-date` | date | 否 | — | End date (YYYY-MM-DD). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | The date of the data. |
| `country` | str | The country represented by the GDP value. |
| `value` | int \| float | GDP value for the country and date. |
| `source` | str | Data source: akshare or oecd. |

### `economy.indicators`

宏观经济指标：中国走 AKShare，其他国家走 EconDB provider；country 默认 None

- China uses AKShare (GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI); other countries use EconDB.
- Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Indicator symbol. China/AKShare: GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI. EconDB: base symbols (GDP, CPI, ...), comma-separated, or 'main'. |
| `--country` | str \| list[str] | 否 | — | ISO codes or country names, comma-separated. China (china/cn/中国) uses AKShare. symbol='main' accepts at most one country. |
| `--frequency` | str | 否 | — | Frequency (EconDB: annual/quarter/month; only valid with symbol 'main'). |
| `--transform` | 'toya' \| 'tpop' \| 'tusd' \| 'tpgp' | 否 | — | EconDB transformation: tpop (previous period), toya (year ago), tusd (USD), tpgp (% of GDP). |
| `--start-date` | date | 否 | — | Start date (YYYY-MM-DD). |
| `--end-date` | date | 否 | — | End date (YYYY-MM-DD). |
| `--use-cache` | bool | 否 | true | EconDB: cache the request for one day. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | The date of the data. |
| `symbol_root` | str | The root symbol for the indicator (e.g. GDP). |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `country` | str | The country represented by the data. |
| `value` | int \| float | value |
| `source` | str | Data source: akshare or econdb. |

### `equity.price.historical`

股票历史 K 线（多源回退路由）；limit 取最新 N 根

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--start-date` | date | 否 | — | Start date of the data, in YYYY-MM-DD format. |
| `--end-date` | date | 否 | — | End date of the data, in YYYY-MM-DD format. |
| `--interval` | str | 否 | `1d` | Price interval, e.g. 1d, 1w, 1M, 5m, 15m, 30m, 60m. |
| `--adjusted` | bool | 否 | false | Whether to request adjusted prices. |
| `--extended` | bool | 否 | false | Include pre/post-market bars for intraday intervals. |
| `--limit` | int | 否 | — | Keep only the newest N bars (applied locally after the source returns). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date \| datetime | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | float \| int | The trading volume. |
| `vwap` | float | Volume Weighted Average Price over the period. |
| `symbol` | str | Requested symbol. |
| `source` | str | Selected data source. |

### `equity.price.quote`

股票实时报价（多源回退路由）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `asset_type` | str | Type of asset - i.e, stock, ETF, etc. |
| `name` | str | Name of the company or asset. |
| `exchange` | str | The name or symbol of the venue where the data is from. |
| `bid` | float | Price of the top bid order. |
| `bid_size` | int | This represents the number of round lot orders at the given price. The normal round lot size is 100 shares. A size of 2 means there are 200 shares available at the given price. |
| `bid_exchange` | str | The specific trading venue where the purchase order was placed. |
| `ask` | float | Price of the top ask order. |
| `ask_size` | int | This represents the number of round lot orders at the given price. The normal round lot size is 100 shares. A size of 2 means there are 200 shares available at the given price. |
| `ask_exchange` | str | The specific trading venue where the sale order was placed. |
| `quote_conditions` | str \| int \| list[str] \| list[int] | Conditions or condition codes applicable to the quote. |
| `quote_indicators` | str \| int \| list[str] \| list[int] | Indicators or indicator codes applicable to the participant quote related to the price bands for the issue, or the affect the quote has on the NBBO. |
| `sales_conditions` | str \| int \| list[str] \| list[int] | Conditions or condition codes applicable to the sale. |
| `sequence_number` | int | The sequence number represents the sequence in which message events happened. These are increasing and unique per ticker symbol, but will not always be sequential (e.g., 1, 2, 6, 9, 10, 11). |
| `market_center` | str | The ID of the UTP participant that originated the message. |
| `participant_timestamp` | datetime | Timestamp for when the quote was generated by the exchange. |
| `trf_timestamp` | datetime | Timestamp for when the TRF (Trade Reporting Facility) received the message. |
| `sip_timestamp` | datetime | Timestamp for when the SIP (Security Information Processor) received the message from the exchange. |
| `last_price` | float | Price of the last trade. |
| `last_tick` | str | Whether the last sale was an up or down tick. |
| `last_size` | int | Size of the last trade. |
| `last_timestamp` | datetime | Date and Time when the last price was recorded. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | int \| float | The trading volume. |
| `exchange_volume` | int \| float | Volume of shares exchanged during the trading day on the specific exchange. |
| `prev_close` | float | The previous close price. |
| `change` | float | Change in price from previous close. |
| `change_percent` | float | Change in price as a normalized percentage. |
| `year_high` | float | The one year high (52W High). |
| `year_low` | float | The one year low (52W Low). |
| `source` | str | Selected data source. |

### `equity.screener`

股票筛选（TradingView）；需至少一个真实过滤条件，字段名用 equity.screener.fields 发现

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--market` | 'america' \| 'hongkong' \| 'china' \| 'global' | 否 | — | TradingView market to screen. |
| `--limit` | int | 否 | `150` | TradingView range size / max rows returned. |
| `--price-min` | float | 否 | — | Min price (inclusive). |
| `--price-max` | float | 否 | — | Max price (inclusive). |
| `--change-percent-min` | float | 否 | — | Min change percent. |
| `--change-percent-max` | float | 否 | — | Max change percent. |
| `--volume-min` | int | 否 | — | Min volume. |
| `--volume-max` | int | 否 | — | Max volume. |
| `--market-cap-min` | float | 否 | — | Min market capitalization. |
| `--market-cap-max` | float | 否 | — | Max market capitalization. |
| `--rsi-min` | float | 否 | — | Min RSI(14), 0-100. |
| `--rsi-max` | float | 否 | — | Max RSI(14), 0-100. |
| `--sector` | list[str] \| str | 否 | — | Sector name(s) to include. |
| `--filters` | JSON | 否 | — | Advanced filters as JSON string. Keys are StockField names, values are condition dicts. At least one predicate (price/volume/market_cap/rsi/sector/filters) is required. |
| `--fields` | JSON | 否 | — | List of StockField names to return as JSON string. |

返回字段由查询决定（动态列）。

### `equity.screener.fields`

发现 equity.screener 可用的 StockField 过滤字段名（--search 模糊匹配 / --all 全量）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--search` | str | 否 | — | Keyword matched (substring) against StockField name and label. Mutually exclusive with all=True. |
| `--all` | bool | 否 | false | Return every StockField (~3500). Mutually exclusive with search. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `name` | str | StockField enum name, usable in equity.screener filters/fields. |
| `label` | str | TradingView display label. |

### `equity.search`

股票搜索（多源回退路由）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 否 | `` | Search query. |
| `--is-symbol` | bool | 否 | false | Whether to search by ticker symbol. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | Name of the company. |
| `source` | str | Selected data source. |

### `etf.historical`

ETF 历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. (ETF) |
| `--start-date` | date | 否 | — | Start date of the data, in YYYY-MM-DD format. |
| `--end-date` | date | 否 | — | End date of the data, in YYYY-MM-DD format. |
| `--interval` | str | 否 | `1d` | Price interval, e.g. 1d, 1w, 1M, 1m, 5m, 15m, 30m, 60m. |
| `--limit` | int | 否 | — | Keep only the newest N bars (applied locally after the source returns). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date \| datetime | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | Annotated | The trading volume. |

### `etf.holdings`

ETF 持仓明细（ConvexValue/FMP）；limit 本地截断，sort_by 先全量排序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--limit` | int | 否 | — | Max holdings to return after sorting. None returns the full list. The limit is never sent upstream (the server ignores it). |
| `--sort-by` | 'weight_percentage' \| 'market_value' \| 'shares_number' | 否 | — | Field to sort by locally (applied to the full list before limit). None (default): limit keeps the first N rows in upstream order. |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | Name of the asset. |
| `isin` | str | International securities ID. |
| `cusip` | str | CUSIP identifier. |
| `shares_number` | float | shares_number |
| `market_value` | float | market_value |
| `weight_percentage` | float | Weight as a percentage (e.g. 6.21 for 6.21%). |
| `updated_at` | datetime | updated_at |
| `asset` | str | Underlying asset ticker. |

### `etf.search`

ETF 搜索（单源：eastmoney）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 否 | `` | Search query. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data.(ETF) |
| `name` | str | Name of the ETF. |
| `source` | str | Selected data source. |

### `etf.sectors`

ETF 行业权重（ConvexValue/FMP）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `sector` | str | Sector of exposure. |
| `weight` | float | Sector weight (percentage). |

### `futures.price.historical`

期货历史 K 线（tdx → akshare 回退）；limit 取最新 N 根

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--start-date` | date | 否 | — | Start date of the data, in YYYY-MM-DD format. |
| `--end-date` | date | 否 | — | End date of the data, in YYYY-MM-DD format. |
| `--expiration` | str | 否 | — | Future expiry date with format YYYY-MM |
| `--interval` | str | 否 | `1d` | Price interval, e.g. 1d, 1w, 1M, 5m, 15m, 30m, 60m. |
| `--adjusted` | bool | 否 | false | Whether to request adjusted prices. |
| `--limit` | int | 否 | — | Keep only the newest N bars (applied locally after the source returns). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | datetime \| date | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | float | The trading volume. |
| `symbol` | str | Requested symbol. |
| `source` | str | Selected data source. |

### `futures.price.quote`

期货实时报价（单源：tdx）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Futures symbol, e.g. rb.SHFE, GC.COMEX, AU.SGE. No expiration = main continuous. |
| `--expiration` | str | 否 | — | Contract expiration in YYYY-MM form; None for the main continuous contract. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Requested symbol. |
| `name` | str | Product or contract name. |
| `last_price` | float | Latest traded price. |
| `open` | float | open |
| `high` | float | high |
| `low` | float | low |
| `prev_close` | float | prev_close |
| `volume` | float | volume |
| `change` | float | Change vs previous close. |
| `change_percent` | float | Change percent vs previous close. |
| `source` | str | Selected data source. |

### `futures.search`

期货合约搜索（tdx → akshare 回退）：品种码 / 用户 symbol / 中文名

- CFFEX directory is unavailable on tdx; CFFEX searches fall back to akshare by Chinese product name.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 是 | — | Search query: variety code (si), user symbol (si.GFEX), or Chinese product name (工业硅). |
| `--is-symbol` | bool | 否 | false | Treat the query as a symbol fragment instead of a Chinese product name. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | User-facing futures symbol, e.g. SI.GFEX. Use with --expiration for month contracts. |
| `expiration` | str | Contract expiration in YYYY-MM form; None for the main continuous contract. |
| `code` | str | Source-native contract code. |
| `name` | str | Product or contract name. |
| `exchange` | str | Exchange short code, e.g. SHFE, DCE, CZCE, CFFEX, GFEX, COMEX, NYMEX, CBOT, SGE. |
| `source` | str | Selected data source. |

### `government.trades`

参议院交易披露（ConvexValue/FMP），按 transaction_date 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Symbol to get data for. |
| `--chamber` | 'senate' | 否 | `senate` | chamber |
| `--page` | int | 否 | — | 0-indexed page number. Server-side pagination. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'transaction_date' \| 'disclosure_date' \| 'symbol' | 否 | `transaction_date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `date` | date | The date of the data. |
| `transaction_date` | date | Date of Transaction. |
| `representative` | str | Name of Representative. |
| `first_name` | str | first_name |
| `office` | str | office |
| `district` | str | district |
| `owner` | str | owner |
| `asset_description` | str | asset_description |
| `asset_type` | str | asset_type |
| `transaction_type` | str | transaction_type |
| `amount` | str | Disclosed amount range. |
| `capital_gains_over_200_usd` | bool | capital_gains_over_200_usd |
| `disclosure_date` | date | disclosure_date |
| `link` | str | Source disclosure URL. |
| `senate_id` | str | senate_id |
| `comment` | str | comment |

### `index.available`

可用指数列表（tickflow 宇宙 + 静态目录兜底）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | name |
| `exchange` | str | Stock exchange where the index is listed. |
| `currency` | str | Currency the index is traded in. |
| `source` | str | Selected data source. |

### `index.price.historical`

指数历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--start-date` | date | 否 | — | Start date of the data, in YYYY-MM-DD format. |
| `--end-date` | date | 否 | — | End date of the data, in YYYY-MM-DD format. |
| `--interval` | str | 否 | `1d` | Price interval, e.g. 1d, 1w, 1M, 1m, 5m, 15m, 30m, 60m. |
| `--limit` | int | 否 | — | Keep only the newest N bars (applied locally after the source returns). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `date` | date \| datetime | The date of the data. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | int \| float | The trading volume. |

### `index.search`

指数搜索（单源：eastmoney）

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 否 | `` | Search query. |
| `--is-symbol` | bool | 否 | false | Whether to search by ticker symbol. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | Name of the index. |
| `source` | str | Selected data source. |

### `index.snapshots`

指数快照（多源回退：tickflow → eastmoney）；region 默认 us

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--region` | 'cn' \| 'us' \| 'hk' | 否 | `us` | Market region: cn, us or hk. |
| `--symbol` | list[str] | 否 | — | List of index symbols to fetch. If None, returns default indices for the region. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | Name of the index. |
| `currency` | str | Currency of the index. |
| `price` | float | Current price of the index. |
| `open` | float | The open price. |
| `high` | float | The high price. |
| `low` | float | The low price. |
| `close` | float | The close price. |
| `volume` | int | The trading volume. |
| `prev_close` | float | The previous close price. |
| `change` | float | Change in value of the index. |
| `change_percent` | float | Change, in normalized percentage points, of the index. |
| `source` | str | Selected data source. |

### `news.company`

公司新闻（美股 Finnhub + FMP 并集，中港富途关键词搜索，省略 symbol 取全市场）

- US tickers query Finnhub (FINNHUB_API_KEY) and FMP through ConvexValue (CV_API_KEY); both tag articles with the security (match=symbol). HK/CN codes are searched on Futu by their plain digits (00700.HK -> 00700, 000001.XSHE -> 000001) and flagged match=keyword: the echoed query code is dropped from `symbols`. Without `symbol` the whole-market FMP stock news feed is returned (match=market_feed).
- Whole-row union: the same UTC publication day + the same full title is one article (URLs are no identity here: one link can carry different articles) and the row of the first source (finnhub, convexvalue, futunn) survives with every field; `_meta.duplicates` lists the sources it absorbed. A shared title prefix alone is not a duplicate. `publisher` is the outlet, `source` the data vendor.
- Dates are UTC publication days, closed on both ends. With a symbol: a missing start_date means the week ending on end_date (or UTC today). Without a symbol (market feed): no date at all returns the provider's latest page whole; a lone end_date D asks for D's whole UTC day. Forced paging: `limit` defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through the merged union; _meta.page carries offset/limit/returned/total/has_more. Finnhub/Futu serve a current snapshot filtered on the window; FMP pages newest-first from page=0 and narrows the window when the page cap or a cursor stall leaves dates uncovered (a request failure is a gap, never narrowed); uncovered dates are reported in metadata.coverage and source_errors.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Symbol to read news for. US tickers query Finnhub and FMP; HK/CN codes (00700.HK, 000001.XSHE) are searched by their plain digits on Futu. Omit for the whole-market stock news feed. |
| `--start-date` | date | 否 | — | Start date (inclusive, UTC publication day). With a symbol: defaults to the 7-day window ending on end_date (D-6..D, or the last 7 UTC days). Without a symbol (market feed): no date at all returns the provider's latest page; a lone end_date D asks for D only. |
| `--end-date` | date | 否 | — | End date (inclusive, UTC publication day). Default: UTC today. |
| `--limit` | int | 否 | `100` | Max records returned (after merging and de-duplicating every source); default 100, at most 500. Page through with offset. |
| `--offset` | int | 否 | `0` | Rows to skip after merging and de-duplicating (page through with limit). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | Any | Publication instant, UTC. |
| `title` | str | Title of the article. |
| `author` | str | Author of the article. |
| `excerpt` | str | Excerpt of the article text. |
| `body` | str | Body of the article text. |
| `images` | Any | Images associated with the article. |
| `url` | str | URL to the article. |
| `symbols` | str | Comma-separated security codes the provider attached to the article (never the query keyword). Why the row matched is `_meta.match`. |
| `source` | str | Data source of this whole row: finnhub / convexvalue / futunn. |
| `publisher` | str | Publishing outlet as the source reports it (distinct from `source`, the data vendor). |

### `news.world`

全球新闻（Finnhub + FMP + 富途快讯按有效 URL 并集）

- Finnhub general headlines + FMP general news (ConvexValue) + Futu Chinese flash news. The same effective http(s) article URL is one article: finnhub wins, then convexvalue, then futunn; rows without a valid URL are all kept (a shared title alone is no identity: titles are translated).
- Dates are UTC publication days, closed on both ends; a lone end_date D asks for D's whole UTC day (every source here is a current snapshot), and no date at all returns the providers' latest pages whole (the live first pages hold mostly the previous UTC day). Forced paging: `limit` defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through; _meta.page carries offset/limit/returned/total/has_more. `limit` applies after the merge; snapshot sources are taken whole and paged after it; one invocation issues at most 400 upstream page requests.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--start-date` | date | 否 | — | Start date (inclusive, UTC publication day). Default: the same day as end_date (one day). |
| `--end-date` | date | 否 | — | End date (inclusive, UTC publication day). Default: UTC today. |
| `--limit` | int | 否 | `100` | Max records returned (after merging and de-duplicating every source); default 100, at most 500. Page through with offset. |
| `--offset` | int | 否 | `0` | Rows to skip after merging and de-duplicating (page through with limit). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | Any | Publication instant, UTC. |
| `title` | str | Title of the article. |
| `author` | str | Author of the article. |
| `excerpt` | str | Excerpt of the article text. |
| `body` | str | Body of the article text. |
| `images` | Any | Images associated with the article. |
| `url` | str | Article URL (empty when the source gives none). |
| `source` | str | Data source of this whole row: finnhub / convexvalue / futunn. |
| `publisher` | str | Publishing outlet as the source reports it (distinct from `source`, the data vendor). |

### `stocks.earnings-calendar`

财报日历（美股 FMP 按挂牌地筛选，中港富途）

- market=us: FMP earnings calendar (ConvexValue) filtered by listing venue via available-exchanges and profile.exchange (class shares and unknown dotted codes only, looked up concurrently); US-listed ADRs stay, suffixed foreign listings (GRG.L, 0700.HK) are dropped. US class shares use the dotted form: symbol=BRK.B matches FMP BRK-B and is output as BRK.B.
- market=hk / cn: Futu earnings calendar by listing market, read in <=7-day segments (longer windows are silently truncated upstream) with the segment's pages fetched concurrently; codes keep their suffix and leading zeros (00700.HK, 000001.XSHE); name, pub_type (raw code), change_ratio and change_price are Futu's; EPS/revenue fields are null.
- Dates are report dates as the provider publishes them (inclusive): none = UTC today, one end = that day. Forced paging: `limit` defaults to 200 (cap 1000) and cannot be lifted, `offset` (at most 1000) pages through; with sort_by=report_date the upstream is read in date order only as far as offset + limit rows that pass the symbol filter, and a Futu segment is never cut by row count (upstream order is not the final sort key). One invocation issues at most 400 upstream page requests: beyond that the read stops with a visible gap and the rows read so far. FMP is read in <=7-day segments from page=0 to the empty page (a page repeating the previous one stops the chain and is reported as a gap); rows are de-duplicated, sorted by report date then standard symbol (asc by default; sort_dir applies to the primary key). A zero-success source is QUERY_ERROR; partial failures return the rows plus metadata.coverage naming the failed report-date ranges; a row with an invalid report date or a non-numeric cell (N/A) never fails the command (null / dropped).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--start-date` | date | 否 | — | First report date (inclusive). Default: end_date. |
| `--end-date` | date | 否 | — | Last report date (inclusive). Default: UTC today. |
| `--market` | 'us' \| 'hk' \| 'cn' | 否 | `us` | Listing market: us (FMP), hk or cn (Futu). |
| `--symbol` | str | 否 | — | Keep only this security. US class shares use the dotted form (BRK.B). |
| `--limit` | int | 否 | `200` | Max records returned (after filtering, sorting and ``offset``); the default applies when omitted or None, the hard cap is MAX_EARNINGS_LIMIT. |
| `--offset` | int | 否 | `0` | Rows to skip after filtering and sorting (page through with ``limit``). With sort_by=report_date the upstream is read only as far as this window needs. |
| `--sort-by` | str | 否 | `report_date` | Sort field: report_date (default) or symbol. |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction: asc (default) or desc. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `report_date` | date | Report date as the provider publishes it. |
| `symbol` | str | Security code with its listing suffix (00700.HK, 000001.XSHE) or US ticker (BRK.B). |
| `name` | str | Company name (Futu). |
| `eps_previous` | float | The earnings-per-share from the same previously reported period. |
| `eps_consensus` | float | The analyst conesus earnings-per-share estimate. |
| `market` | str | Listing market the row was selected by: us / hk / cn. |
| `source` | str | Data source: convexvalue (FMP) or futunn. |
| `eps_actual` | float | Reported EPS (FMP). |
| `eps_estimated` | float | Consensus EPS estimate (FMP). |
| `revenue_actual` | float | Reported revenue (FMP). |
| `revenue_estimated` | float | Consensus revenue estimate (FMP). |
| `last_updated` | str | Date the provider last refreshed the row (FMP). |
| `pub_type` | Any | Publication session code as given by Futu (raw). |
| `change_ratio` | Any | Price change ratio as given by Futu (raw). |
| `change_price` | Any | Price change as given by Futu (raw). |

### `stocks.estimates`

分析师预测（ConvexValue/FMP），按 date 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'date' \| 'symbol' | 否 | `date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `date` | date | The date of the data. |
| `estimated_revenue_low` | Annotated | Estimated revenue low. |
| `estimated_revenue_high` | Annotated | Estimated revenue high. |
| `estimated_revenue_avg` | Annotated | Estimated revenue average. |
| `estimated_sga_expense_low` | Annotated | Estimated SGA expense low. |
| `estimated_sga_expense_high` | Annotated | Estimated SGA expense high. |
| `estimated_sga_expense_avg` | Annotated | Estimated SGA expense average. |
| `estimated_ebitda_low` | Annotated | Estimated EBITDA low. |
| `estimated_ebitda_high` | Annotated | Estimated EBITDA high. |
| `estimated_ebitda_avg` | Annotated | Estimated EBITDA average. |
| `estimated_ebit_low` | Annotated | Estimated EBIT low. |
| `estimated_ebit_high` | Annotated | Estimated EBIT high. |
| `estimated_ebit_avg` | Annotated | Estimated EBIT average. |
| `estimated_net_income_low` | Annotated | Estimated net income low. |
| `estimated_net_income_high` | Annotated | Estimated net income high. |
| `estimated_net_income_avg` | Annotated | Estimated net income average. |
| `estimated_eps_avg` | float | Estimated EPS average. |
| `estimated_eps_high` | float | Estimated EPS high. |
| `estimated_eps_low` | float | Estimated EPS low. |
| `number_analyst_estimated_revenue` | Annotated | Number of analysts who estimated revenue. |
| `number_analysts_estimated_eps` | Annotated | Number of analysts who estimated EPS. |

### `stocks.filings`

SEC 8-K 文件（ConvexValue/FMP），按 filing_date 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Symbol to get data for. |
| `--from-date` | str | 否 | — | Start date (YYYY-MM-DD). Server-side filter. |
| `--to-date` | str | 否 | — | End date (YYYY-MM-DD). Server-side filter. |
| `--page` | int | 否 | — | Page number. Server-side pagination. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'filing_date' \| 'accepted_date' | 否 | `filing_date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `filing_date` | date | The date of the filing. |
| `report_type` | str | Type of filing. |
| `report_url` | str | URL to the actual report. |
| `accepted_date` | date | accepted_date |
| `cik` | str | cik |
| `has_financials` | bool | has_financials |
| `link` | str | Standard filing URL. |

### `stocks.fundamental.balance`

资产负债表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' \| 'filing_date' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | The end date of the reporting period. |
| `fiscal_period` | str | The fiscal period of the report. |
| `fiscal_year` | int | The fiscal year of the fiscal period. |
| `filing_date` | date | filing_date |
| `accepted_date` | datetime | accepted_date |
| `cik` | str | cik |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `account_payables` | int | account_payables |
| `accounts_receivables` | int | accounts_receivables |
| `accrued_expenses` | int | accrued_expenses |
| `accumulated_other_comprehensive_income_loss` | int | accumulated_other_comprehensive_income_loss |
| `additional_paid_in_capital` | int | additional_paid_in_capital |
| `capital_lease_obligations` | int | capital_lease_obligations |
| `capital_lease_obligations_current` | int | capital_lease_obligations_current |
| `capital_lease_obligations_non_current` | int | capital_lease_obligations_non_current |
| `cash_and_cash_equivalents` | int | cash_and_cash_equivalents |
| `cash_and_short_term_investments` | int | cash_and_short_term_investments |
| `common_stock` | int | common_stock |
| `deferred_revenue` | int | deferred_revenue |
| `deferred_revenue_non_current` | int | deferred_revenue_non_current |
| `deferred_tax_liabilities_non_current` | int | deferred_tax_liabilities_non_current |
| `goodwill` | int | goodwill |
| `goodwill_and_intangible_assets` | int | goodwill_and_intangible_assets |
| `intangible_assets` | int | intangible_assets |
| `inventory` | int | inventory |
| `long_term_debt` | int | long_term_debt |
| `long_term_investments` | int | long_term_investments |
| `minority_interest` | int | minority_interest |
| `net_debt` | int | net_debt |
| `net_receivables` | int | net_receivables |
| `other_assets` | int | other_assets |
| `other_current_assets` | int | other_current_assets |
| `other_current_liabilities` | int | other_current_liabilities |
| `other_liabilities` | int | other_liabilities |
| `other_non_current_assets` | int | other_non_current_assets |
| `other_non_current_liabilities` | int | other_non_current_liabilities |
| `other_payables` | int | other_payables |
| `other_receivables` | int | other_receivables |
| `other_total_stockholders_equity` | int | other_total_stockholders_equity |
| `preferred_stock` | int | preferred_stock |
| `prepaids` | int | prepaids |
| `property_plant_equipment_net` | int | property_plant_equipment_net |
| `retained_earnings` | int | retained_earnings |
| `short_term_debt` | int | short_term_debt |
| `short_term_investments` | int | short_term_investments |
| `tax_assets` | int | tax_assets |
| `tax_payables` | int | tax_payables |
| `total_assets` | int | total_assets |
| `total_current_assets` | int | total_current_assets |
| `total_current_liabilities` | int | total_current_liabilities |
| `total_debt` | int | total_debt |
| `total_equity` | int | total_equity |
| `total_investments` | int | total_investments |
| `total_liabilities` | int | total_liabilities |
| `total_liabilities_and_total_equity` | int | total_liabilities_and_total_equity |
| `total_non_current_assets` | int | total_non_current_assets |
| `total_non_current_liabilities` | int | total_non_current_liabilities |
| `total_payables` | int | total_payables |
| `total_stockholders_equity` | int | total_stockholders_equity |
| `treasury_stock` | int | treasury_stock |

### `stocks.fundamental.cash`

现金流量表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' \| 'filing_date' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | The end date of the reporting period. |
| `fiscal_period` | str | The fiscal period of the report. |
| `fiscal_year` | int | The fiscal year of the fiscal period. |
| `filing_date` | date | filing_date |
| `accepted_date` | datetime | accepted_date |
| `cik` | str | cik |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `accounts_payables` | int | accounts_payables |
| `accounts_receivables` | int | accounts_receivables |
| `acquisitions_net` | int | acquisitions_net |
| `capital_expenditure` | int | capital_expenditure |
| `cash_at_beginning_of_period` | int | cash_at_beginning_of_period |
| `cash_at_end_of_period` | int | cash_at_end_of_period |
| `change_in_working_capital` | int | change_in_working_capital |
| `common_dividends_paid` | int | common_dividends_paid |
| `common_stock_issuance` | int | common_stock_issuance |
| `common_stock_repurchased` | int | common_stock_repurchased |
| `deferred_income_tax` | int | deferred_income_tax |
| `depreciation_and_amortization` | int | depreciation_and_amortization |
| `effect_of_forex_changes_on_cash` | int | effect_of_forex_changes_on_cash |
| `free_cash_flow` | int | free_cash_flow |
| `income_taxes_paid` | int | income_taxes_paid |
| `interest_paid` | int | interest_paid |
| `inventory` | int | inventory |
| `investments_in_property_plant_and_equipment` | int | investments_in_property_plant_and_equipment |
| `long_term_net_debt_issuance` | int | long_term_net_debt_issuance |
| `net_cash_provided_by_financing_activities` | int | net_cash_provided_by_financing_activities |
| `net_cash_provided_by_investing_activities` | int | net_cash_provided_by_investing_activities |
| `net_cash_provided_by_operating_activities` | int | net_cash_provided_by_operating_activities |
| `net_change_in_cash` | int | net_change_in_cash |
| `net_common_stock_issuance` | int | net_common_stock_issuance |
| `net_debt_issuance` | int | net_debt_issuance |
| `net_dividends_paid` | int | net_dividends_paid |
| `net_income` | int | net_income |
| `net_preferred_stock_issuance` | int | net_preferred_stock_issuance |
| `net_stock_issuance` | int | net_stock_issuance |
| `operating_cash_flow` | int | operating_cash_flow |
| `other_financing_activities` | int | other_financing_activities |
| `other_investing_activities` | int | other_investing_activities |
| `other_non_cash_items` | int | other_non_cash_items |
| `other_working_capital` | int | other_working_capital |
| `preferred_dividends_paid` | int | preferred_dividends_paid |
| `purchases_of_investments` | int | purchases_of_investments |
| `sales_maturities_of_investments` | int | sales_maturities_of_investments |
| `short_term_net_debt_issuance` | int | short_term_net_debt_issuance |
| `stock_based_compensation` | int | stock_based_compensation |

### `stocks.fundamental.income`

利润表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' \| 'filing_date' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | The end date of the reporting period. |
| `fiscal_period` | str | The fiscal period of the report. |
| `fiscal_year` | int | The fiscal year of the fiscal period. |
| `filing_date` | date | filing_date |
| `accepted_date` | datetime | accepted_date |
| `cik` | str | cik |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `revenue` | int | revenue |
| `cost_of_revenue` | int | cost_of_revenue |
| `gross_profit` | int | gross_profit |
| `general_and_admin_expense` | int | general_and_admin_expense |
| `research_and_development_expense` | int | research_and_development_expense |
| `selling_and_marketing_expense` | int | selling_and_marketing_expense |
| `selling_general_and_admin_expense` | int | selling_general_and_admin_expense |
| `other_expenses` | int | other_expenses |
| `total_operating_expenses` | int | total_operating_expenses |
| `cost_and_expenses` | int | cost_and_expenses |
| `interest_income` | int | interest_income |
| `total_interest_expense` | int | total_interest_expense |
| `net_interest_income` | int | net_interest_income |
| `depreciation_and_amortization` | int | depreciation_and_amortization |
| `ebit` | int | ebit |
| `ebitda` | int | ebitda |
| `total_operating_income` | int | total_operating_income |
| `non_operating_income_excluding_interest` | int | non_operating_income_excluding_interest |
| `net_income_from_continuing_operations` | int | net_income_from_continuing_operations |
| `net_income_from_discontinued_operations` | int | net_income_from_discontinued_operations |
| `total_other_income_expenses` | int | total_other_income_expenses |
| `total_pre_tax_income` | int | total_pre_tax_income |
| `income_tax_expense` | int | income_tax_expense |
| `other_adjustments_to_net_income` | int | other_adjustments_to_net_income |
| `net_income_deductions` | int | net_income_deductions |
| `consolidated_net_income` | int | consolidated_net_income |
| `bottom_line_net_income` | int | bottom_line_net_income |
| `basic_earnings_per_share` | float | basic_earnings_per_share |
| `diluted_earnings_per_share` | float | diluted_earnings_per_share |
| `weighted_average_basic_shares_outstanding` | int | weighted_average_basic_shares_outstanding |
| `weighted_average_diluted_shares_outstanding` | int | weighted_average_diluted_shares_outstanding |

### `stocks.fundamental.ratios`

财务比率（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `period_ending` | date | The date of the data. |
| `fiscal_period` | str | Period of the financial ratios. |
| `fiscal_year` | int | Fiscal year. |
| `reported_currency` | str | reported_currency |
| `asset_turnover` | float | asset_turnover |
| `book_value_per_share` | float | book_value_per_share |
| `bottom_line_profit_margin` | float | bottom_line_profit_margin |
| `capex_per_share` | float | capex_per_share |
| `capital_expenditure_coverage_ratio` | float | capital_expenditure_coverage_ratio |
| `cash_per_share` | float | cash_per_share |
| `cash_ratio` | float | cash_ratio |
| `continuous_operations_profit_margin` | float | continuous_operations_profit_margin |
| `current_ratio` | float | current_ratio |
| `debt_service_coverage_ratio` | float | debt_service_coverage_ratio |
| `debt_to_assets_ratio` | float | debt_to_assets_ratio |
| `debt_to_capital_ratio` | float | debt_to_capital_ratio |
| `debt_to_equity_ratio` | float | debt_to_equity_ratio |
| `debt_to_market_cap` | float | debt_to_market_cap |
| `dividend_paid_and_capex_coverage_ratio` | float | dividend_paid_and_capex_coverage_ratio |
| `dividend_payout_ratio` | float | dividend_payout_ratio |
| `dividend_per_share` | float | dividend_per_share |
| `dividend_yield` | float | dividend_yield |
| `dividend_yield_percentage` | float | dividend_yield_percentage |
| `ebit_margin` | float | ebit_margin |
| `ebitda_margin` | float | ebitda_margin |
| `ebt_per_ebit` | float | ebt_per_ebit |
| `effective_tax_rate` | float | effective_tax_rate |
| `enterprise_value_multiple` | float | enterprise_value_multiple |
| `financial_leverage_ratio` | float | financial_leverage_ratio |
| `fixed_asset_turnover` | float | fixed_asset_turnover |
| `forward_price_to_earnings_growth_ratio` | float | forward_price_to_earnings_growth_ratio |
| `free_cash_flow_operating_cash_flow_ratio` | float | free_cash_flow_operating_cash_flow_ratio |
| `free_cash_flow_per_share` | float | free_cash_flow_per_share |
| `gross_profit_margin` | float | gross_profit_margin |
| `interest_coverage_ratio` | float | interest_coverage_ratio |
| `interest_debt_per_share` | float | interest_debt_per_share |
| `inventory_turnover` | float | inventory_turnover |
| `long_term_debt_to_capital_ratio` | float | long_term_debt_to_capital_ratio |
| `net_income_per_ebt` | float | net_income_per_ebt |
| `net_income_per_share` | float | net_income_per_share |
| `net_profit_margin` | float | net_profit_margin |
| `operating_cash_flow_coverage_ratio` | float | operating_cash_flow_coverage_ratio |
| `operating_cash_flow_per_share` | float | operating_cash_flow_per_share |
| `operating_cash_flow_ratio` | float | operating_cash_flow_ratio |
| `operating_cash_flow_sales_ratio` | float | operating_cash_flow_sales_ratio |
| `operating_profit_margin` | float | operating_profit_margin |
| `payables_turnover` | float | payables_turnover |
| `pretax_profit_margin` | float | pretax_profit_margin |
| `price_to_book_ratio` | float | price_to_book_ratio |
| `price_to_earnings_growth_ratio` | float | price_to_earnings_growth_ratio |
| `price_to_earnings_ratio` | float | price_to_earnings_ratio |
| `price_to_fair_value` | float | price_to_fair_value |
| `price_to_free_cash_flow_ratio` | float | price_to_free_cash_flow_ratio |
| `price_to_operating_cash_flow_ratio` | float | price_to_operating_cash_flow_ratio |
| `price_to_sales_ratio` | float | price_to_sales_ratio |
| `quick_ratio` | float | quick_ratio |
| `receivables_turnover` | float | receivables_turnover |
| `revenue_per_share` | float | revenue_per_share |
| `shareholders_equity_per_share` | float | shareholders_equity_per_share |
| `short_term_operating_cash_flow_coverage_ratio` | float | short_term_operating_cash_flow_coverage_ratio |
| `solvency_ratio` | float | solvency_ratio |
| `tangible_book_value_per_share` | float | tangible_book_value_per_share |
| `working_capital_turnover_ratio` | float | working_capital_turnover_ratio |

### `stocks.insider-trading`

内部人交易（ConvexValue/FMP），按 filing_date 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--transaction-type` | str | 否 | — | FMP transaction code, e.g. P-Purchase, S-Sale. Server-side filter. |
| `--after` | str | 否 | — | Only trades after this date (YYYY-MM-DD). Server-side filter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--sort-by` | 'filing_date' \| 'transaction_date' \| 'symbol' | 否 | `filing_date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `company_cik` | str | CIK number of the company. |
| `filing_date` | date \| datetime | Filing date of the trade. |
| `transaction_date` | date | Date of the transaction. |
| `owner_cik` | int \| str | Reporting individual's CIK. |
| `owner_name` | str | Name of the reporting individual. |
| `owner_title` | str | The title held by the reporting individual. |
| `ownership_type` | str | Type of ownership, e.g., direct or indirect. |
| `transaction_type` | str | Type of transaction being reported. |
| `acquisition_or_disposition` | str | Acquisition or disposition of the shares. |
| `security_type` | str | The type of security transacted. |
| `securities_owned` | float | Number of securities owned by the reporting individual. |
| `securities_transacted` | float | Number of securities transacted by the reporting individual. |
| `transaction_price` | float | The price of the transaction. |
| `filing_url` | str | Link to the filing. |
| `form_type` | str | form_type |

### `technical.indicators`

技术指标（基于路由历史价格计算）；limit 取最新 N 根

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get technical indicators for. |
| `--start-date` | date | 否 | — | Start date of the historical data. |
| `--end-date` | date | 否 | — | End date of the historical data. |
| `--interval` | str | 否 | `1d` | Price interval, e.g. 1d, 1w, 5m, 15m, 30m, 60m. |
| `--adjusted` | bool | 否 | false | Whether to request adjusted prices. |
| `--indicators` | list['rsi' \| 'macd' \| 'sma' \| 'ema' \| 'bbands' \| 'atr' \| 'stoch' \| 'vwap'] | 否 | `[rsi, macd, sma, ema, bbands, atr, stoch, vwap]` | Technical indicators to compute. |
| `--rsi-length` | int | 否 | `14` | RSI lookback period. |
| `--macd-fast` | int | 否 | `12` | MACD fast EMA period. |
| `--macd-slow` | int | 否 | `26` | MACD slow EMA period. |
| `--macd-signal` | int | 否 | `9` | MACD signal EMA period. |
| `--sma-lengths` | list[int] | 否 | `[20, 50]` | SMA periods to compute. |
| `--ema-lengths` | list[int] | 否 | `[20]` | EMA periods to compute. |
| `--bbands-length` | int | 否 | `20` | Bollinger Bands lookback period. |
| `--bbands-std` | float | 否 | `2.0` | Bollinger Bands standard deviation multiplier. |
| `--atr-length` | int | 否 | `14` | ATR lookback period. |
| `--stoch-k` | int | 否 | `14` | Stochastic oscillator K period. |
| `--stoch-d` | int | 否 | `3` | Stochastic oscillator D period. |
| `--limit` | int | 否 | — | Keep only the newest N bars (applied locally after indicators are computed). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date \| datetime | Date of the observation. |
| `open` | float | Open price. |
| `high` | float | High price. |
| `low` | float | Low price. |
| `close` | float | Close price. |
| `volume` | int \| float | Trading volume. |
| `symbol` | str | Requested symbol. |
| `source` | str | Selected data source. |
| `rsi` | float | Relative Strength Index. |
| `macd` | float | MACD line. |
| `macd_signal` | float | MACD signal line. |
| `macd_histogram` | float | MACD histogram. |
| `sma_20` | float | 20-period simple moving average. |
| `sma_50` | float | 50-period simple moving average. |
| `ema_20` | float | 20-period exponential moving average. |
| `bbands_upper` | float | Bollinger Bands upper band. |
| `bbands_middle` | float | Bollinger Bands middle band. |
| `bbands_lower` | float | Bollinger Bands lower band. |
| `atr` | float | Average True Range. |
| `stoch_k` | float | Stochastic oscillator K value. |
| `stoch_d` | float | Stochastic oscillator D value. |
| `vwap` | float | Volume weighted average price. |
<!-- END GENERATED: details -->

## 批量查询

`batch` 在 README 中手工维护（库本身没有 batch 命令）。每个子查询走与单条命令完全相同的 `api.fetch`，不按命令注入默认 limit，`limit`/`news_limit`/`interval` 只有显式传入时才传给子查询。

```bash
# 内置模板（--interval 仅传给 equity-overview / index-detail 的历史价格子查询）
openbb-agent-cli batch --template equity-overview --symbol AAPL --start-date 2026-04-01 --end-date 2026-04-30
openbb-agent-cli batch --template index-detail --symbol 000300.XSHG --region cn --interval 5m --limit 100
openbb-agent-cli batch --template market-overview --region cn --limit 20
openbb-agent-cli batch --template macro-overview --country china --start-date 2026-01-01

# 自定义查询数组（params 与单条命令参数一致）
openbb-agent-cli batch --queries '[
  {"name":"quote","command":"equity.price.quote","params":{"symbol":"AAPL"}},
  {"name":"news","command":"news.company","params":{"symbol":"AAPL","limit":10}}
]'
```

| 模板 | 子查询 |
| :--- | :--- |
| `equity-overview` | `equity.price.quote`、`equity.price.historical`、`news.company` |
| `market-overview` | `index.snapshots`、`equity.screener`（`volume_min=1` 作为真实过滤条件）、`news.world` |
| `macro-overview` | `economy.gdp.nominal`、`economy.cpi`、`economy.indicators`（PMI）、`economy.calendar` |
| `index-detail` | `index.snapshots`、`index.price.historical` |

| 参数 | 说明 |
| :--- | :--- |
| `--queries` | 自定义查询 JSON 数组 |
| `--template` | 内置模板名称 |
| `--symbol` | 股票/指数代码（equity-overview、index-detail 需要） |
| `--region` | 市场区域 (cn/us/hk)，默认 cn |
| `--country` | 国家，默认 china |
| `--start-date` / `--end-date` | 日期范围 |
| `--limit` | 历史价格 / 筛选返回条数（显式传入才下传） |
| `--news-limit` | 新闻返回条数（显式传入才下传） |
| `--interval` | 历史价格子查询的周期 |
| `--max-workers` | 兼容保留，当前串行执行 |

## 环境变量

- `CV_API_KEY`：ConvexValue（期权链补字段、期权筛选/SQL/历史、FMP 基本面）。
- `SCHWAB_API_BASE_URL` / `SCHWAB_API_KEY`：schwab-api 服务，`derivatives.options.chain` 必需，美股行情/报价优先源。
- `TDX_API_BASE_URL` / `TDX_API_KEY`：tdx-api 服务，A 股/港股/期货主源。
- `TICKFLOW_API_KEY`、`FINNHUB_API_KEY`：可选数据源。
- 数据源配置文件见 `openbb_finance.toml`（示例：`openbb_finance/openbb_finance.toml.example`）。

## 开发

```bash
uv run --package openbb-agent-cli pytest openbb-agent-cli/tests -q
# 重新生成 README 生成区段与 fields.md
uv run --package openbb-finance python -m openbb_finance.docs
```
