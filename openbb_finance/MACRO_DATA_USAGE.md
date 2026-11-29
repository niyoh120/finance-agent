# 宏观数据接口使用指南

`openbb_finance` 的五个宏观数据命令都通过 `api` 调用，数据源按国家自动分流：**中国走 AKShare**，其他国家走 `openbb-oecd` / `openbb-econdb` 的 provider Fetcher（作为库依赖直接调用，无需安装 OpenBB 应用层）。

| 命令 | 中国 | 其他国家 | 说明 |
| :--- | :--- | :--- | :--- |
| `economy.indicators` | AKShare | EconDB | 经济指标时间序列 |
| `economy.cpi` | AKShare | OECD | 消费者价格指数 |
| `economy.gdp.nominal` | AKShare | OECD | 名义 GDP |
| `economy.available-indicators` | 静态目录 | EconDB 目录 | 可用指标目录（两者合并） |
| `economy.calendar` | 富途经济数据（`nation=1` 含 HK/TW） | FMP `economic-calendar` | 财经日历：`source=auto` 为两者整行并集，可单选 |

## 中国指标（AKShare）

`economy.indicators` 的 `country` 为 `china` / `cn` / `中国` / `chinese` 时走 AKShare，支持指标：`GDP`、`GDP_YOY`、`CPI`、`CPI_YOY`、`PPI`、`PMI`。

```python
from openbb_finance import api

r = api.fetch("economy.indicators", symbol="GDP_YOY", country="china")
print(r.to_df().tail(5))

r = api.fetch("economy.indicators", symbol="CPI_YOY", country="china", start_date="2024-01-01", end_date="2024-12-31")
r = api.fetch("economy.indicators", symbol="PMI", country="china")

# CPI 月度 / 年度聚合（年度为各月均值）
r = api.fetch("economy.cpi", country="china", transform="yoy")
r = api.fetch("economy.cpi", country="china", frequency="annual")

# 名义 GDP
r = api.fetch("economy.gdp.nominal", country="china")
```

## 国际数据（OECD / EconDB）

`country` 为其他国家时，库通过统一执行器调用 provider Fetcher：传入可写的 credentials 字典、值为 `None` 的可选参数直接省略、同步提取器放到工作线程执行、返回结果统一转成 `Data`。provider 的参数校验错误（例如 EconDB 的 `OpenBBError`）归类为 `ParameterValidationError`，提取阶段失败归类为 `QueryError`。

```python
from openbb_finance import api

# EconDB：单国家 main 指标集（main 不能搭配多国家，会在请求前被拒绝）
r = api.fetch("economy.indicators", symbol="main", country="US", frequency="quarter", transform="toya")

# EconDB：多国家、多指标
r = api.fetch("economy.indicators", symbol="CPI", country="US,DE", transform="toya")

# EconDB 指标目录（`symbol` 可直接用于 economy.indicators）
r = api.fetch("economy.available-indicators")

# OECD CPI（默认 country=united_states, transform=yoy；country 支持逗号分隔和 'all'）
r = api.fetch("economy.cpi", country="united_states", transform="yoy", frequency="quarter")
r = api.fetch("economy.cpi", country="all", harmonized=True)

# OECD 名义 GDP（默认 country=china；country 为非中国时走 OECD）
r = api.fetch("economy.gdp.nominal", country="united_states", units="level")
```

CLI 等价写法：

```bash
openbb-agent-cli economy.indicators --symbol PMI --country china
openbb-agent-cli economy.indicators --symbol main --country US
openbb-agent-cli economy.cpi --country united_states --transform yoy
openbb-agent-cli economy.gdp.nominal --country china
openbb-agent-cli economy.available-indicators
```

## 参数速查

`api.describe("economy.indicators")` 返回完整 schema，这里列出要点：

| 命令 | 参数 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `economy.indicators` | `symbol` | 必填 | 中国：GDP/GDP_YOY/CPI/CPI_YOY/PPI/PMI；EconDB：基础指标、逗号分隔或 `main` |
| | `country` | `None` | ISO 代码或国家名，逗号分隔；中国变体走 AKShare；`main` 最多一个国家 |
| | `frequency` / `transform` / `use_cache` | `None` / `None` / `true` | EconDB 参数 |
| `economy.cpi` | `country` | `united_states` | 中国变体走 AKShare，其余走 OECD |
| | `transform` / `frequency` / `harmonized` | `yoy` / `monthly` / `false` | |
| `economy.gdp.nominal` | `country` | `china` | 中国走 AKShare，其余走 OECD |
| | `frequency` / `units` / `price_base` | `quarter` / `level` / `current_prices` | OECD 参数 |
| `economy.available-indicators` | `use_cache` | `true` | EconDB 目录缓存一周 |
| `economy.calendar` | `start_date` / `end_date` | UTC 当天 | 闭区间，UTC 自然日；不传 `start_date` 时以 `end_date`（或今天）为当天 |
| | `country` | `None` | ISO 代码或国家名（`US`、`cn`、`china`、`德国`）；省略覆盖全部地区——富途组合请求后按全部 12 个 `nation` 码分别核对并补入漏掉的事件；显式传入映射富途 `nation` 并按真实地区过滤（`KR`/`NZ`/`ES`/`CH` 等以富途繁体标签归一） |
| | `source` | `auto` | `auto` = FMP ∪ 富途整行并集；`convexvalue` / `futunn` 单选：源未配置或所有请求均失败为 `QUERY_ERROR`，取得至少一页后发生故障则返回已取行 + `_meta.coverage` 缺口（源、日期段、页号、必要时地区） |

## 返回字段

| 字段 | 说明 |
| :--- | :--- |
| `date` | 日期 |
| `symbol` / `symbol_root` | 指标符号 / 根符号 |
| `country` | 国家 |
| `value` | 数值 |
| `source` | 数据源：`akshare` / `oecd` / `econdb`；`economy.calendar` 为 `convexvalue`（FMP）或 `futunn`，每行字段全部来自该源 |
| `consensus` / `previous` | 预测值 / 前值（如有） |

`metadata` 带 `returned` / `filtered` / `source`，EconDB 分支还带 `provider_metadata`（各序列的单位、频率、数据集）。`economy.calendar` 的分段/分页故障在 `metadata.coverage`（源、日期段、页号）和 `source_errors` 中，`currency` / `unit` / 真实 `0` / 待发布 `actual=null` 如实输出。

## 注意事项

1. 中国宏观数据来自 AKShare（`akshare>=1.18.23`），更新频率取决于 AKShare 的更新周期。
2. 国际宏观数据直接调用 OECD / EconDB 的 provider Fetcher，`openbb-oecd` 与 `openbb-econdb` 是库依赖。
3. EconDB 用 `EmptyDataError` 表达的部分上游失败（例如 503）会表现为空结果（`records == []`），`api.describe("economy.indicators")["notes"]` 记录了这一边界。
4. `economy.available-indicators` 在 EconDB 请求失败时返回静态中国目录，失败记录在 `metadata["source_errors"]`。
5. 财经日历的 FMP 侧保留讲话、假日与待发布事件，按 UTC 分钟与富途做保守去重（翻译不同各留一行）；富途标题为繁体中文（`clientLang=1`）。
