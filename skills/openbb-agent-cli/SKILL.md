---
name: openbb-agent-cli
description: 使用 openbb-agent-cli 或 openbb_finance 库获取金融数据。支持股票历史价格、行情报价、搜索、筛选（3500+ 字段高级过滤和自定义返回字段）、指数、ETF、期货（主连/月份合约）、经济日历、宏观数据（中国 AKShare，国际 OECD/EconDB）、技术指标、新闻、期权链/筛选/历史K线/自由SQL、财报三表/财务比率/分析师预测/内部人交易/参议院交易/SEC文件、ETF持仓与行业权重、批量查询。当用户需要查询股票价格、筛选股票、获取市场数据、查看宏观数据、计算技术指标、查看期权数据、获取财报/分析师预测、一次聚合多个金融查询时使用此 skill。
---

# OpenBB Agent CLI / openbb_finance

`openbb_finance` 是金融数据命令库，`openbb-agent-cli` 是它的薄封装：两者共用同一套命令、参数、默认值和错误模型。CLI 的命令由库里带 `@command` 的 Fetcher 自动生成；写代码时直接用库，交互式查数时用 CLI。

## 安装与运行

```bash
mise run install                                  # 仓库根目录安装 workspace
mise run openbb-agent-cli -- <command> [options]  # 或直接 openbb-agent-cli <command> [options]
```

CLI 所有输出为 JSON；`stderr` 只有脱敏后的日志；`stdout` 每次调用只有一个 JSON 文档。

## 两种调用方式

### CLI

```bash
openbb-agent-cli equity.price.historical AAPL --limit 20
openbb-agent-cli equity.screener --market america --change-percent-min 5 --limit 50
openbb-agent-cli economy.indicators --symbol main --country US
```

### Python 库

```python
from openbb_finance import api, ParameterValidationError, QueryError

api.list_commands()                       # 全部命令
api.describe("equity.screener")           # 参数 schema + 返回字段 + 参考目录

result = api.fetch("equity.price.historical", symbol="AAPL", limit=20)
result.records        # list[Data]
result.to_dicts()     # list[dict]（JSON 可序列化）
result.to_df()        # pandas DataFrame
result.metadata       # returned / filtered / truncated / source_errors / window ...

result = await api.afetch("news.company", symbol="AAPL")   # 异步入口；同步 fetch 在后台事件循环执行，可在已运行的 loop 中调用

try:
    api.fetch("equity.screener", market="china")            # 没有真实过滤条件
except ParameterValidationError as exc:
    print(exc.detail.message)        # 在请求任何上游之前抛出
try:
    api.fetch("derivatives.options.chain", symbol="SPY")    # Schwab 未配置
except QueryError as exc:
    print(exc.detail.source, exc.detail.message)
```

## 错误模型

| 异常 / `code` | 何时 | CLI 退出码 |
| :--- | :--- | :--- |
| `ParameterValidationError` / `PARAMETER_ERROR` | 参数校验失败，在任何上游请求之前：缺必填、非法枚举、`equity.screener` 没有过滤条件、期权历史缺起止日期、期权单日行情三种日期都没传、EconDB `main` 搭配多国家、screener JSON 解析失败 | 2 |
| `QueryError` / `QUERY_ERROR` | 上游请求失败、provider 提取失败、返回记录校验失败 | 1 |
| `CLI_ERROR` | 命令行参数解析错误 | 2 |
| `INTERRUPTED` | 用户中断 | 130 |

- 空结果是成功：`results` 为空数组，退出码 0。
- 错误信息是脱敏摘要：URL 去掉 query string / userinfo，配置中的凭据替换为 `***`，不输出 traceback。库里原始异常在 `exc.__cause__`。
- 失败的请求源出现在 `_meta.source_errors`（`[{source, category, message}]`）。单源路由失败直接报错；多源回退路由任一源有数据就返回，全部失败返回空；有兜底数据的路由（`index.available`、期权链 CV 补字段、`economy.available_indicators`）返回兜底数据。请求前被跳过的源（未启用、无对应能力）不出现。

## 命令概览

完整参数与返回字段见 CLI README（由库生成），或 `openbb-agent-cli <command> --help`。

| 命令 | 说明 |
|------|------|
| `equity.price.historical` | 股票历史 K 线（多源回退；`limit` 取最新 N 根，不传不截断） |
| `equity.price.quote` | 股票行情报价（多源回退） |
| `equity.search` | 股票搜索 |
| `equity.screener` | 股票筛选（TradingView；必须提供真实过滤条件） |
| `equity.screener.fields` | 发现 StockField 字段名（`--search` / `--all`） |
| `index.available` / `index.search` / `index.price.historical` / `index.snapshots` | 指数 |
| `etf.historical` / `etf.search` / `etf.holdings` / `etf.sectors` | ETF |
| `futures.price.historical` / `futures.price.quote` / `futures.search` | 期货 |
| `economy.calendar` / `economy.indicators` / `economy.cpi` / `economy.gdp.nominal` / `economy.available_indicators` | 宏观 |
| `technical.indicators` | 技术指标 |
| `news.company` / `news.world` | 新闻（多源聚合） |
| `derivatives.options.chain` | 期权链（Schwab 唯一合约源 + CV 补空字段） |
| `derivatives.options.screener` / `.query` / `.historical` / `.daily` | 期权（ConvexValue） |
| `stocks.fundamental.income/balance/cash/ratios`、`stocks.estimates`、`stocks.insider_trading`、`stocks.filings`、`government.trades` | 基本面 / FMP |
| `batch` | 批量查询（仅 CLI） |

## 关键行为与默认值

- `index.snapshots` 默认 `region=us`；`economy.cpi` 默认 `united_states` / `yoy`；`economy.gdp.nominal` 默认 `china`；`economy.indicators` 的 `country` 默认 `None`。
- `equity.screener` 默认 `limit=150`，`derivatives.options.screener` 默认 `limit=50`（服务端）。
- 列表类命令（fundamental/estimates/insider/government/filings/news/holdings）默认 `limit=None`：不向上游传限额，本地也不截断。`etf.holdings` 从不向上游传 limit；只传 `limit` 按排序后取前 N，`sort_by=None` 时按上游原始顺序取前 N。
- 期权链默认 `atm=20`、`limit=50`、按 `open_interest` 降序；`limit=0` 返回全部过滤后合约。
- 历史行情盘中最后一根未收盘 bar 的标记在 `_meta.last_bar_partial`。
- `derivatives.options.query` 每个结果行一条动态列记录，计数在 `_meta`，空字符串原样保留；`derivatives.options.screener` 的 `row_count`/`truncated` 在 `_meta`。
- 国际宏观数据：中国走 AKShare（GDP/GDP_YOY/CPI/CPI_YOY/PPI/PMI），CPI、GDP 其他国家走 OECD，经济指标与指标目录走 EconDB。EconDB 用 `EmptyDataError` 表达的部分上游失败会表现为空结果。

## 输出格式

```json
{
  "results": [{"symbol": "AAPL", "last_price": 228.68}],
  "_schema": {"symbol": "Symbol representing the entity requested in the data.", "last_price": "Last traded price."},
  "_meta": {"returned": 1, "filtered": 1}
}
```

- `results`: 与 `api.fetch(...).to_dicts()` 逐条一致：`null` 原样输出，空字符串、`0`/`false`/空容器保留；SQL `NULL` 列不会被丢弃。
- `_schema`: 字段名到含义的短描述，来自库的 `describe()`；动态列命令（`equity.screener`、`derivatives.options.screener`、`derivatives.options.query`）省略。
- `_meta.returned` / `filtered` / `truncated`、`sort_by` / `sort_dir`、`row_count`、`window`、`atm`、`atm_reference_price`、`cv_enrichment`、`sources_used`、`source_errors`、`last_bar_partial` 按命令出现。

**batch** 输出 `{"results": {"<name>": {results, _schema?, _meta?}}, "errors": {"<name>": {"error", "code"}}}`；每个子查询走与单条命令完全相同的 `api.fetch`，不按命令注入默认 limit。

**失败**：`{"error": "脱敏后的错误信息", "code": "QUERY_ERROR | PARAMETER_ERROR | CLI_ERROR | INTERRUPTED"}`。

## Setup

- `CV_API_KEY`：ConvexValue（期权链补字段、期权筛选/SQL/历史/单日、FMP 基本面）。
- `SCHWAB_API_BASE_URL` / `SCHWAB_API_KEY`：schwab-api 服务，`derivatives.options.chain` 必需；美股行情/报价优先源。
- `TDX_API_BASE_URL` / `TDX_API_KEY`：tdx-api 服务，A 股/港股/期货主源。
- `TICKFLOW_API_KEY`、`FINNHUB_API_KEY`：可选。
- 数据源配置文件：`openbb_finance.toml`（示例 `openbb_finance/openbb_finance.toml.example`）。

## batch

```bash
openbb-agent-cli batch --template equity-overview --symbol AAPL --start-date 2026-04-01 --end-date 2026-04-30
openbb-agent-cli batch --template index-detail --symbol 000300.XSHG --region cn --interval 5m --limit 100
openbb-agent-cli batch --template market-overview --region cn --limit 20
openbb-agent-cli batch --template macro-overview --country china
openbb-agent-cli batch --queries '[{"name":"quote","command":"equity.price.quote","params":{"symbol":"AAPL"}}]'
```

| 模板 | 子查询 |
| :--- | :--- |
| `equity-overview` | `equity.price.quote`、`equity.price.historical`、`news.company`（需要 `--symbol`） |
| `market-overview` | `index.snapshots`、`equity.screener`（`volume_min=1`）、`news.world` |
| `macro-overview` | `economy.gdp.nominal`、`economy.cpi`、`economy.indicators`（PMI）、`economy.calendar` |
| `index-detail` | `index.snapshots`、`index.price.historical`（需要 `--symbol`） |

`--limit` / `--news-limit` / `--interval` 只有显式传入时才下传给子查询。

## SQL 聚合查询模板（`derivatives.options.query`）

`derivatives.options.query` 对 `options_snapshots` 表（DuckDB）执行只读 SELECT/WITH。后端强制 `only SELECT and WITH queries are allowed`（DDL/DML/DESCRIBE 被 400 拒）。下面是实测跑通的常用聚合模板（14-27ms 返回）。

### GEX 排名（做市商 gamma 定位）
```sql
SELECT underlying_ticker, SUM(gamma * open_interest) AS gex, SUM(open_interest) AS oi
FROM options_snapshots GROUP BY underlying_ticker ORDER BY ABS(gex) DESC LIMIT 10
```

### 期限结构（IV + OI 按到期日）
```sql
SELECT expiration_date, SUM(open_interest) AS oi, AVG(implied_volatility) AS avg_iv
FROM options_snapshots WHERE underlying_ticker = 'SPY'
GROUP BY expiration_date ORDER BY expiration_date LIMIT 15
```

### 全市场 PCR（情绪指标）
```sql
SELECT underlying_ticker,
  SUM(CASE WHEN contract_type='put' THEN open_interest ELSE 0 END) AS put_oi,
  SUM(CASE WHEN contract_type='call' THEN open_interest ELSE 0 END) AS call_oi,
  ROUND(SUM(CASE WHEN contract_type='put' THEN open_interest ELSE 0 END)::FLOAT
        / NULLIF(SUM(CASE WHEN contract_type='call' THEN open_interest ELSE 0 END), 0), 3) AS pcr
FROM options_snapshots GROUP BY underlying_ticker
HAVING SUM(open_interest) > 100000 ORDER BY pcr DESC LIMIT 10
```

### 高 IV 标的筛选
```sql
SELECT underlying_ticker, ROUND(AVG(implied_volatility), 2) AS avg_iv, SUM(open_interest) AS oi
FROM options_snapshots WHERE open_interest > 10000
GROUP BY underlying_ticker HAVING AVG(implied_volatility) > 1.0
ORDER BY avg_iv DESC LIMIT 10
```

### Max Pain（到期磁吸价）
```sql
WITH pain AS (
  SELECT strike_price,
    SUM(CASE WHEN contract_type='call' THEN open_interest * GREATEST(underlying_price - strike_price, 0) ELSE 0 END)
    + SUM(CASE WHEN contract_type='put' THEN open_interest * GREATEST(strike_price - underlying_price, 0) ELSE 0 END) AS total_pain
  FROM options_snapshots WHERE underlying_ticker = 'SPY' AND expiration_date = '2026-07-17'
  GROUP BY strike_price
)
SELECT strike_price, total_pain FROM pain ORDER BY total_pain ASC LIMIT 1
```

### OI 集中度 + IV skew（支撑阻力 + smile）
```sql
SELECT contract_type, strike_price, SUM(open_interest) AS oi, ROUND(AVG(implied_volatility),3) AS iv, AVG(delta) AS delta
FROM options_snapshots WHERE underlying_ticker = 'SPY' AND expiration_date = '2026-07-17'
GROUP BY contract_type, strike_price ORDER BY oi DESC LIMIT 20
```

### options_snapshots 表字段（44 个）

**列名注意**：`theoretical_price` 只存在于 `chain` 命令输出（CV `fair_market_value` 的映射名，Schwab 侧来自 theoreticalOptionValue）；SQL 表里没有这一列，定价请用 `fair_market_value`、`midpoint`、`trade_price` 或 `(bid+ask)/2`。

- **标的**：underlying_ticker, underlying_symbol, underlying_price, underlying_change_to_break_even, underlying_last_updated, underlying_timeframe
- **合约**：ticker（OCC 合约代码）, contract_type（call/put）, exercise_style, expiration_date, strike_price, shares_per_contract, break_even_price
- **Greeks + 定价**：delta, gamma, theta, vega, implied_volatility, fair_market_value, midpoint
- **报价**：bid, bid_size, ask, ask_size, quote_last_updated, quote_timeframe
- **成交**：trade_price, trade_size, trade_exchange, trade_conditions, trade_sip_timestamp, trade_timeframe
- **日统计**：open_interest, day_volume, day_open, day_high, day_low, day_close, day_change, day_change_percent, day_vwap, day_previous_close, day_last_updated
- **系统**：fetched_at

## 索引符号规则

## 字段参考

TradingView StockField 全量目录（随 tvscreener 版本生成）见 [references/fields.md](references/fields.md)；运行时用 `openbb-agent-cli equity.screener.fields --search <关键词>` 模糊查找，`--all` 穷举。

## 索引符号规则

CN 指数必须带交易所后缀（`000300.XSHG`、`399006.XSHE`）；美股指数别名 `SPX`、`DJI`、`IXIC`、`NDX`；HK：`HSI`、`HSCEI`、`HSTECH`。期货 symbol 为 `<品种码>.<交易所短码>`（如 `rb.SHFE`、`GC.COMEX`、`AU.SGE`），`--expiration YYYY-MM` 指定月份合约。

## 选择指南

| 需求 | 命令 |
|---|---|
| 单标的全合约 Greeks/IV | `derivatives.options.chain` |
| 跨标的多字段筛选 | `derivatives.options.screener` |
| 跨合约聚合（GEX/PCR/Max Pain） | `derivatives.options.query` |
| 单合约历史 K 线 / 单日 OHLCV | `derivatives.options.historical` / `derivatives.options.daily` |
| 财报分析 / 估值 | `stocks.fundamental.*` / `stocks.fundamental.ratios` + `stocks.estimates` |
| 内部人异动 / 政治交易信号 / 监管文件 | `stocks.insider_trading` / `government.trades` / `stocks.filings` |
| ETF 持仓变动 | `etf.holdings` + `etf.sectors` |
| 期货主连/月份合约历史 / 实时行情 / 合约搜索 | `futures.price.historical` / `futures.price.quote` / `futures.search` |
