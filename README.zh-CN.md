<p align="center">
  <img src="assets/readme/01-hero-gewu-zhizhi.jpg" alt="致知 · 面向企业现有 B/S 业务系统的服务端 Agent Harness" width="100%" />
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README.md">English</a> · <a href="https://github.com/Simbaorz/gewu">格物 Gewu 内核</a> · <a href="LICENSE">MIT License</a>
</p>

---

## 一、缘起：从阳明心学「格物致知」到企业智能体

五百年前，王阳明在龙场悟道，提出**「格物致知，知行合一」**——真正的「知」，绝不是把书本死记硬背地塞进脑海，而是在真实事务中去观察、去查证、去厘清边界，让知识直接长出行动的能力。

今天的大模型世界，其实正经历着相似的转折。

过去几年，企业落地 AI 最常见的做法是建一个「搜索框」：把制度文档、操作手册、Wiki 统统切碎、向量化、做相似度召回，再塞进提示词让模型总结。这种方式能解决一部分问答，却常常脆弱——**文档一被切片，上下文结构就丢了；召回一旦漏掉某条前置条件，回答就似是而非；更关键的是，它不知道「今天发问的这位员工是谁、属于哪个分公司、能看哪张业务表」。**

这正是**致知（Zhizhi）**与**格物（[Gewu](https://github.com/Simbaorz/gewu)）**诞生的起点：

- **格物（Gewu）**，是独立、业务中立的 **Agent Runtime 内核**——负责「格物」：在受控沙箱里阅读原始结构化知识、调用工具核实事实、压缩长上下文、在信息不足时主动向人澄清，完成可靠的推理执行循环。
- **致知（Zhizhi）**，是面向企业落地的**服务端治理与编排平台**——负责「致知」：把租户隔离、组织架构、精细权限、模型与数据源路由、MCP 安全边界装配到每一次对话之中，让智能体**知其所当知、行其所当行**。

---

## 二、为什么个人 PC 智能体很强，却很难接进企业的 B/S 业务系统？

今天，无论是开源还是闭源，个人 PC 端的 Agent Harness（如各类本地编程助手、桌面智能体）都已经极其强大。它们运行在个人电脑上，通过一套 Harness 与丰富的 Tools 直接触达你本机的一切可用资源——本地文件系统、终端 Shell、个人浏览器、正在运行的桌面进程——是个人办公与编码的超级助手。

**但把视角拉回真实的商业世界，一个绕不开的现实摆在眼前：**

从互联网诞生至今，支撑绝大多数企业日常运转的，并不是跑在员工笔记本上的桌面软件，而是成千上万套 **B/S（Browser/Server）架构的业务系统**——OA、CRM、ERP、计费系统、客服工单、内部知识门户。它们运行在服务端，背后是严密的账号体系、多租户隔离、层层嵌套的组织树，以及绝不能外泄的数据库与业务接口凭据。

当企业想把个人 PC 端那套 Harness 搬进 B/S 业务系统时，立刻会撞上三堵墙：

1. **边界错位**：业务数据和核心接口都在内网服务端，跑在员工 PC 上的本地智能体既难接入，也无法被统一治理；
2. **权限缺失**：个人工具天生是单人视角，没有「租户隔离」「总公司 → 分公司 → 团队」的组织树，也管不住谁能用哪个模型、哪个库、哪几个 MCP 工具；
3. **安全与稳定性难托底**：服务端绝不能向终端用户开放任意 Shell 或本机写盘，也不能因为用户刷了一下网页、网络闪断，正在思考的对话就彻底丢流。

<p align="center">
  <img src="assets/readme/02-pc-vs-server-harness.jpg" alt="从个人电脑 Harness 到服务端 B/S Harness" width="100%" />
</p>

---

## 三、小而美：致知不是另一个 PC 智能体，而是 B/S 系统的服务端 Harness

**致知无意去抢个人电脑的桌面入口，也不打算替代企业已有的登录认证、员工目录或成熟业务页面。**

致知的定位非常克制——**小而美，做一套专为中小型企业快速接入现有 B/S 业务系统的服务端 Agent Harness 方案。**

企业原有 B/S 系统照常运行：继续由它负责用户登录、产品界面和业务权限，只需在调用致知 Web API 时透传可信的上下文（`tenant_code`、`active_organization_unit_id`、`principal_id`），致知就会在服务端完成从「知识装配」到「安全执行」的全流程，再将流式结果平稳送回原系统。

<p align="center">
  <img src="assets/readme/03-server-harness-architecture.jpg" alt="致知 × 格物 服务端智能体全景架构" width="100%" />
</p>

在这套轻巧的架构背后，致知把真实企业服务端上线绕不开的工程细节都做了扎实落地：

- **让知识保持原本的形状**：不强迫把文档打碎成失去结构的向量片段。制度、表字典、排障指南继续以文件与目录存在，通过 **Git 审核同步**，并按 **Scene（业务场景）**、**Skill（可复用领域技能）** 与**只读 Workspace** 清晰组织；智能体通过 `list`、`read`、`glob`、`grep`、`skill` 直接读懂原文，信息不足时用 `ask_user` 主动向用户澄清。
- **托管主从智能体与分层提示词**：支持在后台编排多个主智能体与子智能体（`delegate_agent` 主从委派与子轨迹追踪），配合**动静分层系统提示词**与**加密全局变量注入**，让不同业务线快速复用与定制。
- **五分段核心参数热更新**：模型超时、上下文压缩与微压缩策略、并发水位、流式与缓存参数全部上移到运营面板，**在线修改即时热生效，无需重启服务**。
- **服务端解耦流式与断流续传**：对话执行由后台任务与 HTTP 请求解耦，事件流写入 Redis 事件日志，前端刷新或弱网重连后凭 `last_event_id` 自动无缝续接；每轮同步采集精确**执行耗时明细（`duration_ms` / `timing_summary`）**，并内置极简纠错反馈浮层，持续反哺知识库优化。

---

## 四、精细权限管控：跟着企业组织树生长的治理体系

企业用不上智能体，很多时候不是模型不够聪明，而是**不敢放权**。

致知把权限治理设计成了平台的第一公民：**租户是强隔离边界；租户内部是任意深度的递归组织树**——不在代码里写死「省 / 市 / 部门 / 班组」任何固定层级，无论你是扁平创业团队还是多级分公司架构，都能直接映射。

管理后台将两个动作清晰拆开：
- **可用授权（Entitlement）**：决定某个租户或组织节点「被允许使用哪些资源」；
- **执行绑定（Binding）**：决定在该节点真正跑起来时「选用哪一个作为默认配置」。

<p align="center">
  <img src="assets/readme/04-governance-org-tree.jpg" alt="多租户强隔离与任意深度组织树精细权限管控" width="100%" />
</p>

整套治理秩序可以浓缩为一张极清晰的双向规则：

- **向下精细共享（Admin 治理面）**：统一纳管 **9 类资源**——平台全局 5 类（推理模型、业务数据源、Git 知识仓、MCP 工具、系统提示词）与组织内 4 类（托管智能体、业务场景、领域技能、文件工作区）。除文件工作区强制精确节点授权外，其余 8 类资源均可通过 **`include_descendants`（向下共享）开关**精准控制是「仅本级可用」还是「共享给全部子孙组织」。
- **向上自动继承（Runtime 执行面）**：每条会话在创建时绑定所属组织节点。当分公司或基层团队成员发问时，模型与数据源自动沿组织路径向上回溯命中**最近的有效绑定**；只读知识库自动将 `租户根 + 各级祖先 + 当前组织` 叠加挂载——**下级天然共享上级公共制度，上级绝不越权窥探下级私有文件**。

---

## 五、安全触手：通过 MCP 连接外部业务系统并增强能力

一个只会「翻文档」的助手很快会触及天花板——企业里真正值钱的问题，往往需要**一边读制度，一边查实时业务系统**（比如查一张订单的状态、调一个审批接口、核实数据库里的某笔流水）。

致知选择 **MCP（Model Context Protocol）** 作为服务端与外部世界交互的标准触手，但在「企业安全」上多走了关键一步：

<p align="center">
  <img src="assets/readme/05-mcp-security-bridge.jpg" alt="MCP 参数投影可信注入与独立 Data MCP 核数" width="100%" />
</p>

1. **参数投影裁剪 + 服务端可信注入**：把外部 MCP 工具暴露给大模型之前，致知会先将 `tenant_id`、`user_id`、`api_token` 等敏感参数从模型可见的 JSON Schema 中直接裁剪隐藏（`Omitted Paths`）；模型调用时只能填纯业务意图参数，服务端再强行注入真实可信的租户、组织、用户身份与加密全局变量，并校验拒绝任何越权字段——**即使遭遇提示词注入，大模型也看不见、改不了、伪造不了权限参数**。
2. **独立 `zhizhi-data-mcp` 只读核数服务**：针对企业最高频的数据库查数需求，致知内置了一套可独立部署的 Streamable HTTP MCP 服务。Web API 每次查询签发 60 秒短时 HMAC 签名令牌，由独立进程验签后通过物理隔离的**只读数据库连接池**查询 MySQL / PostgreSQL，数据库密码全程加密托管、永不离开服务端。
3. **收敛的安全面**：Runtime Workspace 严格只读，ToolSet 显式白名单，不暴露任意 Shell 或无限制文件写入，配合响应体积预算与全链路审计日志，把服务端风险关进笼子。

---

## 六、工程导航

仓库为单一 Git Monorepo，包含四个可独立构建与部署的子工程，并单向依赖独立开源的 [Gewu](https://github.com/Simbaorz/gewu) 内核：

| 工程 | 角色定位 | 技术栈 | 文档 |
| --- | --- | --- | --- |
| `zhizhi-backend` | 平台治理、Admin API、Web API、Celery Worker、独立 Data MCP 与可选测试 Portal | Python 3.12+ · FastAPI · Pydantic V2 · SQLAlchemy · Redis · `uv` | [中文](zhizhi-backend/README.zh-CN.md) · [English](zhizhi-backend/README.md) |
| `zhizhi-admin-web` | 平台与租户运营控制台（组织树、9 类资源授权、智能体编排、五分段热配置、运行监控） | Vue 3 · TypeScript · Element Plus · Pinia · Vite · pnpm | [中文](zhizhi-admin-web/README.zh-CN.md) · [English](zhizhi-admin-web/README.md) |
| `zhizhi-web` | 面向 B/S 集成的轻量试用工作台（SSE 断流续传、时间筛选分页、纠错反馈浮层、单轮耗时） | Vue 3 · TypeScript · Element Plus · Vite · SSE | [中文](zhizhi-web/README.zh-CN.md) · [English](zhizhi-web/README.md) |
| `zhizhi-portal-admin-web` | 可选的独立测试 Portal 账号与业务范围管理后台 | Vue 3 · TypeScript · Element Plus · Vite | [README](zhizhi-portal-admin-web/README.md) |

---

## 七、快速开始（本地一键体验）

### 环境要求
- Python 3.12+ 与 `uv`
- Node.js 22+ 与 Corepack（`pnpm`）
- Docker（用于自动拉起本地 MySQL 与 Redis）

### 三步跑通全套服务

1. **准备环境变量与本地配置**（仓库根目录即部署期 `PROJECT_HOME`，详细配置字段见 [后端指南](zhizhi-backend/README.zh-CN.md)）：

```bash
cp .env.example .env
```

按 `conf/*.example.yml` 准备 `conf/web.yml`、`conf/admin.yml`、`conf/worker.yml`、`conf/data-mcp.yml`（并设置独立的密钥与 `DATA_MCP_SIGNING_KEY`），在 `.env` 中配置一次性 `ADMIN_BOOTSTRAP_TOKEN`。

2. **一键启动全部本地服务**：

```bash
./scripts/start-local.sh
```

脚本会自动拉起本地 MySQL / Redis 容器、同步依赖（若同级目录存在 `../gewu/packages/agent-runtime` 则自动可编辑挂载）、检查端口并启动全部前后端进程（按 `Ctrl+C` 一键停止）：

| 服务 | 默认地址 | 说明 |
| --- | --- | --- |
| **Admin Web** | `http://127.0.0.1:5173` | 平台与租户管理后台（首次访问自动进入初始化向导创建超级管理员） |
| **Zhizhi Web** | `http://127.0.0.1:5174` | B/S 集成参考与对话试用工作台 |
| **Portal Admin** | `http://127.0.0.1:5175` | 本地测试账号与组织范围分配（使用超级管理员登录） |
| **Web API / Admin API** | `8000` / `8001` | 对话集成 API 与后台管理 API |
| **Data MCP / Portal API** | `8002` / `8003` | 独立只读查数 MCP 服务与本地测试宿主 |

3. **初始化并开始体验**：
   - 访问 `http://127.0.0.1:5173` 完成首次超级管理员初始化（完成后建议从 `.env` 删除 `ADMIN_BOOTSTRAP_TOKEN` 并重启 Admin API）；
   - 在后台配置模型、租户与组织树、知识场景或 MCP 工具；
   - 在 `http://127.0.0.1:5175` 分配一个测试账号与组织范围，即可在 `http://127.0.0.1:5174` 体验完整的服务端 Agent 对话与权限治理闭环。

> **说明**：生产环境下，企业现有 B/S 宿主系统直接调用 `zhizhi-web-api`（`8000`）并传入可信的租户、组织与调用方上下文即可，无需部署可选的测试 Portal。

---

## 许可证

本项目基于 [MIT](LICENSE) 协议开源。
