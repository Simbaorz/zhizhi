# zhizhi-admin-web 工程规范

本工程为 Zhizhi 平台与租户管理控制台（Vue 3 + TypeScript + Element Plus + Pinia + Vite），面向平台管理员与租户管理员。

## 工程边界

- 仅承载管理配置、资源治理、权限与运行监控流程；**禁止**在本工程中添加面向终端用户的对话产品流。
- 本工程独立维护 `package.json`、`pnpm-lock.yaml`（`pnpm@9.15.0`）与构建脚本，不依赖仓库根级 Node 配置。
- 禁止在工程目录内留存或提交过程性文档（如 `design-qa.md`、QA 截图、`docs/` 草稿等）。

## 代码导航

- `src/views/`：各业务管理页面（含 `GlobalConfigView.vue` 五分段全局配置、`RuntimeMonitorView.vue` 运行监控与单轮耗时、`OrganizationView.vue`、`AgentManagementView.vue`、`McpManagementView.vue`、`PromptManagementView.vue`、`ModelManagementView.vue`、`DataSourcesView.vue`、`ResourceGrantView.vue`、`ScenesView.vue`、`SkillsView.vue` 等）。
- `src/api/`：与 `zhizhi-admin-api` 对齐的接口客户端与响应映射。
- `src/stores/`：Pinia 状态管理（登录态、租户上下文、配置与资源状态）。
- `src/components/`：通用布局、表单、编辑器与监控展示组件。
- `src/styles/` & `src/style.css`：全局视觉样式与主题变量。
- `src/utils/`：格式化、耗时展示、表单校验与辅助函数。
- `tests/`：Node 原生测试（`node --test`）与 Vitest 单元测试。

## 关键约定

- 与 `zhizhi-admin-api` 契约严格对齐：新增或调整后端字段（如全局配置分段字段、`duration_ms` / `timing_summary` 耗时指标）时，同步更新 TypeScript 类型、展示格式化逻辑与单测。
- 敏感凭据在前端始终保持掩码/只写语义，不得在本地存储、URL 或控制台日志中回显明文密钥。
- 保持 `vue-tsc --noEmit` 零类型错误，避免引入未声明的 `any` 掩盖契约偏差。

## 开发与验证命令

所有命令在 `zhizhi-admin-web/` 目录下执行：

```bash
corepack pnpm install --frozen-lockfile
corepack pnpm test
corepack pnpm run typecheck
corepack pnpm run build
```

本地联调：`corepack pnpm run dev`（默认端口 `5173`）或 `corepack pnpm run dev:server`（代理至 `http://127.0.0.1:8001`）。
