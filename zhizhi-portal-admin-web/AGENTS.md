# zhizhi-portal-admin-web 工程规范

本工程为可选的独立测试 Portal 账号管理后台（Vue 3 + TypeScript + Element Plus + Vite），仅服务于 `zhizhi-portal-api` 的测试账号管理。

## 工程边界

- 保持极简与独立，仅处理测试 Portal 账号的查看、创建、编辑与密码提交；**禁止**引入 `zhizhi-admin-web` 的平台治理逻辑或 `zhizhi-web` 的对话功能。
- 本工程独立维护 `package.json`、`pnpm-lock.yaml`（`pnpm@9.15.0`）与构建脚本。
- 禁止在工程目录内留存或提交过程性文档、截图或 `docs/` 目录。

## 代码导航

- `src/App.vue`：账号列表与管理主界面。
- `src/api.ts`：对接 `zhizhi-portal-api` 的请求封装。
- `src/accountPayload.ts`：账号表单请求体组装与校验。
- `src/passwordCrypto.ts` & `src/rsaOaepFallback.ts`：登录与账号密码加密逻辑。
- `tests/`：Node 原生单元测试（`node --test tests/*.test.ts`）。

## 关键约定

- 密码提交必须沿用服务端下发公钥的加密链路，不在日志或错误提示中输出明文密码。
- 任何接口字段调整同步更新 `src/accountPayload.ts` 与对应单测。

## 开发与验证命令

所有命令在 `zhizhi-portal-admin-web/` 目录下执行：

```bash
corepack pnpm install --frozen-lockfile
corepack pnpm test
corepack pnpm run typecheck
corepack pnpm run build
```

本地联调：`corepack pnpm run dev`（默认监听 `127.0.0.1:5175`）。
