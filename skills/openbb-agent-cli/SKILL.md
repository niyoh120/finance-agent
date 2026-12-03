---
name: openbb-agent-cli
description: 使用 openbb-agent-cli 或 openbb_finance 库获取金融数据。支持股票历史价格、行情报价、搜索（多源回退 + CV 整份目录）、筛选（3500+ 字段高级过滤和自定义返回字段）、指数与成分股、ETF（资料/国家权重/反向敞口/N-PORT）、期货（主连/月份合约）、财经日历（FMP ∪ 富途）、财报日历（美股 FMP / 中港富途）、宏观（中国 AKShare，国际 OECD/EconDB，FMP 专属序列与国债收益率/收益率曲线/风险溢价走 ConvexValue）、技术指标、新闻（Finnhub/FMP/富途并集，公告/外汇/加密/文章单走 FMP）、期权链/筛选/历史K线/自由SQL、财报三表/TTM 比率/关键指标/增长/原始报表/分地区与分业务营收/历史 EPS/电话会纪要、公司资料/同行/高管/薪酬/员工/市值/流通股/标识查询、机构持仓/13F、内部人交易、国会交易、SEC 文件、批量查询。当用户需要查询股票价格、筛选股票、获取市场数据、查看宏观数据、计算技术指标、查看期权数据、获取财报/分析师预测/机构与内部人持仓、一次聚合多个金融查询时使用此 skill。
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
- 失败的请求源出现在 `_meta.source_errors`（`[{source, category, message}]`）。单源路由失败直接报错；多源回退路由任一源有数据就返回，全部失败返回空；有兜底数据的路由（`index.available`、期权链 CV 补字段、`economy.available-indicators`）返回兜底数据。请求前被跳过的源（未启用、无对应能力）不出现。
- 新闻与日历命令的分段/分页故障另在 `_meta.coverage` 里定位到日期段与页号（见「新闻与日历」）。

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
| `economy.calendar` / `economy.indicators` / `economy.cpi` / `economy.gdp.nominal` / `economy.available-indicators` | 宏观（`economy.calendar` 为 FMP ∪ 富途并集，可选 `country`、`source`） |
| `technical.indicators` | 技术指标 |
| `news.company` / `news.world` | 新闻（整行并集，每行单一 `source`；见「新闻与日历」） |
| `equity.earnings-calendar` | 财报日历（`market=us` FMP 按挂牌地筛选；`hk`/`cn` 富途） |
| `equity.fundamental.*` / `equity.estimates` | 基本面：`income/balance/cash/ratios`（`ratios period=ttm`）、`metrics`、`{income,balance,cash}-growth`、`reported`（动态列保留 0/0.0/False）、`revenue-geographic`、`revenue-segment`、`historical-eps`、`transcript` |
| `equity.profile` / `peers` / `executives` / `compensation` / `employees` / `market-cap` / `share-statistics` / `lookup` | 公司资料（`view=sec`）、同行、高管、薪酬、员工、市值历史/快照、流通股、CIK/CUSIP/ISIN/交易所变体查询 |
| `equity.ownership.*` | `institutional`（汇总）、`holders`（持有人分析）、`form-13f`（13F 持仓明细）、`filings`（13F 申报列表，机构可无代码） |
| `etf.info` / `etf.countries` / `etf.equity-exposure` / `etf.nport-disclosure` | ETF 资料、国家权重、反向敞口（输入股票输出持有它的 ETF）、N-PORT 持仓 |
| `index.constituents` | 指数成分（`symbol=sp500/nasdaq/dowjones`，`historical=True` 取历史增删） |
| `economy.treasury-rates` / `economy.yield-curve` / `economy.risk-premium` | 国债收益率（≤90 天分段）、收益率曲线（`rate` 小数）、市场风险溢价 |
| `derivatives.options.chain` | 期权链（Schwab 唯一合约源 + CV 补空字段） |
| `derivatives.options.screener` / `.query` / `.historical` / `.daily` | 期权（ConvexValue） |
| `equity.filings` / `equity.insider-trading` / `government.trades` | SEC 文件（symbol/cik 全类型或跨市场按表格类型）、内部人交易（symbol / reporting_cik / reporting_name / 统计）、国会交易（`chamber=senate/house/all`） |
| `batch` | 批量查询（仅 CLI） |

## 关键行为与默认值

- `index.snapshots` 默认 `region=us`；`economy.cpi` 默认 `united_states` / `yoy`；`economy.gdp.nominal` 默认 `china`；`economy.indicators` 的 `country` 默认 `None`。
- `equity.screener` 默认 `limit=150`，`derivatives.options.screener` 默认 `limit=50`（服务端）。
- 列表类命令（fundamental/estimates/metrics/growth/reported/revenue、profile/peers/executives/…、holdings）默认 `limit=None`：不向上游传限额，本地也不截断。**跨市场列表是强制分页**（`equity.filings`、`government.trades`、`equity.insider-trading` 无选择器、`equity.ownership.holders`/`form-13f`：默认 200、上限 1000）；显式 `page` 是原始上游页号，与 `offset>0` 互斥。`equity.search` / `etf.search` 的 `mode=directory` 读取整份 CV 目录（股票约 9.6 万行）并本地分页，默认搜索不会请求全目录。**新闻与日历四条命令是强制分页**：`limit` 永远有值（省略即默认，`None` 也按默认处理，不能取消上限），超过硬上限报 `PARAMETER_ERROR`；`offset` 从 0 起，返回的 `_meta.page = {offset, limit, returned, total, has_more}`，`has_more=true` 时用 `offset += limit` 继续翻页。库只拉当前页需要的上游数据（新闻在单源路由时按 `offset+limit` 条窗口内去重行停止翻页，多源时读到链尾或请求预算为止；财报/财经日历按日期顺序拉段，够了就跳过后续段并在 `coverage` 标 `skipped: paging`）。`etf.holdings` 从不向上游传 limit；只传 `limit` 按排序后取前 N，`sort_by=None` 时按上游原始顺序取前 N。
- 期权链默认 `atm=20`、`limit=50`、按 `open_interest` 降序；`limit=0` 返回全部过滤后合约。
- 历史行情盘中最后一根未收盘 bar 的标记在 `_meta.last_bar_partial`。
- `derivatives.options.query` 每个结果行一条动态列记录，计数在 `_meta`，空字符串原样保留；`derivatives.options.screener` 的 `row_count`/`truncated` 在 `_meta`。
- 国际宏观数据：中国走 AKShare（GDP/GDP_YOY/CPI/CPI_YOY/PPI/PMI），CPI、GDP 其他国家走 OECD，经济指标与指标目录走 EconDB；FMP 专属美国单序列（`30YearFixedRateMortgageAverage`、`15YearFixedRateMortgageAverage`）在 `source=auto` 下走 ConvexValue，其余 FMP 单序列可显式 `source=convexvalue`。EconDB 用 `EmptyDataError` 表达的部分上游失败会表现为空结果。
- SEC 文件按**受理日**（`acceptedDate`）的 UTC 自然日筛选闭区间：只给结束日 D 时有 symbol/cik 回看 365 天、跨市场回看 90 天；`accepted_at` 保留上游时间精度，无偏移时间按 UTC 解释。`fmp-articles` 的无偏移时间按美东解释。
- `equity.ownership.*` 的 `year`/`quarter` 是 13F 期次（日历年季）。`equity.ownership.form-13f`：两者都省略取机构 `institutional-ownership/dates` 目录的最近期次；只给一个维度时按该维度在目录里取最新匹配（无匹配即空成功）；完整年季直接读明细。`institutional` / `holders`：两者都省略取最近已结束的 UTC 季度，只给一个报参数错误（上游对半指定期次回 502）。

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

- `CV_API_KEY`：ConvexValue（期权链补字段、期权筛选/SQL/历史/单日、FMP 基本面、FMP 新闻、FMP 财经日历、美股财报日历）。
- `SCHWAB_API_BASE_URL` / `SCHWAB_API_KEY`：schwab-api 服务，`derivatives.options.chain` 必需；美股行情/报价优先源。
- `TDX_API_BASE_URL` / `TDX_API_KEY`：tdx-api 服务，A 股/港股/期货主源。
- `FINNHUB_API_KEY`：`news.company`（美股）与 `news.world` 的 Finnhub 源；未配置时该源自动跳过，其余源照常。
- `TICKFLOW_API_KEY`：可选。
- 富途财经日历/财报日历/新闻为公开网页接口，无需密钥。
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

## 字段参考

TradingView StockField 全量目录（随 tvscreener 版本生成）见 [references/fields.md](references/fields.md)；运行时用 `openbb-agent-cli equity.screener.fields --search <关键词>` 模糊查找，`--all` 穷举。

## 索引符号规则

CN 指数必须带交易所后缀（`000300.XSHG`、`399006.XSHE`）；美股指数别名 `SPX`、`DJI`、`IXIC`、`NDX`；HK：`HSI`、`HSCEI`、`HSTECH`。期货 symbol 为 `<品种码>.<交易所短码>`（如 `rb.SHFE`、`GC.COMEX`、`AU.SGE`），`--expiration YYYY-MM` 指定月份合约。

## 新闻与日历

新闻和财经日历是**整行并集**：每一行的全部字段来自同一个数据源，`source` 列说明数据供应商（`finnhub` / `convexvalue` / `futunn`），`publisher` 是文章的出版方（路透、彭博……），两者互不替代。去重只在强匹配时发生，疑似重复各自保留。财报日历每个市场只有一家来源。

| 命令 | 数据路由 | 匹配与去重 | 关键约定 |
|---|---|---|---|
| `news.company` | 美股：Finnhub `company-news` + FMP `news/stock`（经 ConvexValue）；港股/A 股：富途按**纯数字代码**搜索（`00700.HK` 发 `00700`，`000001.XSHE` 发 `000001`）；省略 `symbol`：FMP `news/stock-latest` 全市场股票新闻 | `_meta.match`：`symbol` = 供应商给文章加了证券标签；`keyword` = 关键词命中（可能含行业综述/ETF，富途回显的查询代码已从 `symbols` 剔除）；`market_feed` = 全市场信息流 | 同一 UTC 发布日 + 归一化**完整标题**相同才去重（URL 在这里不作身份：同一链接可承载不同文章）；保留 Finnhub 整行，其次 FMP，最后富途。标题同前缀不同内容各留一行；数字之间的分隔有含义（`1.2%` ≠ `12%`） |
| `news.world` | Finnhub `general` + FMP `news/general-latest` + 富途中文快讯 | 同一有效 `http(s)` URL 去重（`www`、追踪参数、片段忽略）；无有效 URL 各留（标题是各源翻译，不作身份） | 标题按各源语言，不做标题匹配 |
| `economy.calendar` | `source=auto`：FMP `economic-calendar` ∪ 富途 `tabs=4`；也可 `convexvalue` / `futunn` 单选 | 同一 UTC 分钟 + 标准地区码 + 归一化完整指标名去重，保留 FMP 整行；翻译不同各留一行；仅有日期的行不参与分钟匹配 | `country` 可省略；显式国家先归一为代码再映射富途 `nation`（US→5、CN→1），按返回的**真实地区**过滤（富途一组返回 CN/HK/TW） |
| `equity.earnings-calendar` | `market=us`：FMP `earnings-calendar`，按**挂牌地**识别美股（`available-exchanges` 的 `countryCode`/`symbolSuffix` + `profile.exchange`）；`hk`/`cn`：富途 `tabs=1`（`marketList` 2/4） | 以供应商的**报告日**筛选；按报告日升序、同日按标准代码稳定排序 | 美股保留美国挂牌 ADR，排除 `GRG.L`/`0700.HK`；类别股别名 `BRK.B` ↔ FMP `BRK-B`；中港代码保留前导零与后缀 |
| `news.company kind=press-releases` / `news.world category=forex/crypto/articles` | 单走 FMP（ConvexValue）：`news/press-releases[-latest]`、`news/{forex,crypto}`（给 `symbol` 如 `EURUSD`/`BTCUSD` 与日期窗口）或 `news/{forex,crypto}-latest`（省略 `symbol` 取最新快照）、`fmp-articles` | 公告与外汇/加密新闻复用对应 UTC 窗口与去重规则；文章流忽略上游日期参数，按页向历史读取并本地过滤 | 文章 `source=convexvalue`，`publisher` 为出版方，`body` 为正文 |

### 日期、分页与空值

- 日期都是 **UTC 自然日、闭区间**，今天以 UTC 定日；各命令的默认值不同：
  - `news.company` 指定 `symbol`：省略 `start_date` = 以 `end_date`（或 UTC 今天）为终点的**近一周**；只给开始日查至今天。
  - `news.company` 省略 `symbol`、`news.world`：上游是当前快照。**不给任何日期**时直接返回供应商最新页的全部记录（实网最新页 250 条里有 183/248 条属于前一个 UTC 日，按“今天”过滤会得到空结果）；只给历史结束日 D 时按 D 当天的完整 UTC 自然日查询（FMP latest 同时发送覆盖该窗口的美东 `from/to`，冬季为 D−1 与 D）。
  - `economy.calendar`：默认 **UTC 当天**；只传一端查该日。
  - `equity.earnings-calendar`：不传日期查当天，只传一端查该日，两端则包含两端。
  - `equity.filings`：只给结束日 D 时按受理日回看（有 symbol/cik 365 天，否则 90 天），只给开始日查至今天。
- 显式 `start_date=null`、省略、CLI 默认参数、batch `limit: null` 在三个入口产生**相同的上游边界**；逆序区间、非法 `market`/`source`、非法 `limit` 在请求前报 `PARAMETER_ERROR`。
- 强制分页的默认值与硬上限：`news.company` / `news.world` 100 / 500；`economy.calendar` 500 / 2000；`equity.earnings-calendar` 200 / 1000；跨市场列表（`equity.filings` 不带标的、`government.trades` 带显式 limit 或 page、`equity.insider-trading` 无选择器、`equity.ownership.holders` / `form-13f`）默认 200、上限 1000。带标的单实体列表沿用 `limit=None`（默认）= 在请求预算内读完；`government.trades(chamber="all", symbol=…)` 的 `limit=None` 是合并列表、`offset` 必须为 0。`limit` 和 `offset` 都必须是整数（布尔值在请求前报 `PARAMETER_ERROR`），`limit` 不能超过硬上限，`offset` 不超过硬上限。`_meta.page.total` 在上游被分页截断或早停时为 `null`（未读完就无法知道总量），此时以 `has_more` 为准。
- 单次调用的上游请求预算：无论日期跨度、`offset` 或排序键，一次调用最多发 400 次上游分页请求。超出时停止读取、返回已读行并在 `coverage` 标 `truncated: request budget exhausted`（可辨识的部分结果）。预算只按**能进入结果**的行计：`symbol`/`country`/UTC 窗口过滤在计数之前执行，无日期行（排在尾部）不计入；富途财报段内不按行数截断（上游顺序与最终排序键不同），只受请求预算约束。新闻的按行早停只在**单源**路由时启用（多源去重会把行塌陷到高优先级源的时间戳上并重排，行边界无法证明稳定），多源时读到链尾或请求预算为止。预算计入传输层重试与挂牌地/资料查询；`has_more` 只指向校验器接受的 `offset`（截断到上限时 `has_more=false`）。
- `sort_by=symbol`（财报）需要全量排序，库会读完整个日期窗口再切页——这类查询不能省上游请求；按日期排序时才会提前停止。
- 分页范围：**FMP 新闻**按发布时间倒序从 `page=0` 续页，单窗触及页号上限或游标停滞且下界未覆盖时按预算缩窗续取（请求失败不缩窗），缩窗覆盖全部日期即为 `complete`，最终未取到的日期才写入 `_meta.coverage`。**富途财经日历**省略 `country` 时组合结果按地区（`nation` 码）分别拉取核对，补入组合链漏掉的地区事件；地区链失败记为含地区名的缺口。**FMP 财经日历**按 ≤7 天分段，该端点不分页（每个 `page` 返回同样内容），**相邻重复页即末页**。**FMP 财报日历**按 ≤7 天分段，从 `page=0` 翻到**空页**（非空短页继续）；相邻重复页不是末页——链停止并写入缺口，后面的记录未取。**富途**沿 `seqMark` 读到 `hasMore=0`，按事件 ID 去除跨页重复；游标是 `YYYYMMDD-偏移`（每页固定 20 行，上游不接受页大小参数），首页给出 `total` 后其余页**并发**读取（6 路），美股财报的 `profile.exchange` 挂牌地核验同样并发、每个代码只查一次。富途财报日历按 ≤7 天分段请求（更长窗口上游静默截断：整个 10 月只回 29 条，分段后 1058 条）。
- 空值：可选字段缺失为 `null`；真实的 `0`、`false`、空串保留；待发布的财经事件 `actual` 为 `null`。富途 `pub_type` 只保留原码。

### 单源零成功与部分成功的区别

- 并集命令（`news.*`、`economy.calendar` 的 `auto`）：某源全部请求失败 → 保留健康源的行，`_meta.source_errors` 列出失败源；所有源都失败 → 空结果 + 逐源错误，仍是成功（退出码 0）。
- 单选源（`economy.calendar` 的 `source=`、按市场的 `equity.earnings-calendar`、以及 `equity.filings` / `government.trades` / `equity.insider-trading` / `equity.ownership.*` 等 CV 单源业务查询）：至少一页/一段有效应答后发生故障 → 返回已取行 + 脱敏 `source_errors` + `_meta.coverage`（源、日期段、页号或查询分支）；所有主请求均失败或源未配置 → `QUERY_ERROR`。只有合法空应答且覆盖完整 → 成功返回空。
- 定位缺口：看 `_meta.coverage[].gaps[].scope`（如 `2026-06-08..2026-06-14/page 0`、`2026-06-15..2026-06-21` 表示该段因前段 429 被跳过）；`status` 为 `partial`/`failed`。401/402/429 与首页持续 502/503 会停止该源后续请求，不派生缩窗。

### 示例

```bash
# 美股个股新闻：Finnhub + FMP 并集，最新在前
openbb-agent-cli news.company --symbol AAPL --start-date 2026-11-20 --end-date 2026-11-27 --limit 40
# 港股：富途关键词搜索（发 00700），返回中文报道，match=keyword
openbb-agent-cli news.company --symbol 00700.HK
# 全市场股票新闻（省略 symbol），match=market_feed
openbb-agent-cli news.company --end-date 2026-11-27 --limit 20
# 全球新闻三源并集
openbb-agent-cli news.world --limit 30
# 财经日历：并集 + 国家过滤；单源；指定区间
openbb-agent-cli economy.calendar --country cn --start-date 2026-11-20 --end-date 2026-11-20
openbb-agent-cli economy.calendar --source futunn --start-date 2026-11-16 --end-date 2026-11-22
# 财报日历：美股（BRK.B 识别 FMP BRK-B）、港股、A 股
openbb-agent-cli equity.earnings-calendar --market us --symbol BRK.B --start-date 2026-05-01 --end-date 2026-05-02
openbb-agent-cli equity.earnings-calendar --market hk --start-date 2026-11-20 --end-date 2026-11-20
openbb-agent-cli equity.earnings-calendar --market cn --start-date 2026-10-30 --limit 500
# SEC 文件：只给结束日回看 365 天（有 symbol）；跨市场 10-K 90 天；显式 page 为原始上游页
openbb-agent-cli equity.filings --symbol AAPL --form-type 4 --to-date 2021-01-15 --limit 5
openbb-agent-cli equity.filings --form-type 10-K --limit 5
# 两院国会交易合并后全局切页；单院显式页
openbb-agent-cli government.trades --chamber all --limit 10
openbb-agent-cli government.trades --chamber house --page 0 --limit 2
# 内部人按姓名（精确匹配优先，最多 10 个 CIK）、按 CIK、统计
openbb-agent-cli equity.insider-trading --reporting-name "Musk Elon" --limit 5
openbb-agent-cli equity.insider-trading --symbol AAPL --statistics
# 公司资料（SEC 视图）、标识查询、13F 持仓
openbb-agent-cli equity.profile --symbol AAPL --view sec
openbb-agent-cli equity.lookup --cik 0000320193
openbb-agent-cli equity.ownership.form-13f --cik 1067983 --year 2026 --quarter 3 --limit 10
# 整份股票目录显式分页（第 2001 条起）
openbb-agent-cli equity.search --query "" --mode directory --offset 2000 --limit 1000
```

美股挂牌地规则的覆盖边界：裸代码（`AAPL`、美国挂牌 ADR 如 `BABA`）按 FMP 美股惯例视为美股；带点/横杠的代码先查 `available-exchanges` 目录——后缀属于境外交易所（`.L`、`.PR`）即排除，其余（含类别股 `BRK-B`、`BRK.A` 和无法凭形状判断的代码）都在同一 FMP 来源核对 `profile.exchange`，核验失败或指向境外则不作美股输出，并写入 `_meta.coverage`（`profile/<symbol>` 或 `available-exchanges`）。输入/输出统一用 `BRK.B` 别名。

## 选择指南

| 需求 | 命令 |
|---|---|
| 单标的全合约 Greeks/IV | `derivatives.options.chain` |
| 跨标的多字段筛选 | `derivatives.options.screener` |
| 跨合约聚合（GEX/PCR/Max Pain） | `derivatives.options.query` |
| 单合约历史 K 线 / 单日 OHLCV | `derivatives.options.historical` / `derivatives.options.daily` |
| 财报日历（哪个市场、哪家、哪天发财报） | `equity.earnings-calendar`（`--market us/hk/cn`） |
| 历史已披露 EPS / 电话会纪要 | `equity.fundamental.historical-eps` / `equity.fundamental.transcript` |
| 个股新闻 / 全球新闻 | `news.company`（`--symbol`，中港用数字代码）/ `news.world` |
| 财经日历（数据发布、讲话、假日） | `economy.calendar`（`--country`、`--source`） |
| 财报分析 / 估值 | `equity.fundamental.*`（三表、`ratios`、`metrics`、增长、原始报表、分地区/业务营收）+ `equity.estimates` |
| 公司资料 / 高管 / 员工 / 市值 / 流通股 | `equity.profile` / `equity.executives` / `equity.compensation` / `equity.employees` / `equity.market-cap` / `equity.share-statistics` |
| 机构持仓 / 13F | `equity.ownership.institutional` / `holders` / `form-13f` / `filings` |
| 内部人异动 / 政治交易信号 / 监管文件 | `equity.insider-trading` / `government.trades`（`--chamber`）/ `equity.filings` |
| 全市场股票 / ETF 目录 | `equity.search --mode directory` / `etf.search --mode directory` |
| 国债收益率 / 曲线 / 风险溢价 | `economy.treasury-rates` / `economy.yield-curve` / `economy.risk-premium` |
| ETF 持仓变动 | `etf.holdings` + `etf.sectors` |
| 期货主连/月份合约历史 / 实时行情 / 合约搜索 | `futures.price.historical` / `futures.price.quote` / `futures.search` |
