<p align="center">
  <img src="assets/readme/01-hero-gewu-zhizhi.jpg" alt="Zhizhi — A Server-Side Agent Harness for Enterprise B/S Systems" width="100%" />
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://github.com/Simbaorz/gewu">Gewu Runtime Kernel</a> · <a href="LICENSE">MIT License</a>
</p>

---

## 1. Origin: *Gewu Zhizhi* — Five-Hundred-Year-Old Philosophy Meets Modern Agents

Five centuries ago, the philosopher Wang Yangming articulated ***Ge Wu Zhi Zhi*** (格物致知) and ***Unity of Knowledge and Action*** (知行合一): true knowledge is never passive memorization locked inside a library; it comes from stepping into real affairs, verifying structure and facts, and turning understanding directly into disciplined action.

Enterprise AI is at that exact inflection point today.

The default playbook for years has been to place a search box in front of company documents—chop policies and wikis into chunks, embed them, retrieve similar paragraphs, and ask an LLM to summarize. That helps, until structure breaks during chunking, a decisive rule is missed by similarity search, or the model has no idea *who* is asking, *which branch* they belong to, or *which live database* holds today's truth.

That is why **Zhizhi (致知)** and **[Gewu (格物)](https://github.com/Simbaorz/gewu)** exist as a deliberate pair:

- **Gewu (格物)** is the standalone, business-neutral **Agent Runtime kernel**—responsible for investigating and executing: reading structured workspaces, invoking tools, compacting context, clarifying ambiguity via `ask_user`, and running reliable multi-turn agent loops.
- **Zhizhi (致知)** is the **server-side enterprise governance & orchestration layer**—responsible for knowing boundaries: assembling tenant isolation, organization trees, permissions, models, knowledge, and MCP guardrails for every single conversation so the agent *knows what it should know, and acts only within what it is allowed to touch*.

---

## 2. Personal PC Agents Are Powerful — Why Can't They Plug Into Enterprise B/S Systems?

Today's local/desktop Agent Harnesses—open-source and closed-source alike—are extraordinary personal assistants for coding and office work. Running right on your laptop, they use a Harness and Tools to reach everything on a personal machine: local filesystems, terminal shells, personal browsers, and local processes.

**Yet real companies don't run on personal laptops.**

Since the dawn of the web, the operational backbone of almost every business has been **B/S (Browser/Server) systems**—OA, CRM, ERP, billing platforms, ticketing consoles, and internal portals. They live on servers, governed by corporate identity providers, strict multi-tenant isolation, recursive organizational hierarchies, and sensitive credentials that must never leave the backend.

Trying to bolt a personal PC Agent Harness onto server-side B/S applications hits three walls immediately:

1. **Wrong runtime boundary**: Core systems and data live behind server-side APIs and databases, unreachable and ungovernable from an employee's laptop.
2. **No enterprise permission model**: Single-user desktop harnesses have no concept of tenants, arbitrary-depth org trees, or delegating models, data sources, and tools down a company hierarchy.
3. **Unacceptable server risk & fragility**: You cannot hand an arbitrary local shell to web users, store database passwords on clients, or lose an in-flight turn every time a browser tab refreshes.

<p align="center">
  <img src="assets/readme/02-pc-vs-server-harness.jpg" alt="From Personal PC Agent Harness to Server-Side B/S Agent Harness" width="100%" />
</p>

---

## 3. Small, Focused, Server-Side: Zhizhi's Deliberate Ambition

**Zhizhi is not another personal PC Agent Harness, nor does it try to replace your company's identity system, employee directory, or mature product UI.**

Zhizhi is built to be **small and sharp**: a **server-side Agent Harness** designed so **small and medium enterprises** can bring governed, production-ready Agent capabilities into their existing B/S business systems—quickly and without tearing down what already works.

Your existing B/S application continues to authenticate users and own the user experience. It simply forwards trusted caller context (`tenant_code`, `active_organization_unit_id`, `principal_id`) to Zhizhi Web API. Zhizhi resolves permissions and knowledge on the server, orchestrates Gewu to execute safely, and streams results cleanly back.

<p align="center">
  <img src="assets/readme/03-server-harness-architecture.jpg" alt="Zhizhi x Gewu Server-Side Agent Harness Architecture" width="100%" />
</p>

Under the hood, Zhizhi ships the real server-side engineering details enterprises actually need in production:

- **Knowledge keeps its native shape**: Policies, data dictionaries, and runbooks stay in human-readable files and directories reviewed in **Git**, organized as **Scenes**, reusable **Skills**, and **read-only Workspaces**. Agents explore them directly via `list`, `read`, `glob`, `grep`, `skill`, and request clarification with `ask_user`.
- **Managed Multi-Agent Orchestration & Layered Prompts**: Configure main agents and delegated subagents (`delegate_agent`) with traceable child execution, dynamic/static layered system prompts, and encrypted global variable injection.
- **Hot-Reloadable 5-Section Operations Config**: Tune LLM timeouts, context compaction, micro-compaction, concurrency, and stream policies live from the Admin console—zero process restarts.
- **Decoupled Resumable SSE & Per-Run Telemetry**: Turns execute decoupled from HTTP connections and write to a Redis event log so browsers resume cleanly via `last_event_id` after network blips or refreshes, paired with exact per-run timing (`duration_ms` / `timing_summary`) and lightweight inline answer feedback.

---

## 4. Fine-Grained Permission Governance Built for Real Organizations

Enterprises rarely hesitate on AI because models aren't smart enough—they hesitate because **they cannot control who sees and runs what**.

In Zhizhi, governance mirrors real corporate structure: **tenants are strict isolation boundaries**, and inside each tenant sits an **arbitrary-depth recursive organization tree** (never hardcoding fixed region/province/department levels).

Administrators cleanly separate two decisions:
- **Entitlements**: which resources a tenant or organization node is allowed to use or delegate;
- **Bindings**: which authorized resource is selected as active at that scope.

<p align="center">
  <img src="assets/readme/04-governance-org-tree.jpg" alt="Multi-Tenant Isolation and Arbitrary-Depth Organization Governance" width="100%" />
</p>

Two opposite flows keep administration and execution effortlessly clear:

- **Downward Sharing (Admin Governance)**: A unified model governs **9 resource types**—5 global resources (`model`, `data_source`, `git`, `mcp_tool`, `system_prompt`) and 4 scoped assets (`agent`, `scene`, `skill`, `files`). Every type except exact-node file workspaces supports an explicit **`include_descendants`** toggle to decide whether a grant applies strictly to that node or cascades to subordinate units.
- **Upward Inheritance (Runtime Resolution)**: Every conversation binds to its originating organization node. When a team member asks a question, model and data-source bindings walk upward to the **nearest active ancestor binding**, while read-only knowledge workspaces compose `Tenant + Ancestor Units + Active Unit`—subordinate teams automatically inherit company policies, while upper nodes never leak or peek into private branch files.

---

## 5. Secure Hands via MCP: Extending Capabilities Without Expanding Risk

A chatbot that can only read static docs quickly hits a ceiling. High-value enterprise answers combine **documented rules** with **live business truth**—checking an order, querying an internal CRM, or verifying a database record.

Zhizhi uses **MCP (Model Context Protocol)** to connect server-side agents to external systems, hardened with enterprise zero-trust guardrails:

<p align="center">
  <img src="assets/readme/05-mcp-security-bridge.jpg" alt="MCP Argument Projection, Trusted Injection, and Read-Only Data MCP" width="100%" />
</p>

1. **Argument Projection & Server-Side Trusted Injection**: Before an MCP tool schema is shown to an LLM, sensitive parameters (`tenant_id`, `user_id`, secrets, omitted paths) are stripped out. The model only supplies business-intent arguments; Zhizhi injects trusted identity and encrypted variables on the server and rejects any spoofed fields—**the model cannot see, alter, or forge privileged parameters**, even under prompt injection.
2. **Standalone `zhizhi-data-mcp` for Read-Only Business Queries**: For live SQL verification against MySQL and PostgreSQL, Zhizhi includes an independently deployable Streamable HTTP MCP server. Each query receives a fresh 60-second HMAC-signed grant verified before touching isolated read-only database pools; credentials stay encrypted on the server at all times.
3. **Deliberately Small Attack Surface**: Read-only runtime workspaces, explicit tool allowlists, no arbitrary shell execution or unrestricted file writes, MCP response-size budgets, and audit trails.

---

## 6. Repository Map

Zhizhi is a single Git monorepo containing four independently buildable and deployable projects, with a strict one-way dependency on the business-neutral [Gewu](https://github.com/Simbaorz/gewu) kernel:

| Project | Role | Stack | Guide |
| --- | --- | --- | --- |
| `zhizhi-backend` | Governance, Admin API, Web API, Celery Worker, standalone Data MCP, and optional test Portal | Python 3.12+ · FastAPI · Pydantic V2 · SQLAlchemy · Redis · `uv` | [README](zhizhi-backend/README.md) · [中文](zhizhi-backend/README.zh-CN.md) |
| `zhizhi-admin-web` | Platform & tenant console (org tree, 9-resource grants, agent orchestration, 5-section hot config, runtime monitor) | Vue 3 · TypeScript · Element Plus · Pinia · Vite · pnpm | [README](zhizhi-admin-web/README.md) · [中文](zhizhi-admin-web/README.zh-CN.md) |
| `zhizhi-web` | Lightweight B/S integration reference client (resumable SSE, time-range conversation filter & pagination, inline feedback, per-run timing) | Vue 3 · TypeScript · Element Plus · Vite · SSE | [README](zhizhi-web/README.md) · [中文](zhizhi-web/README.zh-CN.md) |
| `zhizhi-portal-admin-web` | Optional standalone test Portal account & scope management UI | Vue 3 · TypeScript · Element Plus · Vite | [README](zhizhi-portal-admin-web/README.md) |

---

## 7. Quick Start (Local Full Stack)

### Prerequisites
- Python 3.12+ and `uv`
- Node.js 22+ with Corepack (`pnpm`)
- Docker (for local MySQL & Redis containers)

### Run Locally in 3 Steps

1. **Prepare environment & local YAML config** (repository root is `PROJECT_HOME`; see [Backend Guide](zhizhi-backend/README.md) for full options):

```bash
cp .env.example .env
```

Create `conf/web.yml`, `conf/admin.yml`, `conf/worker.yml`, and `conf/data-mcp.yml` from their `conf/*.example.yml` templates with strong secrets and a shared `DATA_MCP_SIGNING_KEY`, and set a one-time `ADMIN_BOOTSTRAP_TOKEN` in `.env`.

2. **Launch the complete local stack**:

```bash
./scripts/start-local.sh
```

The launcher brings up local MySQL/Redis Docker containers, syncs backend/frontend dependencies (auto-installing an adjacent `../gewu/packages/agent-runtime` checkout in editable mode when present), verifies ports, and starts all services (`Ctrl+C` stops all app processes cleanly):

| Service | Local URL | Purpose |
| --- | --- | --- |
| **Admin Web** | `http://127.0.0.1:5173` | Platform & tenant console (routes to one-time Super Admin setup on a fresh DB) |
| **Zhizhi Web** | `http://127.0.0.1:5174` | B/S integration reference & chat workbench |
| **Portal Admin** | `http://127.0.0.1:5175` | Local test user & scope assignment (Super Admin login) |
| **Web API / Admin API** | `8000` / `8001` | Agent integration API & management API |
| **Data MCP / Portal API** | `8002` / `8003` | Standalone read-only SQL MCP server & optional local test host |

3. **Initialize & explore**:
   - Open `http://127.0.0.1:5173` to create the first Super Admin (then remove `ADMIN_BOOTSTRAP_TOKEN` from `.env` and restart Admin API).
   - Configure models, tenants, org units, Git knowledge scenes, or MCP tools in Admin Web.
   - Assign a test account and org scope in `http://127.0.0.1:5175`, then open `http://127.0.0.1:5174` to experience the governed server-side Agent workflow end-to-end.

> **Production integration note**: Your existing B/S host application calls `zhizhi-web-api` (`8000`) directly with trusted tenant, organization, and principal context—the optional test Portal is only for local evaluation.

---

## License

[MIT](LICENSE)
