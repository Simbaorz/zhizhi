# zhizhi-web 工程规范

本工程为 Zhizhi Web API 试用客户端与企业集成参考实现（Vue 3 + TypeScript + Element Plus + Vite）。

## 工程边界

- 定位是轻量化对话试用与集成参考，**禁止**将其扩张为完整的企业 IM 产品、独立身份认证系统或管理后台。
- 本工程独立维护 `package.json`、`pnpm-lock.yaml`（`pnpm@11.5.0`）与构建脚本，不与仓库根目录或其他前端共享 Node workspace。
- 禁止在工程目录内留存或提交过程性文档、UI 概念草图或 `docs/` 目录。

## 代码导航

- `src/App.vue`：主会话工作台视图、侧边会话列表与上下文切换。
- `src/composables/useChat.ts`：核心对话状态机、流式 SSE 消费、断流重连续传、取消收敛与历史消息水合。
- `src/api/client.ts`：对接 `zhizhi-web-api` 与测试 Portal 认证的 HTTP / SSE 客户端。
- `src/api/passwordCrypto.ts` & `src/api/rsaOaepFallback.ts`：登录凭据前端加密辅助。
- `src/components/`：`ChatComposer.vue`、`MessageBubble.vue`、`MarkdownPreview.vue`。
- `src/types.ts`：会话、消息、SSE 事件与单轮耗时类型定义。
- `tests/`：Node 原生单元测试（`node --test tests/*.test.ts`）。

## 关键约定

- **SSE 续传与去重**：断线重连必须正确传递并推进 `last_event_id`，保证重放事件与历史水合不产生重复文本块或错乱工具状态。
- **单轮耗时展示**：实时流终态（`done`）与历史消息恢复都需一致解析并展示 `duration_ms` / `timing_summary`。
- **安全渲染**：Markdown 渲染输出必须经由 `dompurify` 清洗，防止 XSS。

## 开发与验证命令

所有命令在 `zhizhi-web/` 目录下执行：

```bash
corepack pnpm install --frozen-lockfile
corepack pnpm test
corepack pnpm run typecheck
corepack pnpm run build
```

本地联调：`corepack pnpm run dev`（默认端口 `5174`）。
