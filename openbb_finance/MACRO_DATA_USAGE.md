# 宏观数据接口使用指南

`openbb_finance` 的五个宏观数据命令都通过 `api` 调用，数据源按国家自动分流：**中国走 AKShare**，其他国家走 `openbb-oecd` / `openbb-econdb` 的 provider Fetcher（作为库依赖直接调用，无需安装 OpenBB 应用层）。

| 命令 | 中国 | 其他国家 | 说明 |
| :--- | :--- | :--- | :--- |
| `economy.indicators` | AKShare | EconDB | 经济指标时间序列 |
| `economy.cpi` | AKShare | OECD | 消费者价格指数 |
| `economy.gdp.nominal` | AKShare | OECD | 名义 GDP |
| `economy.available_indicators` | 静态目录 | EconDB 目录 | 可用指标目录（两者合并） |
| `economy.calendar` | futunn / akshare 聚合 | — | 财经日历事件 |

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
r = api.fetch("economy.available_indicators")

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
openbb-agent-cli economy.available_indicators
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
| `economy.available_indicators` | `use_cache` | `true` | EconDB 目录缓存一周 |
| `economy.calendar` | `start_date` / `end_date` | 当天 | 多源聚合 |

## 返回字段

| 字段 | 说明 |
| :--- | :--- |
| `date` | 日期 |
| `symbol` / `symbol_root` | 指标符号 / 根符号 |
| `country` | 国家 |
| `value` | 数值 |
| `source` | 数据源：`akshare` / `oecd` / `econdb` |
| `consensus` / `previous` | 预测值 / 前值（如有） |

`metadata` 带 `returned` / `filtered` / `source`，EconDB 分支还带 `provider_metadata`（各序列的单位、频率、数据集）。

## 注意事项

1. 中国宏观数据来自 AKShare（`akshare>=1.18.23`），更新频率取决于 AKShare 的更新周期。
2. 国际宏观数据直接调用 OECD / EconDB 的 provider Fetcher，`openbb-oecd` 与 `openbb-econdb` 是库依赖。
3. EconDB 用 `EmptyDataError` 表达的部分上游失败（例如 503）会表现为空结果（`records == []`），`api.describe("economy.indicators")["notes"]` 记录了这一边界。
4. `economy.available_indicators` 在 EconDB 请求失败时返回静态中国目录，失败记录在 `metadata["source_errors"]`。
