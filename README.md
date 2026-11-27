# Finance Agent

Python monorepo for finance data ingestion, shared database models, the `openbb_finance` data command library and its CLI.

## Services

| 服务 | 目录 | 描述 |
| :--- | :--- | :--- |
| options-scraper | `services/options-scraper` | 抓取 Discord `UW Live Options Flow` 消息并写入数据库 |
| options-dashboard | `services/options-dashboard` | 内网 Streamlit 期权交易辅助面板（期权链、策略构建器、财报 IV Crush） |
| migrate | `migrate/Dockerfile` | 运行 Alembic 数据库迁移 |
| shared | `shared` | 共享数据库模型、连接和日志工具 |
| openbb-finance | `openbb_finance` | 金融数据命令库（`api.list_commands` / `api.describe` / `api.fetch`） |
| openbb-agent-cli | `openbb-agent-cli` | 库的薄封装，面向 agent 的 JSON CLI（命令由库自动生成） |

## 环境

- Python 3.12.12，推荐用 `mise` 管理
- PostgreSQL
- `uv`

复制环境变量模板：

```bash
cp .env.example .env
```

## 常用命令

先查看当前任务：

```bash
mise tasks ls
```

安装依赖：

```bash
mise run install
```

运行迁移：

```bash
mise run db-upgrade
```

启动服务：

```bash
mise run options-scraper
mise run openbb-agent-cli
mise run options-dashboard
```

`options-dashboard` 默认监听 `http://localhost:8501`，仅适用于内网。生产部署建议置于反向代理（Nginx/Caddy/Authelia）之后，由代理统一负责 TLS 与访问认证；容器本身不实现登录。所需环境变量：

- `CV_API_KEY`（ConvexValue Research Plan，覆盖美股期权 + FMP 全量财务数据）

镜像构建与发布：

```bash
mise run docker-build-options-dashboard
mise run docker-push-options-dashboard
mise run docker-build-push-options-dashboard
```

发布镜像相关任务：

```bash
mise run docker-build-all
mise run docker-push-all
mise run docker-build-push-all
```

当前镜像：

- `finance-migrate`
- `finance-options-scraper`

## openbb_finance 命令库

`openbb_finance/` 是金融数据命令库：每个带 `@command` 的 Fetcher 就是一个命令，`api.list_commands()` / `api.describe()` / `api.fetch()` 是唯一入口；`openbb-agent-cli` 的命令由库的元数据自动生成。国际宏观数据通过 `openbb-oecd` / `openbb-econdb` 的 provider Fetcher 获取。

```python
from openbb_finance import api

result = api.fetch("equity.price.historical", symbol="600519.XSHG", limit=20)
print(result.to_df().tail(), result.metadata)
```

使用说明、错误模型、数据源路由、环境变量和开发命令见 [`openbb_finance/README.md`](openbb_finance/README.md)，宏观数据见 [`openbb_finance/MACRO_DATA_USAGE.md`](openbb_finance/MACRO_DATA_USAGE.md)。

## 目录结构

```text
├── alembic/               # 数据库迁移
├── migrate/               # 迁移镜像
├── openbb-agent-cli/      # JSON CLI（库的薄封装）
├── openbb_finance/        # 金融数据命令库
├── services/
│   ├── options-dashboard/ # 期权面板
│   └── options-scraper/   # Discord 期权流抓取
├── shared/                # 共享 Python 模块
├── mise.toml              # 本地任务
└── pyproject.toml         # uv workspace
```
