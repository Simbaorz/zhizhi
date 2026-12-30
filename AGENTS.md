# Zhizhi 仓库总规范

本仓库为单一 Git Monorepo，包含四个独立构建与部署的子工程，仓库根目录同时作为部署期 `PROJECT_HOME`，托管共享配置模板 `conf/` 与跨工程编排脚本 `scripts/`。

## 子工程入口

修改具体子工程前，必须先读取该子工程根目录的 `AGENTS.md`。不为 `zhizhi-backend/apps/*` 或 `packages/*` 单独增设 `AGENTS.md`。

| 子工程 | 职责定位 | 入口规范 |
| --- | --- | --- |
| `zhizhi-backend/` | Python `uv workspace` 后端（`zhizhi-application`、Web/Admin/Portal API、Worker、Data MCP、SQL 迁移） | `zhizhi-backend/AGENTS.md` |
| `zhizhi-admin-web/` | 平台与租户管理控制台（Vue 3） | `zhizhi-admin-web/AGENTS.md` |
| `zhizhi-web/` | Web API 试用客户端与企业集成参考实现（Vue 3） | `zhizhi-web/AGENTS.md` |
| `zhizhi-portal-admin-web/` | 可选独立测试 Portal 账号管理后台（Vue 3） | `zhizhi-portal-admin-web/AGENTS.md` |

## 工作原则

- 先想后改：改动前明确假设、边界与取舍；关键上下文缺失时先向用户确认。
- 简洁优先：用最小设计与最少代码完成需求，不为假设性扩展引入多余抽象。
- 精准改动：只修改当前任务相关代码，不顺手重构或格式化无关文件。
- 结果可验证：优先用测试复现与锁定行为，再修改实现并运行受影响工程的检查。
- 不留历史包袱：除非明确要求迁移，不保留废弃逻辑、数据结构或旧 API 契约。

## 架构与领域边界

- **依赖方向**：Zhizhi 依赖外部内核 `gewu`；不得把 `gewu` 拷贝/vendor 进本仓库，也不得让 `gewu` 反向依赖 Zhizhi。
- **宿主机边界**：企业宿主应用负责终端用户鉴权、业务授权与可信租户/组织/主体上下文；Zhizhi 负责 Agent 能力配置、资源治理、Runtime 装配、持久化、管理流程与集成 API。
- **仓库结构边界**：根目录不是 Node.js workspace，禁止在根目录新增 `package.json`、`pnpm-lock.yaml` 或 `pnpm-workspace.yaml`；禁止创建嵌套 Git 仓库。
- **核心领域不变式**：
  - 租户是强隔离边界，所有租户级数据与操作必须严格按租户隔离。
  - 组织架构是任意深度树，禁止硬编码固定行政或组织层级。
  - 资源授权（Entitlement）决定范围可用/可委派边界，资源绑定（Binding）决定实际执行选择；模型选择沿当前组织节点向上回溯至祖先与租户取最近有效绑定。
  - 密钥与凭据仅在服务端解析，绝不返回给前端或 Runtime 调用方；Runtime Workspace 只读，ToolSet 走显式白名单，禁止暴露任意 Shell 执行或无限制写文件。

## 变更与仓库卫生纪律

- 保留用户未提交的无关改动，每次提交聚焦单一清晰目标；仅在对应工程依赖变化时更新其锁文件。
- 代码、注释、文档与界面文案统一保持 Zhizhi 术语，禁止残留外部来源项目或内部基础设施引用。
- 严禁读取、打印、复制或提交真实凭据、`secrets/`、`.env`、本地 `conf/*.yml`、运行时数据（`var/`、`temp/` 等）。
- **文档边界**：`docs/` 目录已纳入 `.gitignore`（仅用于本地归档设计图或参考文档，禁止 `git add -f` 强行提交）；QA 日志（如 `design-qa.md`）、审查草稿、一次性计划与临时截图等过程文档严禁放入子工程目录或提交到 Git。

## 跨工程验证

只运行受影响子工程的验证命令（详见各子工程 `AGENTS.md`）；跨工程改动需全部跑通。提交前执行 `git diff --check`，确认无生成物、凭据、运行时文件或过程文档混入变更。
