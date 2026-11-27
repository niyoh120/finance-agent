# openbb_finance

`openbb_finance` 是一个面向 AI 写代码场景的金融数据命令库：命令发现、参数说明和执行走同一个入口 `openbb_finance.api`。`openbb-agent-cli` 是它的薄封装，命令由库里 Fetcher 的元数据自动生成。新增一个查询接口只需写一个带 `@command` 的 Fetcher，CLI、batch 和文档会自动跟上。

```python
from openbb_finance import api

api.list_commands()                      # 所有命令：name / summary / dynamic_schema / keep_empty_strings
api.describe("equity.price.historical")  # 参数 schema（类型、默认值、必填、描述）+ 返回字段 + 参考目录
result = api.fetch("equity.price.historical", symbol="600519.XSHG", limit=20)
result.records                           # list[Data]
result.metadata                          # returned/filtered/truncated/source_errors/...
result.to_dicts()                        # list[dict]（JSON 可序列化）
result.to_df()                           # pandas DataFrame

result = await api.afetch("equity.price.historical", symbol="AAPL")   # 异步入口
```

## 安装

在仓库根目录安装整个 workspace（`uv` workspace，Python 3.11+）：

```bash
mise run install
uv run --package openbb-finance python -c "from openbb_finance import api; print(len(api.list_commands()))"
```

依赖：`openbb-core`（Fetcher / Data 基类）、`openbb-oecd` 与 `openbb-econdb`（国际宏观数据的 provider Fetcher）、`akshare`、`baostock`、`tvscreener`、`httpx`、`pandas`。

## 错误模型

两类异常，均为 `openbb_finance.FinanceError` 子类，`str()` 只暴露脱敏后的 `{source, category, message}`；原始异常挂在 `__cause__` 上供本地调试。

| 异常 | 何时抛出 | CLI 退出码 |
| :--- | :--- | :--- |
| `ParameterValidationError` | 执行器第 1 阶段（`transform_query` / QueryParams 校验）失败，在任何上游请求之前。嵌套 provider 调用的参数校验错误原样向上传播 | 2（`PARAMETER_ERROR`） |
| `QueryError` | 第 2、3 阶段的其他异常：上游请求失败、provider 提取阶段抛错、返回记录校验失败 | 1（`QUERY_ERROR`） |

- **空结果是成功**：`EmptyDataError` 与没有记录都返回 `records == []`。
- **逐源结果**：所有公开命令的提取路径接入逐源收集器，区分「请求前被跳过（不记录）」「有效空响应（成功）」「实际请求失败（记录错误）」。失败源出现在 `metadata["source_errors"]`，每条为 `{source, category, message}`。

| 路由类型 | 实际请求失败时的公开行为 |
| :--- | :--- |
| 单源路由（`etf.search`、`index.search`、`index.snapshots`、`futures.price.quote`、期权链 Schwab 主查询） | 抛 `QueryError` |
| 多源回退（行情、报价、新闻、日历、搜索、期货搜索） | 有任一源数据就返回数据；全部失败返回空 records；两种情况都在 `source_errors` 列出失败源 |
| 有兜底数据的路由（`index.available` 静态目录、期权链 CV 补字段、`economy.available_indicators` 静态目录） | 返回兜底或主源数据，`source_errors` 列出失败的请求 |

**已知边界**：provider 内部用 `EmptyDataError` 表达的上游失败（例如 EconDB 503）会表现为空结果，这一点也写在 `api.describe("economy.indicators")["notes"]` 里。

**脱敏**：公开异常、`source_errors` 条目只暴露可序列化结构；`message` 去掉 URL 的 query string 和 userinfo、把配置中的凭据值替换为 `***`、截断上游响应片段。库内日志（含 `aggregator` 的逐源失败日志）只记录源名和脱敏后的类别。

## 命令一览

用 `api.list_commands()` 查看当前全部命令；每个命令的参数与返回字段见 `api.describe(name)`，或 `openbb-agent-cli <command> --help`。CLI README 的「命令参考 / 参数与返回字段」区段由 `python -m openbb_finance.docs` 从库生成。

| 分类 | 命令 |
| :--- | :--- |
| 股票 | `equity.price.historical`、`equity.price.quote`、`equity.search`、`equity.screener`、`equity.screener.fields` |
| 指数 / ETF | `index.available`、`index.search`、`index.price.historical`、`index.snapshots`、`etf.historical`、`etf.search`、`etf.holdings`、`etf.sectors` |
| 期货 | `futures.price.historical`、`futures.price.quote`、`futures.search` |
| 宏观 | `economy.calendar`、`economy.indicators`、`economy.cpi`、`economy.gdp.nominal`、`economy.available_indicators` |
| 新闻 / 技术 | `news.company`、`news.world`、`technical.indicators` |
| 期权（ConvexValue / Schwab） | `derivatives.options.chain`、`derivatives.options.screener`、`derivatives.options.query`、`derivatives.options.historical`、`derivatives.options.daily` |
| 基本面 / FMP | `stocks.fundamental.income/balance/cash/ratios`、`stocks.estimates`、`stocks.insider_trading`、`stocks.filings`、`government.trades` |

## 使用示例

```python
import asyncio
from openbb_finance import api, ParameterValidationError, QueryError

# 历史价格：limit 取最新 N 根；不传 limit 不截断
r = api.fetch("equity.price.historical", symbol="600519.XSHG", start_date="2026-04-01", end_date="2026-04-24", limit=20)
print(r.to_df().head())

# 多源回退：失败源在 metadata.source_errors
r = api.fetch("equity.price.quote", symbol="AAPL")
print(r.records[0].last_price, r.metadata.get("source_errors"))

# 股票筛选：必须提供真实过滤条件，否则在请求前抛 ParameterValidationError
try:
    api.fetch("equity.screener", market="china")
except ParameterValidationError as exc:
    print(exc.detail.message)
r = api.fetch("equity.screener", market="china", volume_min=1_000_000, fields=["SYMBOL", "NAME", "PRICE", "VOLUME"], limit=50)

# 字段参考目录随 describe 返回
ref = api.describe("equity.screener")["reference"]
print(ref["tvscreener_version"], ref["count"])

# 指数快照默认 us；指数分钟线
api.fetch("index.snapshots")
api.fetch("index.price.historical", symbol="000300.XSHG", interval="5m", start_date="2026-09-17", end_date="2026-09-23")

# 宏观：中国走 AKShare，其他国家走 OECD / EconDB provider
api.fetch("economy.indicators", symbol="PMI", country="china")
api.fetch("economy.indicators", symbol="main", country="US")
api.fetch("economy.cpi", country="united_states", transform="yoy")
api.fetch("economy.gdp.nominal", country="china")
api.fetch("economy.available_indicators")

# 技术指标
api.fetch("technical.indicators", symbol="600519.XSHG", indicators=["rsi", "macd"], limit=30)

# 期权链：Schwab 唯一合约源 + CV 补字段；窗口/ATM 信息在 metadata
r = api.fetch("derivatives.options.chain", symbol="SPY", dte_min=0, dte_max=45, atm=20, limit=50)
print(r.metadata["window"], r.metadata["atm_reference_price"], r.metadata.get("source_errors"))

# 自由 SQL：每个结果行一条动态列记录，计数在 metadata，空字符串原样保留
r = api.fetch("derivatives.options.query", sql="SELECT underlying_ticker, SUM(open_interest) AS oi FROM options_snapshots GROUP BY 1 ORDER BY 2 DESC LIMIT 10")

# 列表类命令不传 limit 返回全部
api.fetch("stocks.fundamental.income", symbol="AAPL", period="quarter")
api.fetch("etf.holdings", symbol="SPY", limit=20)

# 异步
async def main():
    return await api.afetch("news.company", symbol="AAPL")

asyncio.run(main())
```

同步 `api.fetch` 一律提交到库内常驻的后台事件循环线程执行，按循环缓存的 `AsyncClient` 可以跨调用复用；在已有事件循环里调用同步 `fetch` 也能正常返回，不会阻塞当前循环。

## 新增一个命令

在 `openbb_finance/models/` 下新增一个模块，定义具体 Fetcher 并用 `@command` 标注；库导入时用 `pkgutil` 扫描 `openbb_finance.models`，新模块会自动注册（命令名重复时导入阶段直接报错）。不要建只放元数据的中间 `Fetcher` 基类：OpenBB Core 的 `Fetcher.__init_subclass__` 会检查提取器。没有标注 `@command` 的 Fetcher 视为内部提取器。

```python
from typing import Any
from openbb_core.provider.abstract.data import Data
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.abstract.query_params import QueryParams
from pydantic import Field

from openbb_finance.commands import command


class MyQuery(QueryParams):
    symbol: str = Field(description="Symbol.")
    limit: int | None = Field(default=None, ge=1, description="Max records; None returns everything.")


class MyData(Data):
    symbol: str = Field(description="Symbol.")
    value: float = Field(description="Value.")


@command("my.command", "一句话说明（出现在 CLI 帮助与 README）")
class MyFetcher(Fetcher[MyQuery, list[MyData]]):
    require_credentials = False

    @staticmethod
    def transform_query(params: dict[str, Any]) -> MyQuery:
        return MyQuery(**params)  # 任何异常 → ParameterValidationError

    @staticmethod
    async def aextract_data(query: MyQuery, credentials, **kwargs):
        # kwargs["collector"] 由库传入：在发起请求/捕获异常处记录逐源状态
        return [{"symbol": query.symbol, "value": 1.0}]

    @staticmethod
    def transform_data(query: MyQuery, data, **kwargs):
        # 空列表 → 空成功；需要 metadata 时返回 AnnotatedResult(result=..., metadata=...)
        return [MyData.model_validate(row) for row in data]
```

之后无需改 CLI 或生成器：`api.list_commands()`、CLI 命令列表、`--help`、README 命令表都会自动包含它。limit/sort 一律做成 QueryParams 字段并在 `transform_data` 里用 `models/_transforms.py` 的 `tail`/`head`/`sort_records` 执行，保证库和 CLI 行为一致。

## 期货 Futures

用户层 symbol 为 `<品种码>.<交易所短码>`（查询时大小写均可）。

| 场景 | symbol | expiration | 说明 |
|---|---|---|---|
| 螺纹钢主连 | `rb.SHFE` | None | 无 expiration = 主连 |
| 螺纹钢 2026-10 合约 | `rb.SHFE` | `2026-10` | 月份合约 |
| 沪深300 主连 | `IF.CFFEX` | None | 中金所仅挂当月/次月/两季月 |
| COMEX 黄金主连 | `GC.COMEX` | None | |
| COMEX 黄金 2612 合约 | `GC.COMEX` | `2026-12` | 国际月份代码为 `GC26Z` |
| 黄金递延（SGE 现货） | `AU.SGE` | — | SGE 无主连，固定递延品种 |

支持交易所：国内 SHFE/DCE/CZCE/CFFEX/GFEX，国际 COMEX/NYMEX/CBOT。国际月份字母月：F/G/H/J/K/M/N/Q/U/V/X/Z 对应 1–12 月。

搜索说明：tdx 按服务目录分页匹配品种码/中文名/用户 symbol；搜索采用严格完整性策略：任一目标市场失败、目录不完整或预算耗尽时整体失败并回退，绝不返回部分结果；次连（L7）/加权（L9）/连续（00Y）辅助合约码不返回。CFFEX 目录在服务端不可用，CFFEX 搜索返回空并由 fetcher 回退 akshare；行情与 K 线仍请求 cffex 市场。

数据源：

- 全部交易所以 tdx（tdx-api HTTP 服务）为主源：中金所主连 `<CODE>L0`、其余国内主连 `<CODE>L8`、月份 `<CODE><YYMM>`；国际主连 `<CODE>00W`、月份 `<CODE><YY><字母月>`；SGE 用专用映射 `Au(T+D)`/`Ag(T+D)`/`Au99.99`。
- akshare 新浪兜底（`futures_zh_daily_sina`），未挂牌月份返回空结果；tdx 整体失败时同样走此兜底。
- SGE 现货递延产品与商品期货性质不同：无主连、无月份合约，仅 tdx 提供数据。

## 数据源路由

K 线数据采用单源路由（第一个返回数据的源胜出，失败自动回退到下一个源）：

| 市场 | 周期 | 路由优先级 |
| :--- | :--- | :--- |
| A 股 | 分钟线 | tdx → tickflow → baostock/akshare（baostock/akshare 按入库时间排序） |
| A 股 | 日/周/月线 | tdx → tickflow → baostock/akshare（baostock/akshare 按入库时间排序） |
| 美股/港股 | 日线及以上 | schwab → tdx → tickflow（港股：tdx → tickflow） |
| 美股/港股 | 分钟线 | schwab → tdx（港股分钟线仅 tdx） |
| 指数/ETF | 分钟线 | US：schwab → tdx（60m 仅 tdx、10m 仅 schwab）；CN/HK：仅 tdx |
| 指数/ETF | 日/周/月线 | 指数：cn 同 A 股、us 为 schwab → tdx、其余仅 tdx；ETF 同对应市场股票链 |
| 期货 | 日线及以上 | tdx → akshare（国际交易所/SGE/分钟线仅 tdx） |

BaoStock 可用性按请求时间范围判断（仅当其排在 akshare 之前时生效）：

- 日 K：交易日 `17:30` 后入库
- 复权因子：交易日 `18:00` 后入库
- 分钟 K：交易日 `20:00` 后入库
- 其它财务报告：第二自然日 `01:30` 后入库
- 周 K：周六 `17:30` 后入库
- 月 K：每月 1 号 `17:30` 后入库

财经日历、新闻采用多源聚合（`aggregator.aggregate_records`）：按字段级优先级合并，同一数据项的同一字段取优先级最高的数据源，低优先级数据源补充缺失字段。聚合中某源失败会记入 `source_errors`，日志只记录源名与脱敏类别。

## 指数/ETF 分钟线

`index.price.historical` 与 `etf.historical` 支持 `interval`（默认 `1d`）：`1m/5m/15m/30m/60m/1d/1w/1M`，美股另接受 `10m`；`1h` 统一为 `60m`。CN/HK 传入 `10m`、未知档位在参数校验阶段直接失败，不发起网络请求。

### 符号约定

| 输入 | 规范化结果 | 说明 |
| :--- | :--- | :--- |
| `000300.sh` / `000300.SS` / `000300.XSHG` | `000300.XSHG` | 显式交易所后缀优先 |
| `399006.sz` / `399006.XSHE` | `399006.XSHE` | 同上 |
| `000300`（指数接口裸六位） | 参数校验失败 | 裸指数代码有歧义，需补后缀或用 `index.search` / `index.available` 的完整 symbol |
| `510300` / `159915`（ETF 接口裸六位） | `510300.XSHG` / `159915.XSHE` | 保留市场推断 |
| `000300.BAD` / `899050.BJ` | 参数校验失败 | 未知后缀 |
| `SPX` / `$SPX` / `NDX` / `HSI` 等 | 同名规范别名 | 复用源端映射；未知指数标识验证失败 |
| `SPY` / `QQQ` / `BRK.B` | 大小写规范化 | 美股 ETF ticker 保留内部点 |
| `02800.HK` / `02800` | 原样保留 | 港股 ETF；裸四位数字会被推断为美股市场，故要求 `.HK` 后缀 |

### 分钟质量闸门与时间口径

逐源在返回后、采用前校验分钟序列：时间戳必须是带时分秒的 datetime、严格递增、无重复；某交易日多根 bar 全部折叠到午夜视为源端解码缺陷并拒绝。无效结果触发下一候选源，全部无效返回空结果，不会把缺陷数据包装成成功备用。

时间口径（均为 naive，按源端约定解释）：Schwab 分钟线为 America/New_York 本地时间、美股日线按 ET 交易日；TDX 分钟线为北京时间，美股会话跨北京时间午夜已按源端约定重构真实时间戳。

盘中最后一根未收盘 bar 的标记放在 `metadata["last_bar_partial"]`（含 `last_bar_market`、`last_bar_warning`），历史行情与 `technical.indicators` 共用。

## TDX 数据源（tdx-api 消费端）

`tdx` 源是 `services/tdx-api` 的 HTTP 消费端，运行依赖不含任何 TDX SDK。

### 启用顺序

1. 部署并启动 `tdx-api`（`mise run tdx-api` 或 Docker），用 `/healthz` 与 `/api/v1/status` 确认就绪。
2. 设置 `TDX_API_BASE_URL`（服务根地址，内部自动追加 `/api/v1`）；服务开启 `FA_TDX_API_KEY` 时同时设置一致的 `TDX_API_KEY`。
3. 地址缺失/为空时 TDX 源自动禁用；此时港股、国际期货、SGE 等 TDX 独占路由会返回空结果或抛查询失败（单源路由）。

### 资源预算

| 项 | 值 | 说明 |
| :--- | :--- | :--- |
| 连接超时 | 5s | 每次 HTTP 请求 |
| 读取超时 | 35s | 覆盖服务端 30s 请求预算 |
| 单次 fetch 总预算 | 60s | 覆盖排队、全部分页与跨市场请求 |
| K 线分页 | 单页 ≤1000，最多 20 页 | 超页数预算整体失败 |
| 搜索分页 | 每市场单页 ≤1000，最多 10 页 | 跨市场并发上限 3 |
| 搜索结果预算 | 单次 ≤10000 条 | 超出整体失败 |

### 历史分页与完整性

- K 线从最新窗口向历史方向翻页；指定 `start_date` 时翻到覆盖起点或服务明确历史尽头为止，输出按起止日期过滤；未指定 `start_date` 时返回最近 700 根。
- 服务 `complete=true` 为正常结束；游标停滞/回退、整页无新增、空页但未完结、页数或时间预算耗尽均抛 `SourceError` 触发路由回退。

### 搜索（严格完整性）

- 股票搜索覆盖 `cn_sh/cn_sz/hk/hk_gem/us`；明确的 A 股完整代码与带 `.HK` 后缀的港股代码走 `/instruments/info` 快路径。
- 期货搜索按 `/instruments` 有界分页后在客户端匹配。
- 任一目标市场失败、目录不完整或预算耗尽 → 整个搜索失败并交由路由回退。

### 成交量单位

A 股报价单位为手（`lot_size=100`）换算为股；A 股/美股 K 线即为股；港股 K 线返回原始手数；其余未知单位保留原始值。

## 配置

复制示例配置：

```bash
cp openbb_finance/openbb_finance.toml.example openbb_finance.toml
```

默认按顺序查找：当前工作目录的 `openbb_finance.toml`、`.openbb_finance.toml`、`~/.config/openbb_finance/config.toml`。

```toml
[sources.tickflow]
enabled = true
api_key = "${TICKFLOW_API_KEY}"

[sources.finnhub]
enabled = true
api_key = "${FINNHUB_API_KEY}"

[sources.tdx]
enabled = true
base_url = "${TDX_API_BASE_URL}"
api_key = "${TDX_API_KEY}"

[sources.schwab]
enabled = true
base_url = "${SCHWAB_API_BASE_URL}"
api_key = "${SCHWAB_API_KEY}"
```

| 配置 | 用途 |
| :--- | :--- |
| `sources.<name>.enabled` | 启用或禁用数据源 |
| `sources.tickflow.api_key` / `base_url` | TickFlow API Key 与地址 |
| `sources.finnhub.api_key` | Finnhub API Key（未配置时该源禁用） |
| `sources.tdx.base_url` / `api_key` | tdx-api 服务根地址（为空时源自动禁用）与可选共享密钥 |
| `sources.schwab.base_url` / `api_key` | schwab-api 服务地址（为空时源自动禁用）与可选密钥 |

`sources.<name>.api_key` 的值会参与错误脱敏（替换为 `***`）。敏感信息建议用 `${TOKEN}` 形式从环境变量注入。

支持的数据源名：`tdx`、`tickflow`、`finnhub`、`futunn`、`convexvalue`、`sina`、`eastmoney`、`baostock`、`akshare`、`openbb`、`schwab`。

## 开发

```bash
mise run openbb-finance-test    # 库 + CLI 全套离线测试
mise run openbb-finance-check   # 上述测试 + ruff check/format --check
uv run --package openbb-finance python -m openbb_finance.docs   # 重新生成 CLI README 生成区段与 fields.md
```

测试原则：Fetcher 的 transform 测试用 fixture 覆盖默认值、limit/sort、metadata、参数校验和逐源错误；逐源状态和国际宏观数据用真实适配器 / 真实 provider 代码，只替换 HTTP 响应；CLI 层参数化遍历所有命令检查签名生成、`--help` 与真实参数解析。
