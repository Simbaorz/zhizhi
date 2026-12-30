# zhizhi-backend 工程规范

本工程是 Zhizhi 后端 Python `uv workspace`，统一承载领域应用层、对外与管理端 API、异步 Worker、独立 Data MCP 服务与可选测试 Portal 服务。

## 工程结构与职责

- `packages/zhizhi-application/src/zhizhi/`：Agent Runtime 装配、对话服务、能力编排、子代理、标题生成、视觉与业务数据工具。
- `packages/zhizhi-application/src/zhizhi_platform/`：平台底座（`platform_config.py` 全局五分段配置、`database.py`、`schema.py`、`security.py`、`iam/`、`llm/`、`agents/`、`mcp/`、`prompt_management/`、`resource_access/`、`runtime_monitor/`、`scene/`、`skill/`、`workspace/`、`data_source/`、`git/`、`variables.py` 等）。
- `apps/zhizhi-web-api/`：面向集成方与试用客户端的对话、会话、文件与流式 SSE API。
- `apps/zhizhi-admin-api/`：平台与租户管理后台 API（组织、IAM、模型、数据源、MCP、Managed Agents、Prompts、全局配置、运行监控等）。
- `apps/zhizhi-worker/`：Celery 异步任务执行器（同步、构建、异步清理等）。
- `apps/zhizhi-data-mcp/`：独立部署的受控业务数据 MCP 服务。
- `apps/zhizhi-portal-api/`：可选的独立测试 Portal 宿主与账号认证服务。
- `migrations/`：MySQL 8.0+ 幂等数据库升级脚本。
- 不为上述单个 `apps/*` 或 `packages/*` 增设独立的 `AGENTS.md`。

## 核心契约与不变式

- **依赖与类型规范**：Python 3.12+；所有 Pydantic 模型统一采用 Pydantic V2 语法；`zhizhi` 与 `zhizhi_platform` 可依赖外部 `gewu`，但绝不向 `gewu` 泄漏业务模型。
- **租户隔离与凭据安全**：所有查询与写入必须校验租户作用域；模型 API Key、数据库连接串、Git Token、MCP 认证等敏感凭据仅在服务端解密使用，响应与日志必须脱敏。
- **全局五分段配置（PlatformConfig）**：平台运行参数持久化于 `zhizhi_platform_config`，由后台五分段配置面板维护并通过热更新机制驱动 Runtime，不把应动态运维的核心参数硬编码回静态配置文件。
- **流式解耦与断流续传（SSE）**：Web API 对话流由后台解耦任务产出并写入事件日志（支持基于 `last_event_id` 断线重连续传、游标去重与取消收敛），不得在 HTTP 请求断开时直接丢失正在进行的轮次状态。
- **单轮耗时采集与透出**：每轮执行采集并持久化 `agent_run.duration_ms` 与 `timing_summary`，并在 SSE 终态事件、会话历史与运行监控接口中保持字段语义一致。
- **数据库演进**：涉及表结构变更时同步更新 `schema.py` 与 `migrations/` 下的幂等 MySQL 8.0+ SQL 脚本，并验证重复执行安全。

## 开发与验证命令

所有命令在 `zhizhi-backend/` 目录下执行：

```bash
uv sync --all-packages --all-extras --all-groups --frozen
uv run black apps packages --check
uv run ruff check apps packages
uv run mypy
uv run pytest
uv lock --check
```

仅在 `pyproject.toml` 依赖发生变化时更新 `uv.lock`；禁止提交 `.venv/`、`temp/`、`celerybeat-schedule` 或本地数据库/配置文件。
