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
- 列表与分页类命令（`equity.filings`、`government.trades`、`equity.insider-trading`、`equity.ownership.holders`/`form-13f`、`equity.share-statistics`、`news.*`、`economy.*`）的 `_meta.page = {offset, limit, returned, total, has_more}`；`total` 在上游未读完时为 `null`。显式 `page` 表示原始上游页号（`_meta.upstream_page`、`omitted_on_page`），与 `offset > 0` 互斥。`mode=directory`（`equity.search` / `etf.search`）读取整份 CV 目录并在本地分页，`total` 精确。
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
# 基本面 / FMP（股票与 ETF 查询统一在 equity.* / etf.* 命名空间）
openbb-agent-cli equity.fundamental.income AAPL --period quarter --limit 4
openbb-agent-cli equity.fundamental.metrics AAPL --period ttm
openbb-agent-cli equity.filings --symbol AAPL --form-type 10-K --to-date 2021-01-15 --limit 5
openbb-agent-cli government.trades --chamber all --limit 10
openbb-agent-cli equity.insider-trading --reporting-name "Musk Elon" --limit 5
openbb-agent-cli equity.profile AAPL --view sec
openbb-agent-cli equity.lookup --cik 0000320193
openbb-agent-cli equity.ownership.form-13f --cik 1067983 --year 2026 --quarter 3 --limit 10
openbb-agent-cli equity.search --query "" --mode directory --offset 2000 --limit 1000
openbb-agent-cli etf.equity-exposure AAPL --limit 5
openbb-agent-cli economy.yield-curve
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
| `economy.indicators` | 宏观经济指标：中国走 AKShare，FMP 专属美国单序列走 ConvexValue，其他国家走 EconDB |
| `economy.risk-premium` | 市场风险溢价（ConvexValue/FMP market-risk-premium，整批快照本地分页） |
| `economy.treasury-rates` | 美国国债收益率（ConvexValue/FMP treasury-rates，≤90 天分段，小数单位） |
| `economy.yield-curve` | 国债收益率曲线（ConvexValue/FMP treasury-rates 按指定日或最近可用交易日，rate 为小数） |
| `equity.compensation` | 高管薪酬（ConvexValue/FMP governance-executive-compensation） |
| `equity.earnings-calendar` | 财报日历（美股 FMP 按挂牌地筛选，中港富途） |
| `equity.employees` | 员工人数（ConvexValue/FMP historical-employee-count；latest=True 取最新报告期） |
| `equity.estimates` | 分析师预测（ConvexValue/FMP），按 date 降序 |
| `equity.executives` | 高管名单（ConvexValue/FMP key-executives） |
| `equity.filings` | SEC 文件（ConvexValue/FMP）：按 symbol/cik 查全类型，或按表格类型 / 财务披露流跨市场查询 |
| `equity.fundamental.balance` | 资产负债表（ConvexValue/FMP），按 period_ending 降序 |
| `equity.fundamental.balance-growth` | 资产负债表增长（ConvexValue/FMP balance-sheet-statement-growth），按 period_ending 降序 |
| `equity.fundamental.cash` | 现金流量表（ConvexValue/FMP），按 period_ending 降序 |
| `equity.fundamental.cash-growth` | 现金流量表增长（ConvexValue/FMP cash-flow-statement-growth），按 period_ending 降序 |
| `equity.fundamental.historical-eps` | 历史 EPS（ConvexValue/FMP earnings，截至 UTC 今天已披露记录） |
| `equity.fundamental.income` | 利润表（ConvexValue/FMP），按 period_ending 降序 |
| `equity.fundamental.income-growth` | 利润表增长（ConvexValue/FMP income-statement-growth），按 period_ending 降序 |
| `equity.fundamental.metrics` | 关键指标（ConvexValue/FMP key-metrics）：年报 / 季报 / TTM，按 period_ending 降序 |
| `equity.fundamental.ratios` | 财务比率（ConvexValue/FMP）：年报 / 季报 / TTM，按 period_ending 降序 |
| `equity.fundamental.reported` | 原始报表（ConvexValue/FMP as-reported）：利润表 / 资产负债表 / 现金流量表 / 全表，动态列保留 0/0.0/False（动态列） |
| `equity.fundamental.revenue-geographic` | 分地区营收（ConvexValue/FMP revenue-geographic-segmentation） |
| `equity.fundamental.revenue-segment` | 分业务线营收（ConvexValue/FMP revenue-product-segmentation） |
| `equity.fundamental.transcript` | 电话会议纪要（ConvexValue/FMP earning-call-transcript；缺年/季时取目录最新匹配） |
| `equity.insider-trading` | 内部人交易（ConvexValue/FMP）：按 symbol / reporting_cik / reporting_name 查询，或统计 |
| `equity.lookup` | 标识查询（ConvexValue/FMP search-cik / cusip / isin / exchange-variants，四选一） |
| `equity.market-cap` | 市值（ConvexValue/FMP）：历史 / 单股快照 / 显式多股快照 |
| `equity.ownership.filings` | 13F-HR 申报列表（ConvexValue/FMP latest / dates，机构可无股票代码） |
| `equity.ownership.form-13f` | 13F-HR 持仓明细（ConvexValue/FMP extract，按机构 CIK 与期次分页） |
| `equity.ownership.holders` | 机构持有人分析（ConvexValue/FMP extract-analytics/holder，分页） |
| `equity.ownership.institutional` | 机构持仓汇总（ConvexValue/FMP symbol-positions-summary） |
| `equity.peers` | 同行公司（ConvexValue/FMP stock-peers），按市值降序 |
| `equity.price.historical` | 股票历史 K 线（多源回退路由）；limit 取最新 N 根 |
| `equity.price.quote` | 股票实时报价（多源回退路由） |
| `equity.profile` | 公司资料（ConvexValue/FMP profile / profile-cik / sec-profile） |
| `equity.screener` | 股票筛选（TradingView）；需至少一个真实过滤条件，字段名用 equity.screener.fields 发现（动态列） |
| `equity.screener.fields` | 发现 equity.screener 可用的 StockField 过滤字段名（--search 模糊匹配 / --all 全量） |
| `equity.search` | 股票搜索（多源回退路由，ConvexValue 末位回退；mode=directory 读取 CV 股票目录） |
| `equity.share-statistics` | 流通股统计（ConvexValue/FMP shares-float / shares-float-all 全市场分页） |
| `etf.countries` | ETF 国家权重（ConvexValue/FMP etf/country-weightings，百分数转小数） |
| `etf.equity-exposure` | ETF 反向敞口（ConvexValue/FMP etf/asset-exposure：输入股票，输出持有它的 ETF） |
| `etf.historical` | ETF 历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根 |
| `etf.holdings` | ETF 持仓明细（ConvexValue/FMP）；limit 本地截断，sort_by 先全量排序 |
| `etf.info` | ETF 资料（ConvexValue/FMP etf/info） |
| `etf.nport-disclosure` | 基金 N-PORT 持仓（ConvexValue/FMP funds/disclosure；缺年/季时取目录最新匹配） |
| `etf.search` | ETF 搜索（单源：eastmoney；mode=directory 读取 CV ETF 目录） |
| `etf.sectors` | ETF 行业权重（ConvexValue/FMP） |
| `futures.price.historical` | 期货历史 K 线（tdx → akshare 回退）；limit 取最新 N 根 |
| `futures.price.quote` | 期货实时报价（单源：tdx） |
| `futures.search` | 期货合约搜索（tdx → akshare 回退）：品种码 / 用户 symbol / 中文名 |
| `government.trades` | 国会交易披露（ConvexValue/FMP）：参议院 / 众议院 / 两院合并 |
| `index.available` | 可用指数列表（tickflow 宇宙 → CV index-list 回退，静态目录按 symbol 合并兜底） |
| `index.constituents` | 指数成分（ConvexValue/FMP sp500 / nasdaq / dowjones；historical=True 取历史增删） |
| `index.price.historical` | 指数历史 K 线（多源回退路由，支持分钟线）；limit 取最新 N 根 |
| `index.search` | 指数搜索（单源：eastmoney） |
| `index.snapshots` | 指数快照（多源回退：tickflow → eastmoney）；region 默认 us |
| `news.company` | 公司新闻（美股 Finnhub + FMP 并集，中港富途关键词搜索，省略 symbol 取全市场；kind=press-releases 公告） |
| `news.world` | 全球新闻（Finnhub + FMP + 富途快讯按有效 URL 并集；category=forex/crypto/articles 单走 FMP） |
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

宏观经济指标：中国走 AKShare，FMP 专属美国单序列走 ConvexValue，其他国家走 EconDB

- China uses AKShare (GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI); FMP-exclusive US single series (30YearFixedRateMortgageAverage, 15YearFixedRateMortgageAverage) use ConvexValue; other countries use EconDB.
- Known boundary: upstream failures the provider reports as EmptyDataError surface as an empty success.
- source=auto (default): China -> AKShare; an FMP-exclusive US single series without frequency/transform (30YearFixedRateMortgageAverage, 15YearFixedRateMortgageAverage) -> ConvexValue economic-indicators; everything else -> EconDB.
- source=convexvalue: any single FMP series name, US only (country=US or omitted), refuses main, multiple indicators and frequency/transform. Rows are requested by name: date/name/value map to the standard record with country=US, source=convexvalue, zeros kept. Without dates the upstream's latest stretch is read; with dates at most 360 days per segment (a lone end_date looks back 365 days), de-duplicated by date and series.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Indicator symbol. China/AKShare: GDP, GDP_YOY, CPI, CPI_YOY, PPI, PMI. EconDB: base symbols (GDP, CPI, ...), comma-separated, or 'main'. |
| `--country` | str \| list[str] | 否 | — | ISO codes or country names, comma-separated. China (china/cn/中国) uses AKShare. symbol='main' accepts at most one country. |
| `--frequency` | str | 否 | — | Frequency (EconDB: annual/quarter/month; only valid with symbol 'main'). |
| `--transform` | 'toya' \| 'tpop' \| 'tusd' \| 'tpgp' | 否 | — | EconDB transformation: tpop (previous period), toya (year ago), tusd (USD), tpgp (% of GDP). |
| `--start-date` | date | 否 | — | Start date (YYYY-MM-DD). |
| `--end-date` | date | 否 | — | End date (YYYY-MM-DD). |
| `--use-cache` | bool | 否 | true | EconDB: cache the request for one day. |
| `--source` | 'auto' \| 'convexvalue' | 否 | `auto` | auto (default: China AKShare, FMP-exclusive US single series ConvexValue, others EconDB) or convexvalue (any single FMP economic-indicators series name; US only, no frequency/transform). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | The date of the data. |
| `symbol_root` | str | The root symbol for the indicator (e.g. GDP). |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `country` | str | The country represented by the data. |
| `value` | int \| float | value |
| `source` | str | Data source: akshare, econdb or convexvalue. |

### `economy.risk-premium`

市场风险溢价（ConvexValue/FMP market-risk-premium，整批快照本地分页）

- market-risk-premium: the whole snapshot (174 countries live) read once, optionally filtered by country (case-insensitive exact name), sorted and paged locally with offset/limit. Premiums are percent points as published.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--country` | str | 否 | — | Filter by country name (case-insensitive). |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Rows to skip (any non-negative offset traverses the snapshot). |
| `--sort-by` | 'country' \| 'continent' \| 'total_equity_risk_premium' \| 'country_risk_premium' | 否 | `country` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `country` | str | Market country. |
| `continent` | str | continent |
| `total_equity_risk_premium` | float | Total equity risk premium (percent points). |
| `country_risk_premium` | float | Country-specific risk premium (percent points). |

### `economy.treasury-rates`

美国国债收益率（ConvexValue/FMP treasury-rates，≤90 天分段，小数单位）

- treasury-rates in <=90-day closed segments (a lone end_date looks back 90 days, a lone start_date reads to today, no dates = the latest stretch), de-duplicated by date, newest first. Every rate is a fraction (4.94% -> 0.0494); a real 0 stays 0.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--start-date` | date | 否 | — | First date (inclusive). |
| `--end-date` | date | 否 | — | Last date (inclusive). A lone end_date looks back 90 days. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | Observation date. |
| `week_4` | float | 4-week bill (fraction). |
| `month_1` | float | 1-month rate (fraction). |
| `month_2` | float | 2-month rate (fraction). |
| `month_3` | float | 3-month rate (fraction). |
| `month_6` | float | 6-month rate (fraction). |
| `year_1` | float | 1-year rate (fraction). |
| `year_2` | float | 2-year rate (fraction). |
| `year_3` | float | 3-year rate (fraction). |
| `year_5` | float | 5-year rate (fraction). |
| `year_7` | float | 7-year rate (fraction). |
| `year_10` | float | 10-year rate (fraction). |
| `year_20` | float | 20-year rate (fraction). |
| `year_30` | float | 30-year rate (fraction). |

### `economy.yield-curve`

国债收益率曲线（ConvexValue/FMP treasury-rates 按指定日或最近可用交易日，rate 为小数）

- treasury-rates for the requested date or, when that day has no observation, the latest earlier trading day; the actual observation date is returned on every row. date defaults to the latest available trading day. rate is a fraction; a missing tenor is null.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--date` | date | 否 | — | Curve date; default the latest available trading day. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | Actual observation date (the requested day or the latest earlier trading day). |
| `maturity` | str | Maturity label (month_1 .. year_30). |
| `rate` | float | Par yield as a fraction (4.94% -> 0.0494). |

### `equity.compensation`

高管薪酬（ConvexValue/FMP governance-executive-compensation）

- governance-executive-compensation; year=-1 (default) keeps the most recent year, 0 keeps every year (sorted by year desc), otherwise that year. accepted_date is read as UTC.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--year` | int | 否 | `-1` | -1 (default): the most recent year in the data; 0: every year available; otherwise that year. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `cik` | str | cik |
| `report_date` | date | report_date |
| `company_name` | str | company_name |
| `executive` | str | executive |
| `year` | int | year |
| `salary` | int \| float | salary |
| `bonus` | int \| float | bonus |
| `stock_award` | int \| float | stock_award |
| `option_award` | int \| float | option_award |
| `incentive_plan_compensation` | int \| float | incentive_plan_compensation |
| `all_other_compensation` | int \| float | all_other_compensation |
| `total` | int \| float | total |
| `accepted_date` | datetime | Acceptance instant (offset-free stamps read as UTC). |
| `url` | str | url |

### `equity.earnings-calendar`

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

### `equity.employees`

员工人数（ConvexValue/FMP historical-employee-count；latest=True 取最新报告期）

- historical-employee-count (the history, optionally bounded by start_date/end_date on the report period, newest first); latest=True reads employee-count and keeps only the newest reporting period.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--latest` | bool | 否 | false | True: only the most recent reporting period (employee-count); False: the history. |
| `--start-date` | date | 否 | — | History only: first report date (inclusive). |
| `--end-date` | date | 否 | — | History only: last report date (inclusive). |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'date' \| 'symbol' | 否 | `date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | Report period end. |
| `symbol` | str | symbol |
| `employees` | int | employees |
| `company_name` | str | company_name |
| `source` | str | Form type the count comes from. |
| `url` | str | Filing URL. |
| `filing_date` | date | filing_date |
| `cik` | str | cik |

### `equity.estimates`

分析师预测（ConvexValue/FMP），按 date 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'date' \| 'symbol' | 否 | `date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `date` | date | The date of the data. |
| `estimated_revenue_low` | int | Estimated revenue low. |
| `estimated_revenue_high` | int | Estimated revenue high. |
| `estimated_revenue_avg` | int | Estimated revenue average. |
| `estimated_sga_expense_low` | int | Estimated SGA expense low. |
| `estimated_sga_expense_high` | int | Estimated SGA expense high. |
| `estimated_sga_expense_avg` | int | Estimated SGA expense average. |
| `estimated_ebitda_low` | int | Estimated EBITDA low. |
| `estimated_ebitda_high` | int | Estimated EBITDA high. |
| `estimated_ebitda_avg` | int | Estimated EBITDA average. |
| `estimated_ebit_low` | int | Estimated EBIT low. |
| `estimated_ebit_high` | int | Estimated EBIT high. |
| `estimated_ebit_avg` | int | Estimated EBIT average. |
| `estimated_net_income_low` | int | Estimated net income low. |
| `estimated_net_income_high` | int | Estimated net income high. |
| `estimated_net_income_avg` | int | Estimated net income average. |
| `estimated_eps_avg` | float | Estimated EPS average. |
| `estimated_eps_high` | float | Estimated EPS high. |
| `estimated_eps_low` | float | Estimated EPS low. |
| `number_analyst_estimated_revenue` | int | Number of analysts who estimated revenue. |
| `number_analysts_estimated_eps` | int | Number of analysts who estimated EPS. |

### `equity.executives`

高管名单（ConvexValue/FMP key-executives）

- key-executives; limit truncates locally.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `title` | str | title |
| `name` | str | name |
| `pay` | int \| float | pay |
| `currency_pay` | str | currency_pay |
| `gender` | str | gender |
| `year_born` | int | year_born |
| `symbol` | str | symbol |
| `since` | str | Year in role (as published). |

### `equity.filings`

SEC 文件（ConvexValue/FMP）：按 symbol/cik 查全类型，或按表格类型 / 财务披露流跨市场查询

- symbol or cik (mutually exclusive) reads sec-filings-search/{symbol,cik}: every form type, filtered locally by form_type. Without a security: form_type -> sec-filings-search/form-type, has_financials=True -> sec-filings-financials, neither -> sec-filings-8k. The financial-disclosures stream is mutually exclusive with form_type.
- Dates are UTC closed intervals on the acceptance day (acceptedDate): a lone to_date=D looks back 365 days with a security and 90 days without (from = D-(W-1)); a lone from_date reads to UTC today. filing_date is the filing calendar day and may fall outside the window.
- accepted_date / filing_date keep date precision; accepted_at carries the full upstream instant (null for a date-only row). An offset-free upstream stamp is read as UTC by convention; an explicit offset is honoured.
- Single-entity (symbol/cik) lists: limit None (default) reads everything within the budget. Cross-market (form-type / financials / 8-K): forced paging, limit defaults to 200 (cap 1000), offset 0..1000, _meta.page = {offset, limit, returned, total, has_more}. Pages are read from page 0 (request size 100 per security, 200 cross-market), filtered and de-duplicated, sorted once and sliced at [offset, offset+limit). Only sort_by=accepted_date desc (the endpoint's own order) stops early; other sorts read to the empty page. An explicit page is the raw upstream page (mutually exclusive with offset > 0) and is recorded in _meta (upstream_page, upstream_page_size, omitted_on_page). Every main request failing is QUERY_ERROR; partial failures keep the rows read with metadata.coverage and total=null.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Ticker. Mutually exclusive with cik. |
| `--cik` | str | 否 | — | CIK (leading zeros kept). Mutually exclusive with symbol. |
| `--form-type` | str | 否 | — | SEC form type. With symbol/cik: a local filter over every form type. Without: selects sec-filings-search/form-type (default window 90 days). |
| `--has-financials` | bool | 否 | — | Without symbol/cik: True selects the sec-filings-financials stream (10-K/10-Q/8-K with financial data). Mutually exclusive with form_type. |
| `--from-date` | date | 否 | — | Start date (YYYY-MM-DD, inclusive) on the acceptance UTC day. Default: 365 days ending on to_date with a security, 90 days otherwise; a lone from_date reads to UTC today. |
| `--to-date` | date | 否 | — | End date (YYYY-MM-DD, inclusive) on the acceptance UTC day. |
| `--limit` | int | 否 | — | Max records after sorting. With symbol/cik: None (default) reads everything within the window and the request budget. Without a security the list is forced-paged: None means the default 200 and the cap is 1000. |
| `--offset` | int | 否 | `0` | Rows to skip in the merged, sorted result (0 when an explicit page is given). |
| `--page` | int | 否 | — | Raw upstream page number (0-based); mutually exclusive with offset > 0. |
| `--sort-by` | 'filing_date' \| 'accepted_date' \| 'symbol' | 否 | `filing_date` | Sort field (local). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction (local). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `filing_date` | date | The date of the filing. |
| `report_type` | str | Type of filing. |
| `report_url` | str | URL to the actual report. |
| `accepted_date` | date | Acceptance day: the UTC day of the full instant when the upstream prints a time, else the printed date. |
| `accepted_at` | datetime | Full acceptance instant (UTC). Null when the upstream prints a date only. An offset-free upstream stamp is read as UTC. |
| `cik` | str | cik |
| `symbol` | str | symbol |
| `has_financials` | bool | has_financials |
| `link` | str | Standard filing URL (the index page). |

### `equity.fundamental.balance`

资产负债表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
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

### `equity.fundamental.balance-growth`

资产负债表增长（ConvexValue/FMP balance-sheet-statement-growth），按 period_ending 降序

- balance-sheet-statement-growth, period=annual (default) / quarter; the upstream reportedCurrency maps onto the standard currency field.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | period_ending |
| `fiscal_period` | str | fiscal_period |
| `fiscal_year` | int | fiscal_year |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `growth_cash_and_cash_equivalents` | float | growth_cash_and_cash_equivalents |
| `growth_short_term_investments` | float | growth_short_term_investments |
| `growth_cash_and_short_term_investments` | float | growth_cash_and_short_term_investments |
| `growth_accounts_receivables` | float | growth_accounts_receivables |
| `growth_other_receivables` | float | growth_other_receivables |
| `growth_net_receivables` | float | growth_net_receivables |
| `growth_inventory` | float | growth_inventory |
| `growth_other_current_assets` | float | growth_other_current_assets |
| `growth_total_current_assets` | float | growth_total_current_assets |
| `growth_property_plant_equipment_net` | float | growth_property_plant_equipment_net |
| `growth_goodwill` | float | growth_goodwill |
| `growth_intangible_assets` | float | growth_intangible_assets |
| `growth_goodwill_and_intangible_assets` | float | growth_goodwill_and_intangible_assets |
| `growth_long_term_investments` | float | growth_long_term_investments |
| `growth_tax_assets` | float | growth_tax_assets |
| `growth_other_non_current_assets` | float | growth_other_non_current_assets |
| `growth_total_non_current_assets` | float | growth_total_non_current_assets |
| `growth_other_assets` | float | growth_other_assets |
| `growth_total_assets` | float | growth_total_assets |
| `growth_account_payables` | float | growth_account_payables |
| `growth_other_payables` | float | growth_other_payables |
| `growth_total_payables` | float | growth_total_payables |
| `growth_accrued_expenses` | float | growth_accrued_expenses |
| `growth_prepaid_expenses` | float | growth_prepaid_expenses |
| `growth_capital_lease_obligations_current` | float | growth_capital_lease_obligations_current |
| `growth_short_term_debt` | float | growth_short_term_debt |
| `growth_tax_payables` | float | growth_tax_payables |
| `growth_deferred_revenue` | float | growth_deferred_revenue |
| `growth_other_current_liabilities` | float | growth_other_current_liabilities |
| `growth_total_current_liabilities` | float | growth_total_current_liabilities |
| `growth_deferred_revenue_non_current` | float | growth_deferred_revenue_non_current |
| `growth_long_term_debt` | float | growth_long_term_debt |
| `growth_deferred_tax_liabilities_non_current` | float | growth_deferred_tax_liabilities_non_current |
| `growth_other_non_current_liabilities` | float | growth_other_non_current_liabilities |
| `growth_total_non_current_liabilities` | float | growth_total_non_current_liabilities |
| `growth_other_liabilities` | float | growth_other_liabilities |
| `growth_total_liabilities` | float | growth_total_liabilities |
| `growth_retained_earnings` | float | growth_retained_earnings |
| `growth_accumulated_other_comprehensive_income` | float | growth_accumulated_other_comprehensive_income |
| `growth_minority_interest` | float | growth_minority_interest |
| `growth_additional_paid_in_capital` | float | growth_additional_paid_in_capital |
| `growth_other_total_shareholders_equity` | float | growth_other_total_shareholders_equity |
| `growth_total_shareholders_equity` | float | growth_total_shareholders_equity |
| `growth_common_stock` | float | growth_common_stock |
| `growth_preferred_stock` | float | growth_preferred_stock |
| `growth_treasury_stock` | float | growth_treasury_stock |
| `growth_total_equity` | float | growth_total_equity |
| `growth_total_liabilities_and_shareholders_equity` | float | growth_total_liabilities_and_shareholders_equity |
| `growth_total_investments` | float | growth_total_investments |
| `growth_total_debt` | float | growth_total_debt |
| `growth_net_debt` | float | growth_net_debt |

### `equity.fundamental.cash`

现金流量表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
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

### `equity.fundamental.cash-growth`

现金流量表增长（ConvexValue/FMP cash-flow-statement-growth），按 period_ending 降序

- cash-flow-statement-growth, period=annual (default) / quarter; the upstream 'Activites' spellings of four activity keys are corrected.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | period_ending |
| `fiscal_period` | str | fiscal_period |
| `fiscal_year` | int | fiscal_year |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `growth_net_income` | float | growth_net_income |
| `growth_depreciation_and_amortization` | float | growth_depreciation_and_amortization |
| `growth_deferred_income_tax` | float | growth_deferred_income_tax |
| `growth_stock_based_compensation` | float | growth_stock_based_compensation |
| `growth_change_in_working_capital` | float | growth_change_in_working_capital |
| `growth_account_receivables` | float | growth_account_receivables |
| `growth_inventory` | float | growth_inventory |
| `growth_account_payable` | float | growth_account_payable |
| `growth_other_working_capital` | float | growth_other_working_capital |
| `growth_other_non_cash_items` | float | growth_other_non_cash_items |
| `growth_net_cash_from_operating_activities` | float | growth_net_cash_from_operating_activities |
| `growth_purchase_of_property_plant_and_equipment` | float | growth_purchase_of_property_plant_and_equipment |
| `growth_acquisitions` | float | growth_acquisitions |
| `growth_purchase_of_investment_securities` | float | growth_purchase_of_investment_securities |
| `growth_sale_and_maturity_of_investments` | float | growth_sale_and_maturity_of_investments |
| `growth_other_investing_activities` | float | growth_other_investing_activities |
| `growth_net_cash_from_investing_activities` | float | growth_net_cash_from_investing_activities |
| `growth_short_term_net_debt_issuance` | float | growth_short_term_net_debt_issuance |
| `growth_long_term_net_debt_issuance` | float | growth_long_term_net_debt_issuance |
| `growth_net_debt_issuance` | float | growth_net_debt_issuance |
| `growth_repayment_of_debt` | float | growth_repayment_of_debt |
| `growth_common_equity_issuance` | float | growth_common_equity_issuance |
| `growth_common_equity_repurchased` | float | growth_common_equity_repurchased |
| `growth_net_equity_issuance` | float | growth_net_equity_issuance |
| `growth_dividends_paid` | float | growth_dividends_paid |
| `growth_preferred_dividends_paid` | float | growth_preferred_dividends_paid |
| `growth_other_financing_activities` | float | growth_other_financing_activities |
| `growth_net_cash_from_financing_activities` | float | growth_net_cash_from_financing_activities |
| `growth_effect_of_exchange_rate_changes_on_cash` | float | growth_effect_of_exchange_rate_changes_on_cash |
| `growth_net_change_in_cash_and_equivalents` | float | growth_net_change_in_cash_and_equivalents |
| `growth_cash_at_beginning_of_period` | float | growth_cash_at_beginning_of_period |
| `growth_cash_at_end_of_period` | float | growth_cash_at_end_of_period |
| `growth_operating_cash_flow` | float | growth_operating_cash_flow |
| `growth_capital_expenditure` | float | growth_capital_expenditure |
| `growth_income_taxes_paid` | float | growth_income_taxes_paid |
| `growth_interest_paid` | float | growth_interest_paid |
| `growth_free_cash_flow` | float | growth_free_cash_flow |

### `equity.fundamental.historical-eps`

历史 EPS（ConvexValue/FMP earnings，截至 UTC 今天已披露记录）

- earnings, keeping the records disclosed as of UTC today: report date today or earlier and epsActual or revenueActual a valid number (an actual EPS of 0 counts). Estimate-only rows and future report dates belong to equity.earnings-calendar and are filtered before sorting.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'date' \| 'symbol' | 否 | `date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `date` | date | Report date. |
| `eps_actual` | float | Actual EPS as reported (0 is a value). |
| `eps_estimated` | float | Consensus EPS estimate before the report. |
| `revenue_estimated` | int \| float | Consensus revenue estimate. |
| `revenue_actual` | int \| float | Reported revenue. |
| `updated` | date | Date the provider last refreshed the row. |

### `equity.fundamental.income`

利润表（ConvexValue/FMP），按 period_ending 降序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | period |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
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

### `equity.fundamental.income-growth`

利润表增长（ConvexValue/FMP income-statement-growth），按 period_ending 降序

- income-statement-growth, period=annual (default) / quarter; the endpoint is not paged server-side.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | period_ending |
| `fiscal_period` | str | fiscal_period |
| `fiscal_year` | int | fiscal_year |
| `symbol` | str | symbol |
| `reported_currency` | str | reported_currency |
| `growth_revenue` | float | Growth rate of total revenue. |
| `growth_cost_of_revenue` | float | Growth rate of cost of goods sold. |
| `growth_gross_profit` | float | Growth rate of gross profit. |
| `growth_gross_profit_margin` | float | Growth rate of gross profit margin. |
| `growth_general_and_admin_expense` | float | Growth rate of G&A expenses. |
| `growth_research_and_development_expense` | float | Growth rate of R&D expenses. |
| `growth_selling_and_marketing_expense` | float | Growth rate of selling & marketing. |
| `growth_other_expenses` | float | Growth rate of other operating expenses. |
| `growth_operating_expenses` | float | Growth rate of total operating expenses. |
| `growth_cost_and_expenses` | float | Growth rate of total costs and expenses. |
| `growth_depreciation_and_amortization` | float | Growth rate of D&A. |
| `growth_interest_income` | float | Growth rate of interest income. |
| `growth_interest_expense` | float | Growth rate of interest expenses. |
| `growth_net_interest_income` | float | Growth rate of net interest income. |
| `growth_ebit` | float | Growth rate of EBIT. |
| `growth_ebitda` | float | Growth rate of EBITDA. |
| `growth_operating_income` | float | Growth rate of operating income. |
| `growth_non_operating_income_excluding_interest` | float | growth_non_operating_income_excluding_interest |
| `growth_total_other_income_expenses_net` | float | growth_total_other_income_expenses_net |
| `growth_other_adjustments_to_net_income` | float | growth_other_adjustments_to_net_income |
| `growth_net_income_deductions` | float | growth_net_income_deductions |
| `growth_income_before_tax` | float | Growth rate of income before taxes. |
| `growth_income_tax_expense` | float | Growth rate of income tax expenses. |
| `growth_net_income_from_continuing_operations` | float | growth_net_income_from_continuing_operations |
| `growth_consolidated_net_income` | float | Growth rate of net income. |
| `growth_basic_earings_per_share` | float | Growth rate of EPS. |
| `growth_diluted_earnings_per_share` | float | Growth rate of diluted EPS. |
| `growth_weighted_average_basic_shares_outstanding` | float | growth_weighted_average_basic_shares_outstanding |
| `growth_weighted_average_diluted_shares_outstanding` | float | growth_weighted_average_diluted_shares_outstanding |

### `equity.fundamental.metrics`

关键指标（ConvexValue/FMP key-metrics）：年报 / 季报 / TTM，按 period_ending 降序

- period=annual (default) / quarter read key-metrics; period=ttm reads key-metrics-ttm (one row, TTM suffix stripped onto the standard names, fiscal_period=TTM, period end empty). The CV misspelling researchAndDevelopementToRevenue is mapped onto research_and_development_to_revenue.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | annual (default), quarter or ttm. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `period_ending` | date | Reporting period end; empty for TTM. |
| `fiscal_year` | int | fiscal_year |
| `fiscal_period` | str | fiscal_period |
| `currency` | str | Currency in which the data is reported. |
| `market_cap` | int \| float | Market capitalization. |
| `enterprise_value` | int \| float | Enterprise Value. |
| `ev_to_sales` | float | Enterprise Value to Sales ratio. |
| `ev_to_operating_cash_flow` | float | Enterprise Value to Operating Cash Flow ratio. |
| `ev_to_free_cash_flow` | float | Enterprise Value to Free Cash Flow ratio. |
| `ev_to_ebitda` | float | Enterprise Value to EBITDA ratio. |
| `net_debt_to_ebitda` | float | Net Debt to EBITDA ratio. |
| `current_ratio` | float | Current Ratio. |
| `income_quality` | float | Income Quality. |
| `graham_number` | float | Graham Number. |
| `graham_net_net` | float | Graham Net Net. |
| `tax_burden` | float | Tax Burden. |
| `interest_burden` | float | Interest Burden. |
| `working_capital` | int \| float | Working Capital. |
| `invested_capital` | int \| float | Invested Capital. |
| `return_on_assets` | float | Return on Assets. |
| `operating_return_on_assets` | float | Operating Return on Assets. |
| `return_on_tangible_assets` | float | Return on Tangible Assets. |
| `return_on_equity` | float | Return on Equity. |
| `return_on_invested_capital` | float | Return on Invested Capital. |
| `return_on_capital_employed` | float | Return on Capital Employed. |
| `earnings_yield` | float | Earnings Yield. |
| `free_cash_flow_yield` | float | Free Cash Flow Yield. |
| `capex_to_operating_cash_flow` | float | Capex to Operating Cash Flow. |
| `capex_to_depreciation` | float | Capex to Depreciation. |
| `capex_to_revenue` | float | Capex to Revenue. |
| `sales_general_and_administrative_to_revenue` | float | SG&A to Revenue. |
| `research_and_development_to_revenue` | float | R&D to Revenue. |
| `stock_based_compensation_to_revenue` | float | Stock Based Compensation to Revenue. |
| `intangibles_to_total_assets` | float | Intangibles to Total Assets. |
| `average_receivables` | int \| float | Average Receivables. |
| `average_payables` | int \| float | Average Payables. |
| `average_inventory` | int \| float | Average Inventory. |
| `days_of_sales_outstanding` | float | Days of Sales Outstanding. |
| `days_of_payables_outstanding` | float | Days of Payables Outstanding. |
| `days_of_inventory_outstanding` | float | Days of Inventory Outstanding. |
| `operating_cycle` | float | Operating Cycle. |
| `cash_conversion_cycle` | float | Cash Conversion Cycle. |
| `free_cash_flow_to_equity` | float | Free Cash Flow to Equity. |
| `free_cash_flow_to_firm` | float | Free Cash Flow to Firm. |
| `tangible_asset_value` | int \| float | Tangible Asset Value. |
| `net_current_asset_value` | int \| float | Net Current Asset Value. |

### `equity.fundamental.ratios`

财务比率（ConvexValue/FMP）：年报 / 季报 / TTM，按 period_ending 降序

- period=annual (default) / quarter read ratios; period=ttm reads ratios-ttm (one row): the TTM suffix is stripped onto the standard field names (netIncomePerEBTTTM -> net_income_per_ebt), fiscal_period=TTM and the period end is left empty because the endpoint prints none.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' \| 'ttm' | 否 | `annual` | annual (default), quarter, or ttm (ratios-ttm: the latest trailing-twelve-month row). |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `period_ending` | date | Reporting period end; empty for TTM (not printed upstream). |
| `fiscal_period` | str | FY / Q1..Q4 / TTM. |
| `fiscal_year` | int | fiscal_year |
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
| `net_income_per_ebt` | float | Net income / EBT (alias netIncomePerEBTTTM for ttm). |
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

### `equity.fundamental.reported`

原始报表（ConvexValue/FMP as-reported）：利润表 / 资产负债表 / 现金流量表 / 全表，动态列保留 0/0.0/False

- statement_type=income / balance (default) / cash / full select the *-as-reported endpoint (financial-statement-full-as-reported for full); period=annual / quarter. The result schema is dynamic: the filing's data columns are flattened onto the record and 0, 0.0, False and null each keep their value and type; the standard header (period_ending, fiscal_period, fiscal_year) comes from the row and wins on a key collision. A row without the header is dropped and reported in source_errors.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--statement-type` | 'income' \| 'balance' \| 'cash' \| 'full' | 否 | `balance` | income / balance (default) / cash / full. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段由查询决定（动态列）。

### `equity.fundamental.revenue-geographic`

分地区营收（ConvexValue/FMP revenue-geographic-segmentation）

- revenue-geographic-segmentation (structure=flat), period=annual / quarter: one row per period and region (the 'Segment' suffix is removed); null revenues are skipped, 0 is kept.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'revenue' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | Reporting period end. |
| `fiscal_period` | str | fiscal_period |
| `fiscal_year` | int | fiscal_year |
| `filing_date` | date | filing_date |
| `region` | str | Region (``Segment`` suffix removed). |
| `revenue` | int \| float | Revenue attributed to the region. |
| `symbol` | str | symbol |

### `equity.fundamental.revenue-segment`

分业务线营收（ConvexValue/FMP revenue-product-segmentation）

- revenue-product-segmentation (structure=flat), period=annual / quarter: one row per period and business line; null revenues are skipped, 0 is kept.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--period` | 'annual' \| 'quarter' | 否 | `annual` | annual (default) or quarter. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'period_ending' \| 'revenue' \| 'fiscal_year' | 否 | `period_ending` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | Reporting period end. |
| `fiscal_period` | str | fiscal_period |
| `fiscal_year` | int | fiscal_year |
| `filing_date` | date | filing_date |
| `business_line` | str | Business line / product segment. |
| `revenue` | int \| float | Revenue attributed to the business line. |
| `symbol` | str | symbol |

### `equity.fundamental.transcript`

电话会议纪要（ConvexValue/FMP earning-call-transcript；缺年/季时取目录最新匹配）

- earning-call-transcript. With year and quarter both given the transcript is read directly; otherwise the earning-call-transcript-dates directory is read once and the latest entry along the given dimension is used. An empty directory or no match is an empty success; a fully specified period is never replaced.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--year` | int | 否 | — | Fiscal year; with quarter given, the transcript is read directly. |
| `--quarter` | 1 \| 2 \| 3 \| 4 | 否 | — | Fiscal quarter 1-4. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `year` | int | year |
| `quarter` | str | Fiscal period as filed (Q1..Q4). |
| `date` | date | Call date. |
| `content` | str | Transcript text as published. |

### `equity.insider-trading`

内部人交易（ConvexValue/FMP）：按 symbol / reporting_cik / reporting_name 查询，或统计

- symbol and/or reporting_cik: insider-trading/search paged from page 0 (request size 100) to the empty page; after (inclusive; transaction day, filing day as the fallback) and transaction_type are applied locally on every page before counting. url -> filing_url, companyCik -> company_cik.
- reporting_name (mutually exclusive with reporting_cik): the reporting-name directory is read once (the endpoint ignores page), exact matches come first, at most 10 distinct CIKs are queried through search and the rest are reported as a coverage gap; symbol narrows the trades.
- No selector: insider-trading/latest (forced paging, default 200, cap 1000). statistics=True requires symbol, refuses the trade filters, and sorts by year then quarter. An explicit page is allowed only for a single-stream route (symbol or reporting_cik alone).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Ticker; narrows the trades of a name/CIK lookup, or selects search alone. |
| `--reporting-name` | str | 否 | — | Insider name (exact match first). Mutually exclusive with reporting_cik. |
| `--reporting-cik` | str | 否 | — | Reporting CIK (leading zeros kept). Mutually exclusive with reporting_name. |
| `--transaction-type` | str | 否 | — | FMP transaction code filter, e.g. P-Purchase, S-Sale, G-Gift (applied locally on the trades). |
| `--after` | date | 否 | — | Only trades on or after this date (inclusive; transaction day, filing day as the fallback). |
| `--statistics` | bool | 否 | false | Summary statistics per year/quarter; requires symbol and refuses the trade filters. |
| `--page` | int | 否 | — | Raw upstream page (single-stream routes only); mutually exclusive with offset > 0. |
| `--limit` | int | 否 | — | Max records after sorting. None (default) reads everything for a single-entity search; the cross-market latest feed and statistics force paging (default 200, cap 1000). |
| `--offset` | int | 否 | `0` | Rows to skip in the merged, sorted result. |
| `--sort-by` | 'filing_date' \| 'transaction_date' \| 'symbol' | 否 | `filing_date` | Sort field (local). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction (local). |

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
| `securities_owned` | int \| float | securities_owned |
| `securities_transacted` | int \| float | securities_transacted |
| `transaction_price` | float | The price of the transaction. |
| `filing_url` | str | Link to the filing. |
| `form_type` | str | form_type |
| `year` | int | Calendar year (statistics rows). |
| `quarter` | int | Calendar quarter (statistics rows). |
| `acquired_transactions` | int | acquired_transactions |
| `disposed_transactions` | int | disposed_transactions |
| `transactions_ratio` | float | Acquired/disposed ratio (statistics rows). |
| `total_acquired` | int \| float | total_acquired |
| `total_disposed` | int \| float | total_disposed |
| `average_acquired` | float | average_acquired |
| `average_disposed` | float | average_disposed |
| `total_purchases` | int | total_purchases |
| `total_sales` | int | total_sales |

### `equity.lookup`

标识查询（ConvexValue/FMP search-cik / cusip / isin / exchange-variants，四选一）

- exactly one of cik / cusip / isin / symbol selects search-cik / search-cusip / search-isin / search-exchange-variants. Output: the security code, standard name and whichever identifiers the endpoint provides; CIK/CUSIP/ISIN keep their leading zeros.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--cik` | str | 否 | — | CIK (leading zeros kept). |
| `--cusip` | str | 否 | — | CUSIP. |
| `--isin` | str | 否 | — | ISIN. |
| `--symbol` | str | 否 | — | Security code (exchange variants: every listing of the company). |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Security code on its exchange. |
| `name` | str | name |
| `cik` | str | CIK with leading zeros. |
| `cusip` | str | cusip |
| `isin` | str | isin |
| `stock_exchange` | str | Exchange short name (e.g. NASDAQ). |
| `exchange_full_name` | str | exchange_full_name |
| `currency` | str | currency |
| `market_cap` | int \| float | market_cap |
| `price` | float | price |
| `beta` | float | beta |
| `exchange_variants` | str | Other listings of the same company (exchange-variants). |

### `equity.market-cap`

市值（ConvexValue/FMP）：历史 / 单股快照 / 显式多股快照

- symbol without dates: market-capitalization (latest snapshot). symbol with dates: historical-market-capitalization in <=1825-day segments (a lone end_date looks back 1825 days, a lone start_date reads to today, de-duplicated by date). symbols=[...]: market-capitalization-batch (explicit multi-symbol snapshot; history is single-symbol only).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Single ticker (history or snapshot). |
| `--symbols` | list[str] | 否 | — | Explicit multi-symbol snapshot (market-capitalization-batch). |
| `--start-date` | date | 否 | — | History only: first date (inclusive). |
| `--end-date` | date | 否 | — | History only: last date (inclusive). |
| `--historical` | bool | 否 | false | Read the history (historical-market-capitalization) for a single symbol; with no dates the 1825 days ending today. False (default) reads the latest snapshot. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'date' \| 'symbol' | 否 | `date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `date` | date | date |
| `symbol` | str | symbol |
| `market_cap` | int \| float | market_cap |

### `equity.ownership.filings`

13F-HR 申报列表（ConvexValue/FMP latest / dates，机构可无股票代码）

- Default: institutional-ownership/latest (13F-HR filings, forced paging; symbol or cik optional; institutions without a ticker are listed). dates=True requires cik and reads institutional-ownership/dates, optionally filtered by year and/or quarter (newest first).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Institution ticker. Optional: the latest feed lists institutions without one. |
| `--cik` | str | 否 | — | Institution CIK; with dates=True reads that CIK's filing-date directory. |
| `--dates` | bool | 否 | false | True: the filing-date directory (needs cik); False: the latest 13F-HR filings feed. |
| `--year` | int | 否 | — | Filing period year (directory only; pick the latest match along the given dimension). |
| `--quarter` | int | 否 | — | Filing period quarter (directory only). |
| `--limit` | int | 否 | `200` | Max records; default 200, cap 1000. |
| `--offset` | int | 否 | `0` | Rows to skip. Latest feed (server-paginated): 0..1000. Directory (dates=True): any non-negative offset — the directory is a snapshot sliced locally. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `filing_date` | date | The date of the filing (null on a directory entry). |
| `report_type` | str | Type of filing. |
| `report_url` | str | URL to the actual report (null on a directory entry). |
| `period_ending` | date | The 13F period the filing reports on (the record's ``date``). |
| `accepted_date` | datetime | Filing acceptance stamp (offset-free read as UTC). |
| `cik` | str | Institution CIK. |
| `symbol` | str | Institution ticker; null when the institution has none. |
| `name` | str | Institution name. |
| `filing_url` | str | Filing index page (``link``). |
| `year` | int | Filing period year (dates=True directory entries; null on the latest feed). |
| `quarter` | int | Filing period quarter (dates=True directory entries; null on the latest feed). |

### `equity.ownership.form-13f`

13F-HR 持仓明细（ConvexValue/FMP extract，按机构 CIK 与期次分页）

- institutional-ownership/extract by institution CIK and period. Any period dimension missing (none, year alone, or quarter alone) resolves against institutional-ownership/dates first and takes the latest match along the given dimension — never a calendar guess. Paged (upstream 30 rows/page) and sliced with offset/limit. Rows follow the standard 13F holding record (Form13FHRData: issuer name/CUSIP, security class, shares, value, option type, put/call) with the filing's identifiers (institution CIK/name, period end, acceptance stamp) as extensions.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--cik` | str | 是 | — | Institution CIK (leading zeros kept). |
| `--year` | int | 否 | — | Calendar year of the 13F period. Alone: the latest quarter of that year in the institution's dates directory. Both omitted: the latest period in that directory. |
| `--quarter` | int | 否 | — | Calendar quarter 1-4. Alone: the latest year with that quarter. |
| `--limit` | int | 否 | `200` | Max records after paging; default 200, cap 1000. |
| `--offset` | int | 否 | `0` | Rows to skip. |
| `--sort-by` | 'symbol' \| 'value' \| 'shares' | 否 | `symbol` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `period_ending` | date | End of the reporting period. |
| `issuer` | str | Name of the issuer (``nameOfIssuer``). |
| `cusip` | str | cusip |
| `asset_class` | str | Title of the asset class (``titleOfClass``). |
| `security_type` | 'SH' \| 'PRN' | ``sharesType``: SH shares / PRN principal. |
| `option_type` | 'call' \| 'put' | ``putCallShare``: call / put / '' for shares. |
| `investment_discretion` | str | investment_discretion |
| `voting_authority_sole` | int | voting_authority_sole |
| `voting_authority_shared` | int | voting_authority_shared |
| `voting_authority_none` | int | voting_authority_none |
| `principal_amount` | int \| float | ``shares``: shares or principal amount (by security_type). |
| `value` | int \| float | Fair market value in USD. |
| `symbol` | str | symbol |
| `title_of_class` | str | ``titleOfClass``. |
| `filing_date` | date | filing_date |
| `accepted_date` | datetime | accepted_date |
| `filing_url` | str | Filing index page (``link``). |
| `document_url` | str | Main document (``finalLink``). |
| `institution_cik` | str | institution_cik |
| `institution_name` | str | institution_name |

### `equity.ownership.holders`

机构持有人分析（ConvexValue/FMP extract-analytics/holder，分页）

- institutional-ownership/extract-analytics/holder, paged (request size 100), sorted and sliced at [offset, offset+limit) (default 200, cap 1000). Percent fields are normalized fractions; a real 0 is kept.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--year` | int | 否 | — | Calendar year of the 13F period. Give quarter too; both omitted = the latest ended UTC quarter. A lone year or quarter is a parameter error (the upstream rejects a half-specified period). |
| `--quarter` | int | 否 | — | Calendar quarter 1-4. Give year too. |
| `--limit` | int | 否 | `200` | Max records after paging; default 200, cap 1000. |
| `--offset` | int | 否 | `0` | Rows to skip. |
| `--sort-by` | 'filing_date' \| 'symbol' \| 'shares_number' \| 'market_value' | 否 | `filing_date` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `investor_name` | str | Investing entity (the holder). |
| `cik` | str | cik |
| `date` | date | End of the 13F reporting period (standard model key). |
| `filing_date` | date | filing_date |
| `symbol` | str | symbol |
| `period_ending` | date | End of the 13F reporting period. |
| `security_name` | str | security_name |
| `holder_name` | str | Holder name when the upstream prints one. |
| `security_type` | str | security_type |
| `security_cusip` | str | security_cusip |
| `shares_type` | str | shares_type |
| `put_call_share` | str | put_call_share |
| `investment_discretion` | str | investment_discretion |
| `sic_industry` | str | sic_industry |
| `weight` | float | Weight in the holder's portfolio (normalized fraction). |
| `weight_previous` | float | weight_previous |
| `weight_change` | float | weight_change |
| `weight_change_percent` | float | weight_change_percent |
| `market_value` | int \| float | market_value |
| `market_value_previous` | int \| float | market_value_previous |
| `market_value_change` | int \| float | market_value_change |
| `market_value_change_percent` | float | market_value_change_percent |
| `shares_number` | int \| float | shares_number |
| `shares_previous` | int \| float | shares_previous |
| `shares_change` | int \| float | shares_change |
| `shares_change_percent` | float | shares_change_percent |
| `quarter_end_price` | float | quarter_end_price |
| `avg_price_paid` | float | avg_price_paid |
| `is_new` | bool | is_new |
| `is_sold_out` | bool | is_sold_out |
| `ownership` | float | Ownership stake (normalized fraction); 0 is kept. |
| `ownership_previous` | float | ownership_previous |
| `ownership_change` | float | ownership_change |
| `ownership_change_percent` | float | ownership_change_percent |
| `holding_period` | int | holding_period |
| `first_added` | date | first_added |
| `performance` | float | performance |
| `performance_percent` | float | performance_percent |
| `performance_previous` | float | performance_previous |
| `performance_change` | float | performance_change |
| `is_counted_for_performance` | bool | is_counted_for_performance |

### `equity.ownership.institutional`

机构持仓汇总（ConvexValue/FMP symbol-positions-summary）

- institutional-ownership/symbol-positions-summary. year/quarter select the 13F period; both omitted = the most recent ended UTC quarter, only one given is a parameter error (the endpoint answers 502 for a half-specified period). ownership_percent* are normalized fractions.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--year` | int | 否 | — | Calendar year of the 13F period. Give quarter too; both omitted = the latest ended UTC quarter. A lone year or quarter is a parameter error (the upstream rejects a half-specified period). |
| `--quarter` | int | 否 | — | Calendar quarter 1-4. Give year too. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `cik` | str | cik |
| `date` | date | End of the 13F reporting period (standard model key). |
| `period_ending` | date | End of the 13F reporting period. |
| `investors_holding` | int | investors_holding |
| `last_investors_holding` | int | last_investors_holding |
| `investors_holding_change` | int | investors_holding_change |
| `number_of_13f_shares` | int \| float | number_of_13f_shares |
| `last_number_of_13f_shares` | int \| float | last_number_of_13f_shares |
| `number_of_13f_shares_change` | int \| float | number_of_13f_shares_change |
| `total_invested` | int \| float | total_invested |
| `last_total_invested` | int \| float | last_total_invested |
| `total_invested_change` | int \| float | total_invested_change |
| `ownership_percent` | float | Institutional ownership as a normalized fraction. |
| `last_ownership_percent` | float | last_ownership_percent |
| `ownership_percent_change` | float | ownership_percent_change |
| `new_positions` | int | new_positions |
| `last_new_positions` | int | last_new_positions |
| `new_positions_change` | int | new_positions_change |
| `increased_positions` | int | increased_positions |
| `last_increased_positions` | int | last_increased_positions |
| `increased_positions_change` | int | increased_positions_change |
| `closed_positions` | int | closed_positions |
| `last_closed_positions` | int | last_closed_positions |
| `closed_positions_change` | int | closed_positions_change |
| `reduced_positions` | int | reduced_positions |
| `last_reduced_positions` | int | last_reduced_positions |
| `reduced_positions_change` | int | reduced_positions_change |
| `total_calls` | int | total_calls |
| `last_total_calls` | int | last_total_calls |
| `total_calls_change` | int | total_calls_change |
| `total_puts` | int | total_puts |
| `last_total_puts` | int | last_total_puts |
| `total_puts_change` | int | total_puts_change |
| `put_call_ratio` | float | put_call_ratio |
| `last_put_call_ratio` | float | last_put_call_ratio |
| `put_call_ratio_change` | float | put_call_ratio_change |
| `ownership_points_change` | float | Absolute change in ownership over the period in percentage points (upstream ``changeInOwnership``; distinct from ``ownership_percent_change``, the relative change). |

### `equity.peers`

同行公司（ConvexValue/FMP stock-peers），按市值降序

- stock-peers, sorted by market cap descending; limit truncates locally.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Ticker. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `name` | str | name |
| `price` | float | price |
| `market_cap` | int \| float | market_cap |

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

### `equity.profile`

公司资料（ConvexValue/FMP profile / profile-cik / sec-profile）

- exactly one of symbol (profile) or cik (profile-cik); view=sec reads sec-profile instead (registrantName -> legal_name, isActive -> entity_status, fiftyTwoWeekRange/price range -> year_low/year_high), keeping the registry identifiers and filing links.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Ticker. Mutually exclusive with cik. |
| `--cik` | str | 否 | — | CIK (leading zeros kept). Mutually exclusive with symbol. |
| `--view` | 'fmp' \| 'sec' | 否 | `fmp` | fmp (profile / profile-cik) or sec (sec-profile, SEC registry data). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `name` | str | name |
| `cik` | str | cik |
| `cusip` | str | cusip |
| `isin` | str | isin |
| `lei` | str | Legal Entity Identifier assigned to the company. |
| `legal_name` | str | Official legal name of the company. |
| `stock_exchange` | str | stock_exchange |
| `sic` | str | sic |
| `short_description` | str | Short description of the company. |
| `long_description` | str | Long description of the company. |
| `ceo` | str | Chief Executive Officer of the company. |
| `company_url` | str | URL of the company's website. |
| `business_address` | str | Address of the company's headquarters. |
| `mailing_address` | str | Mailing address of the company. |
| `business_phone_no` | str | Phone number of the company's headquarters. |
| `hq_address1` | str | Address of the company's headquarters. |
| `hq_address2` | str | Address of the company's headquarters. |
| `hq_address_city` | str | City of the company's headquarters. |
| `hq_address_postal_code` | str | Zip code of the company's headquarters. |
| `hq_state` | str | State of the company's headquarters. |
| `hq_country` | str | Country of the company's headquarters. |
| `inc_state` | str | State in which the company is incorporated. |
| `inc_country` | str | Country in which the company is incorporated. |
| `employees` | int | Number of employees working for the company. |
| `entity_legal_form` | str | Legal form of the company. |
| `entity_status` | str | SEC ``isActive`` trading status, as text. |
| `latest_filing_date` | date | Date of the company's latest filing. |
| `irs_number` | str | IRS number assigned to the company. |
| `sector` | str | sector |
| `industry_category` | str | Category of industry in which the company operates. |
| `industry_group` | str | Group of industry in which the company operates. |
| `template` | str | Template used to standardize the company's financial statements. |
| `standardized_active` | bool | Whether the company is active or not. |
| `first_fundamental_date` | date | Date of the company's first fundamental. |
| `last_fundamental_date` | date | Date of the company's last fundamental. |
| `first_stock_price_date` | date | Date of the company's first stock price. |
| `last_stock_price_date` | date | Date of the company's last stock price. |
| `exchange_full_name` | str | exchange_full_name |
| `currency` | str | currency |
| `market_cap` | int \| float | market_cap |
| `last_price` | float | last_price |
| `year_high` | float | 52-week high (FMP ``range``). |
| `year_low` | float | 52-week low (FMP ``range``). |
| `volume_avg` | int \| float | volume_avg |
| `annualized_dividend_amount` | float | annualized_dividend_amount |
| `beta` | float | beta |
| `is_etf` | bool | is_etf |
| `is_actively_trading` | bool | is_actively_trading |
| `is_adr` | bool | is_adr |
| `is_fund` | bool | is_fund |
| `image` | str | image |
| `industry` | str | industry |
| `view` | str | fmp or sec (the source view of this record). |
| `fiscal_year_end` | str | fiscal_year_end |
| `sic_description` | str | sic_description |
| `filing_url` | str | Latest filing URL (SEC view). |
| `state_of_incorporation` | str | state_of_incorporation |
| `former_names` | list[dict] | Former registrant names (SEC view). |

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

股票搜索（多源回退路由，ConvexValue 末位回退；mode=directory 读取 CV 股票目录）

- mode=search (default): schwab -> tdx -> tickflow -> eastmoney -> akshare -> ConvexValue (search-symbol with is_symbol, else search-name; one page, capped at 500 rows upstream; a blank keyword skips CV without a request). The first source with results wins and keeps its relevance order; limit/offset slice that order. When ConvexValue wins, a full page (upstream cap 500) answers with total=null and has_more only meaning more rows are readable from that snapshot.
- mode=directory: the ConvexValue stock-list snapshot (96k rows live) fetched once, filtered locally on the keyword (is_symbol: symbol prefix/exact; else substring on symbol or name; empty keyword = the whole directory), sorted by symbol then name and paged with offset/limit (limit=None = to the end; _meta.page carries the exact total).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 否 | `` | Search query. |
| `--is-symbol` | bool | 否 | false | Whether to search by ticker symbol. |
| `--mode` | 'search' \| 'directory' | 否 | `search` | search (default: routed sources with ConvexValue as the last fallback, relevance order) or directory (the whole ConvexValue stock-list snapshot filtered locally, sorted by symbol then name). |
| `--limit` | int | 否 | — | Max records. directory: after the symbol/name sort (None = to the end); search: applied to the winning source's relevance order. |
| `--offset` | int | 否 | `0` | Rows to skip (directory: after sorting; search: within the source's order). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | Name of the company. |
| `source` | str | Selected data source. |

### `equity.share-statistics`

流通股统计（ConvexValue/FMP shares-float / shares-float-all 全市场分页）

- symbol: shares-float (one row). Without symbol: the whole-market shares-float-all snapshot (1000 rows/page, read to the empty page, sorted by symbol) paged locally with offset/limit (default 200, cap 1000; the server-paginated feed's offset bound is 0..1000). free_float is the percentage as published (e.g. 99.88).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Ticker (shares-float). Omit for the whole market (shares-float-all). |
| `--limit` | int | 否 | `200` | Whole-market snapshot: max records after sorting (default 200, cap 1000). |
| `--offset` | int | 否 | `0` | Whole-market snapshot: rows to skip after sorting, 0..1000 (the server-paginated shares-float-all feed is read in 1000-row pages; the same bound applies to the offset). |
| `--sort-by` | 'symbol' \| 'free_float' \| 'float_shares' \| 'outstanding_shares' | 否 | `symbol` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `date` | date \| datetime | date |
| `free_float` | float | Free float percentage as published (e.g. 99.88). |
| `float_shares` | int \| float | float_shares |
| `outstanding_shares` | int \| float | outstanding_shares |
| `url` | str | Source document URL. |

### `etf.countries`

ETF 国家权重（ConvexValue/FMP etf/country-weightings，百分数转小数）

- etf/country-weightings: the queried ETF is attached to every row and '99.5%' becomes 0.995.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | ETF ticker. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'weight' \| 'country' | 否 | `weight` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | The queried ETF. |
| `country` | str | Country of the exposure. |
| `weight` | float | Weight as a normalized fraction (99.5% -> 0.995). |

### `etf.equity-exposure`

ETF 反向敞口（ConvexValue/FMP etf/asset-exposure：输入股票，输出持有它的 ETF）

- etf/asset-exposure: input a stock, output the ETFs that hold it (the reverse of etf.holdings); weight is a normalized fraction and 0 is kept.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Underlying equity ticker. Returns the ETFs that hold it. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
| `--sort-by` | 'weight' \| 'market_value' \| 'etf_symbol' | 否 | `weight` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `equity_symbol` | str | The requested equity. |
| `etf_symbol` | str | ETF holding the equity. |
| `weight` | float | Weight of the equity in the ETF (normalized fraction; 0 is kept). |
| `market_value` | int \| float | market_value |
| `shares` | int \| float | shares |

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
| `volume` | int | The trading volume. |

### `etf.holdings`

ETF 持仓明细（ConvexValue/FMP）；limit 本地截断，sort_by 先全量排序

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Symbol to get data for. |
| `--limit` | int | 否 | — | Max holdings to return after sorting. None returns the full list. The limit is never sent upstream (the server ignores it). |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |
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

### `etf.info`

ETF 资料（ConvexValue/FMP etf/info）

- etf/info: issuer, AUM, NAV, expense ratio (percent points as published), holdings count.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | ETF ticker. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Accepted as 0 (no skip) for this single-entity list; the command does not page by offset. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | symbol |
| `name` | str | name |
| `issuer` | str | issuer |
| `domicile` | str | domicile |
| `website` | str | website |
| `description` | str | description |
| `inception_date` | date | inception_date |
| `cusip` | str | cusip |
| `isin` | str | isin |
| `asset_class` | str | asset_class |
| `currency` | str | currency |
| `holdings_count` | int | holdings_count |
| `aum` | float | Assets under management. |
| `expense_ratio` | float | Expense ratio as published (percent points). |
| `nav` | float | Net asset value. |
| `volume_avg` | int \| float | volume_avg |
| `updated` | datetime | updated |

### `etf.nport-disclosure`

基金 N-PORT 持仓（ConvexValue/FMP funds/disclosure；缺年/季时取目录最新匹配）

- funds/disclosure. With year and quarter both given the holdings are read directly; otherwise the funds/disclosure-dates directory is read once and the latest match along the given dimension (year) is used. symbol accepts a fund ticker or a numeric CIK. The fund, period and holding identifiers (cusip/isin/lei) are kept; weight is the normalized pctVal.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 是 | — | Fund ticker or numeric CIK. |
| `--year` | int | 否 | — | Reporting year; with quarter given, read directly. Default: latest in the directory. |
| `--quarter` | int | 否 | — | Reporting quarter 1-4. |
| `--limit` | int | 否 | `200` | Max records after sorting (default 200, cap 1000). |
| `--offset` | int | 否 | `0` | Rows to skip after sorting (any non-negative offset). |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | The holding's ticker as filed (the fund's CIK is kept in ``fund_cik``). |
| `name` | str | name |
| `title` | str | title |
| `cusip` | str | cusip |
| `lei` | str | lei |
| `isin` | str | isin |
| `other_id` | str | other_id |
| `is_restricted` | str | is_restricted |
| `fair_value_level` | int | fair_value_level |
| `is_cash_collateral` | str | is_cash_collateral |
| `is_non_cash_collateral` | str | is_non_cash_collateral |
| `is_loan_by_fund` | str | is_loan_by_fund |
| `loan_value` | float | loan_value |
| `issuer_conditional` | str | issuer_conditional |
| `asset_conditional` | str | asset_conditional |
| `payoff_profile` | str | payoff_profile |
| `asset_category` | str | asset_category |
| `issuer_category` | str | issuer_category |
| `country` | str | country |
| `balance` | int \| float | balance |
| `units` | int \| float \| str | units |
| `currency` | str | currency |
| `value` | int \| float | value |
| `weight` | float | Weight in the fund (normalized fraction). |
| `as_of` | date | Report period end (``date``). |
| `fund_cik` | str | The fund's CIK. |
| `accepted_date` | datetime | Filing acceptance stamp (offset-free read as UTC). |

### `etf.search`

ETF 搜索（单源：eastmoney；mode=directory 读取 CV ETF 目录）

- mode=search (default): Eastmoney only, relevance order, limit/offset slice it. mode=directory: the ConvexValue etf-list snapshot (17k rows live) fetched once, filtered on symbol/name, sorted by symbol then name and paged with offset/limit.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--query` | str | 否 | `` | Search query. |
| `--mode` | 'search' \| 'directory' | 否 | `search` | search (default: Eastmoney) or directory (the whole ConvexValue etf-list snapshot filtered locally, sorted by symbol then name). |
| `--limit` | int | 否 | — | Max records. directory: after the symbol/name sort (None = to the end); search: applied to the source's order. |
| `--offset` | int | 否 | `0` | Rows to skip (directory: after sorting; search: within the source's order). |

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

国会交易披露（ConvexValue/FMP）：参议院 / 众议院 / 两院合并

- chamber=senate (default) / house / all. With symbol: each chamber's *-trades endpoint (request size 100). Without symbol: each chamber's *-latest feed (fixed 250 rows/page; the *-trades endpoints answer 502 without a symbol). Each chamber is paged on its own, rows carry chamber, the merged list is sorted and limit/offset is applied once.
- chamber=all with a symbol: global continuation — without page, limit 1..1000 and offset 0..1000 slice the complete merged order (_meta.page); limit=None keeps the per-symbol default list within the request budget (offset must be 0). A single chamber with a symbol keeps limit=None = read everything. Without symbol the feed is forced-paged (default 200, cap 1000).
- An explicit page is the raw upstream page read from every selected chamber; _meta records upstream_page, chamber_page_size and omitted_on_page (valid rows the global limit dropped after the merge sort). Only sort_by=disclosure_date desc stops early. date is the transaction day; disclosure_date, link and capital_gains_over_200_usd are kept.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Symbol to get data for. |
| `--chamber` | 'senate' \| 'house' \| 'all' | 否 | `senate` | senate (default), house, or all (both merged). |
| `--page` | int | 否 | — | Raw upstream page number, read from each selected chamber; mutually exclusive with offset > 0. |
| `--limit` | int | 否 | — | Max records after the merge sort. None (default): a per-symbol single-chamber list reads everything; chamber=all without a symbol and the cross-market feeds force paging (default 200, cap 1000). |
| `--offset` | int | 否 | `0` | Rows to skip in the merged, sorted result. |
| `--sort-by` | 'transaction_date' \| 'disclosure_date' \| 'symbol' | 否 | `transaction_date` | Sort field (local, applied to the merged list). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `desc` | Sort direction (local). |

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
| `chamber` | str | senate or house (the stream the row came from). |

### `index.available`

可用指数列表（tickflow 宇宙 → CV index-list 回退，静态目录按 symbol 合并兜底）

- tickflow universe first, then the ConvexValue index-list (429 rows live) as the fallback; the static catalogue is merged by symbol in both cases.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--limit` | int | 否 | — | Max records after sorting (None = the whole catalogue). |
| `--offset` | int | 否 | `0` | Rows to skip after sorting. |
| `--sort-by` | 'symbol' \| 'name' | 否 | `symbol` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Symbol representing the entity requested in the data. |
| `name` | str | name |
| `exchange` | str | Stock exchange where the index is listed. |
| `currency` | str | Currency the index is traded in. |
| `source` | str | Selected data source. |

### `index.constituents`

指数成分（ConvexValue/FMP sp500 / nasdaq / dowjones；historical=True 取历史增删）

- symbol=sp500 (default) / nasdaq / dowjones -> <index>-constituent; historical=True -> historical-<index>-constituent, keeping added/removed symbols, the event date and the reason (a pure removal still has a symbol). The snapshot is sorted locally and paged with offset/limit (_meta.page carries the exact total).

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | 'sp500' \| 'nasdaq' \| 'dowjones' | 否 | `sp500` | Index: sp500 (default), nasdaq or dowjones. |
| `--historical` | bool | 否 | false | True: historical additions/removals with dates and reasons. |
| `--limit` | int | 否 | — | Max records to return. None sends no limit upstream and does not truncate locally. |
| `--offset` | int | 否 | `0` | Rows to skip in the sorted snapshot. |
| `--sort-by` | 'symbol' \| 'name' \| 'date_added' \| 'date' | 否 | `symbol` | Field to sort by locally (applied before limit). |
| `--sort-dir` | 'asc' \| 'desc' | 否 | `asc` | Sort direction for sort_by (applied locally, before limit). None values always sort last. |

返回字段：

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `symbol` | str | Constituent symbol (the added ticker for an event). |
| `name` | str | Company name (the added security for an event). |
| `sector` | str | sector |
| `industry` | str | industry |
| `headquarter` | str | headquarter |
| `date_added` | date | Date first added to the index. |
| `cik` | str | cik |
| `founded` | date \| str | founded |
| `index` | str | The index this row belongs to. |
| `date_added_text` | str | Historical: the textual 'date added' as published. |
| `removed_symbol` | str | Symbol removed (historical events). |
| `removed_name` | str | Name removed (historical events). |
| `reason` | str | Reason for the change (historical events). |
| `date` | date | Event date (historical). |
| `change_type` | str | Event type as published (e.g. replacement, addition, removal). |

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

公司新闻（美股 Finnhub + FMP 并集，中港富途关键词搜索，省略 symbol 取全市场；kind=press-releases 公告）

- US tickers query Finnhub (FINNHUB_API_KEY) and FMP through ConvexValue (CV_API_KEY); both tag articles with the security (match=symbol). HK/CN codes are searched on Futu by their plain digits (00700.HK -> 00700, 000001.XSHE -> 000001) and flagged match=keyword: the echoed query code is dropped from `symbols`. Without `symbol` the whole-market FMP stock news feed is returned (match=market_feed).
- Whole-row union: the same UTC publication day + the same full title is one article (URLs are no identity here: one link can carry different articles) and the row of the first source (finnhub, convexvalue, futunn) survives with every field; `_meta.duplicates` lists the sources it absorbed. A shared title prefix alone is not a duplicate. `publisher` is the outlet, `source` the data vendor.
- Dates are UTC publication days, closed on both ends. With a symbol: a missing start_date means the week ending on end_date (or UTC today). Without a symbol (market feed): no date at all returns the provider's latest page whole; a lone end_date D asks for D's whole UTC day. Forced paging: `limit` defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through the merged union; _meta.page carries offset/limit/returned/total/has_more. Finnhub/Futu serve a current snapshot filtered on the window; FMP pages newest-first from page=0 and narrows the window when the page cap or a cursor stall leaves dates uncovered (a request failure is a gap, never narrowed); uncovered dates are reported in metadata.coverage and source_errors.
- kind=press-releases reads FMP news/press-releases (symbols) or news/press-releases-latest (no symbol) through ConvexValue only, with the same UTC window, de-duplication and forced paging as the default route.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--symbol` | str | 否 | — | Symbol to read news for. US tickers query Finnhub and FMP; HK/CN codes (00700.HK, 000001.XSHE) are searched by their plain digits on Futu. Omit for the whole-market stock news feed. |
| `--start-date` | date | 否 | — | Start date (inclusive, UTC publication day). With a symbol: defaults to the 7-day window ending on end_date (D-6..D, or the last 7 UTC days). Without a symbol (market feed): no date at all returns the provider's latest page; a lone end_date D asks for D only. |
| `--end-date` | date | 否 | — | End date (inclusive, UTC publication day). Default: UTC today. |
| `--limit` | int | 否 | `100` | Max records returned (after merging and de-duplicating every source); default 100, at most 500. Page through with offset. |
| `--kind` | 'news' \| 'press-releases' | 否 | `news` | news (default: the Finnhub + FMP union / Futu keyword search) or press-releases (FMP news/press-releases[-latest] through ConvexValue only). |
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

全球新闻（Finnhub + FMP + 富途快讯按有效 URL 并集；category=forex/crypto/articles 单走 FMP）

- Finnhub general headlines + FMP general news (ConvexValue) + Futu Chinese flash news. The same effective http(s) article URL is one article: finnhub wins, then convexvalue, then futunn; rows without a valid URL are all kept (a shared title alone is no identity: titles are translated).
- Dates are UTC publication days, closed on both ends; a lone end_date D asks for D's whole UTC day (every source here is a current snapshot), and no date at all returns the providers' latest pages whole (the live first pages hold mostly the previous UTC day). Forced paging: `limit` defaults to 100 (cap 500) and cannot be lifted, `offset` (at most 500) pages through; _meta.page carries offset/limit/returned/total/has_more. `limit` applies after the merge; snapshot sources are taken whole and paged after it; one invocation issues at most 400 upstream page requests.
- category=forex / crypto read FMP news/<category> (dated, symbols = the pair, e.g. EURUSD / BTCUSD) through ConvexValue only; without a symbol they read news/<category>-latest. category=articles reads FMP's editorial fmp-articles (ConvexValue only): date/link/content/author/image/site map to the publication time, URL, body, author, image and publisher, source=convexvalue. The article feed ignores upstream dates: pages are read into history and filtered locally on the UTC day; an offset-free stamp is America/New_York for this stream; the feed is not window-narrowed.

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--category` | 'general' \| 'forex' \| 'crypto' \| 'articles' | 否 | `general` | general (default: the Finnhub + FMP + Futu union); forex / crypto (FMP news/<category> with symbol = the pair such as EURUSD / BTCUSD over the date window, or news/<category>-latest without symbol / dates; ConvexValue only); articles (FMP's own editorial articles, fmp-articles, ConvexValue only). |
| `--symbol` | str | 否 | — | Currency pair or crypto pair for category=forex / crypto (e.g. EURUSD, BTCUSD). |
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
| `body` | str | Article body (category=articles only; HTML as published). |
| `images` | Any | Images associated with the article. |
| `url` | str | Article URL (empty when the source gives none). |
| `source` | str | Data source of this whole row: finnhub / convexvalue / futunn. |
| `publisher` | str | Publishing outlet as the source reports it (distinct from `source`, the data vendor). |
| `symbols` | str | Security / pair tags the provider attached (forex/crypto pair, article tickers); null otherwise. |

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

# 自定义查询数组（params 与单条命令参数一致；旧 stocks.* 命令名已迁移到 equity.*）
openbb-agent-cli batch --queries '[
  {"name":"quote","command":"equity.price.quote","params":{"symbol":"AAPL"}},
  {"name":"news","command":"news.company","params":{"symbol":"AAPL","limit":10}},
  {"name":"filings","command":"equity.filings","params":{"symbol":"AAPL","form_type":"10-K","to_date":"2021-01-15","limit":5}},
  {"name":"congress","command":"government.trades","params":{"chamber":"all","limit":10}},
  {"name":"insider","command":"equity.insider-trading","params":{"symbol":"AAPL","statistics":true}},
  {"name":"metrics","command":"equity.fundamental.metrics","params":{"symbol":"AAPL","period":"ttm"}},
  {"name":"curve","command":"economy.yield-curve","params":{}}
]'
```

## 命令更名迁移（本轮）

以下 8 个旧 `stocks.*` 名称已退出注册，改用新名（参数不变）：

| 旧名 | 新名 |
| :--- | :--- |
| `stocks.fundamental.income` / `balance` / `cash` / `ratios` | `equity.fundamental.income` / `balance` / `cash` / `ratios`（`ratios` 新增 `period=ttm`） |
| `stocks.estimates` | `equity.estimates` |
| `stocks.earnings-calendar` | `equity.earnings-calendar` |
| `stocks.filings` | `equity.filings`（增加 symbol/cik 全类型路由；跨市场列表默认页 200、上限 1000） |
| `stocks.insider-trading` | `equity.insider-trading`（增加 `reporting_name` / 统计分支） |

跨市场列表（`equity.filings` 不带标的、`government.trades`、`equity.insider-trading` 无选择器、`equity.ownership.holders` / `form-13f`）为强制分页（行为变化，调用方视角可见）：`limit` 默认 200（上限 1000），返回 `_meta.page`；显式 `page` 是原始上游页号，与 `offset>0` 互斥。带标的单实体列表保持 `limit=None` 读全量。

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
