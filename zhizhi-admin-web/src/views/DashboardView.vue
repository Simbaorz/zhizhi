<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from "vue";
import { useRouter } from "vue-router";
import { ArrowRight, Check } from "@element-plus/icons-vue";

import BrandWordmark from "@/components/BrandWordmark.vue";
import NavIcon from "@/components/NavIcon.vue";
import { useAuthStore } from "@/stores/auth";
import { useDashboardStore, type DashboardStatus } from "@/stores/dashboard";
import { useScopeStore } from "@/stores/scope";
import { tenantScopeDisplayLabel } from "@/utils/scope";

const router = useRouter();
const auth = useAuthStore();
const scope = useScopeStore();
const dashboard = useDashboardStore();
const canVisit = (path: string) =>
  auth.isSuper
  || auth.navigation.some((item) => item.path === path)
  || (path.startsWith("/tenant-defaults")
    && auth.navigation.some((item) => item.path === "/tenant-defaults"));

function canReadTenantRoot(code: string): boolean {
  if (auth.isSuper) return true;
  return auth.tenantMembers.some(
    (member) =>
      member.tenant_id === scope.currentTenantId
      && member.status === "active"
      && member.roles.some(
        (role) =>
          role.role?.status !== "inactive"
          && role.permissions?.some(
            (permission) => permission.permission_code === code && permission.status !== "inactive",
          ),
      )
      && member.scopes.some((item) => {
        const granted = item.scope ?? item;
        return granted.scope_type === "tenant" && granted.scope_tenant_id === scope.currentTenantId;
      }),
  );
}

const access = computed(() => ({
  scenes: canVisit("/scenes"),
  skills: canVisit("/skills"),
  models: canVisit("/tenant-defaults") && canReadTenantRoot("llm.view"),
  sources: canVisit("/tenant-defaults") && canReadTenantRoot("data_sources.view"),
}));

const tenantLabel = computed(() => {
  const current = scope.currentTenantScope;
  return current ? tenantScopeDisplayLabel(current, scope.nodes) : "未选择租户";
});

const model = computed(() => dashboard.models.data?.model);
const modelName = computed(
  () => model.value?.display_name || model.value?.alias || model.value?.model_name || "尚未设置",
);
const source = computed(() => dashboard.sources.data?.source);
const sourceName = computed(
  () => source.value?.display_name || source.value?.source_key || "尚未绑定",
);
const modelActive = computed(
  () => dashboard.models.data?.binding?.status === "active" && model.value?.status === "active",
);
const sourceActive = computed(
  () => dashboard.sources.data?.binding?.status === "active" && source.value?.status === "active",
);
const sceneCount = computed(() => dashboard.scenes.data?.length ?? 0);
const skillCount = computed(() => dashboard.skills.data?.length ?? 0);
const missingWiki = computed(
  () => dashboard.scenes.status === "ready" && sceneCount.value === 0,
);
const unavailable = (status: DashboardStatus) =>
  ({ idle: "请先选择租户", loading: "正在加载", error: "加载失败", forbidden: "无查看权限", ready: "" })[status];

const cards = computed<
  Array<{
    title: string;
    iconKey: string;
    tone: "indigo" | "violet" | "sky" | "emerald";
    count: number | null;
    caption: string;
    path: string;
    status: DashboardStatus;
    ready: boolean;
    pending?: boolean;
  }>
>(() => [
  {
    title: "业务场景 Wiki",
    iconKey: "scenes",
    tone: "indigo",
    count: dashboard.scenes.data?.length ?? null,
    caption: missingWiki.value ? "尚未创建业务知识库" : `已接入 ${sceneCount.value} 个业务场景`,
    path: "/scenes",
    status: dashboard.scenes.status,
    ready: sceneCount.value > 0,
    pending: missingWiki.value,
  },
  {
    title: "技能资产",
    iconKey: "skills",
    tone: "violet",
    count: dashboard.skills.data?.length ?? null,
    caption: skillCount.value
      ? `已登记 ${dashboard.skills.data?.[0]?.name || dashboard.skills.data?.[0]?.asset_key}${skillCount.value > 1 ? ` 等 ${skillCount.value} 项` : ""}`
      : "尚未登记领域技能",
    path: "/skills",
    status: dashboard.skills.status,
    ready: skillCount.value > 0,
  },
  {
    title: "可用推理模型",
    iconKey: "models",
    tone: "sky",
    count: dashboard.models.data?.count ?? null,
    caption: dashboard.models.data?.binding ? `默认模型 · ${modelName.value}` : "尚未绑定默认模型",
    path: "/tenant-defaults?tab=model",
    status: dashboard.models.status,
    ready: modelActive.value,
  },
  {
    title: "业务数据源",
    iconKey: "data-sources",
    tone: "emerald",
    count: dashboard.sources.data?.count ?? null,
    caption: dashboard.sources.data?.binding ? `默认源 · ${source.value?.tag || sourceName.value}` : "尚未绑定默认数据源",
    path: "/tenant-defaults?tab=data-source",
    status: dashboard.sources.status,
    ready: sourceActive.value,
  },
]);

const readinessSteps = computed(() => [
  {
    key: "model",
    title: "绑定默认推理模型",
    detail: modelActive.value ? `当前生效：${modelName.value}` : "为当前租户指定默认对话与推理模型",
    done: modelActive.value,
    actionLabel: modelActive.value ? "管理模型" : "去配置",
    path: access.value.models ? "/tenant-defaults?tab=model" : "/global/models",
    visible: access.value.models || canVisit("/global/models"),
  },
  {
    key: "source",
    title: "接入只读业务数据源",
    detail: sourceActive.value ? `当前默认源：${sourceName.value}` : "配置只读数据库与标签映射，赋能安全取数",
    done: sourceActive.value,
    actionLabel: sourceActive.value ? "管理数据源" : "去接入",
    path: access.value.sources ? "/tenant-defaults?tab=data-source" : "/global/data-sources",
    visible: access.value.sources || canVisit("/global/data-sources"),
  },
  {
    key: "scene",
    title: "沉淀业务场景 Wiki",
    detail: sceneCount.value > 0 ? `已维护 ${sceneCount.value} 个业务场景知识库` : "补充业务口径与表字典，提升回答准确率",
    done: sceneCount.value > 0,
    actionLabel: sceneCount.value > 0 ? "查看场景" : "创建场景",
    path: "/scenes",
    visible: access.value.scenes,
  },
  {
    key: "agent",
    title: "登记技能与编排主智能体",
    detail: skillCount.value > 0 ? `已就绪 ${skillCount.value} 项技能，可编排专属智能体` : "组合提示词、MCP 工具与子智能体团队",
    done: skillCount.value > 0,
    actionLabel: "编排智能体",
    path: "/agents",
    visible: canVisit("/agents"),
  },
]);

const completedReadinessCount = computed(() => readinessSteps.value.filter((s) => s.done).length);
const readinessPercent = computed(() =>
  Math.round((completedReadinessCount.value / Math.max(readinessSteps.value.length, 1)) * 100),
);

const shortcutTiles = computed(() =>
  [
    { title: "智能体编排", subtitle: "主从协同与工具边界", iconKey: "agents", path: "/agents" },
    { title: "系统提示词", subtitle: "分组片段与模拟预览", iconKey: "global-prompts", path: "/global/prompts" },
    { title: "MCP 工具中心", subtitle: "远端协议与参数注入", iconKey: "global-mcp", path: "/global/mcp" },
    { title: "统一资源授权", subtitle: "多级组织继承治理", iconKey: "resource-grants", path: "/resource-grants" },
    { title: "运行状态监控", subtitle: "实例心跳与并发水位", iconKey: "runtime-monitor", path: "/runtime-monitor" },
    { title: "全局运行配置", subtitle: "快照周期与扫描策略", iconKey: "global-config", path: "/global-config" },
  ].filter((item) => canVisit(item.path.split("?")[0] || item.path)),
);

function go(path: string): void {
  const basePath = path.split("?")[0] || path;
  if (canVisit(basePath)) void router.push(path);
}

function reload(): void {
  void dashboard.load(scope.currentTenantId, access.value);
}

watch(
  [() => scope.currentTenantId, () => scope.nodes, () => JSON.stringify(access.value)],
  reload,
  { immediate: true },
);

onBeforeUnmount(() => {
  void dashboard.load("", access.value);
});
</script>

<template>
  <div class="home-workbench">
    <!-- 1. Full-Width Panoramic Architectural Flow Hero (~32% Viewport Height) -->
    <header class="workbench-hero">
      <!-- Ambient Architectural Background SVG (Orbital Rings & Luminous Grid) -->
      <svg class="hero-ambient-svg" viewBox="0 0 1440 360" fill="none" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
        <defs>
          <radialGradient id="zzGlowCenter" cx="50%" cy="55%" r="48%">
            <stop offset="0%" stop-color="#4F5BD5" stop-opacity="0.16" />
            <stop offset="55%" stop-color="#6366F1" stop-opacity="0.06" />
            <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0" />
          </radialGradient>
          <radialGradient id="zzGlowRight" cx="85%" cy="20%" r="36%">
            <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.14" />
            <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0" />
          </radialGradient>
          <linearGradient id="zzArcStroke" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stop-color="#4F5BD5" stop-opacity="0.02" />
            <stop offset="50%" stop-color="#4F5BD5" stop-opacity="0.22" />
            <stop offset="100%" stop-color="#38BDF8" stop-opacity="0.04" />
          </linearGradient>
        </defs>
        <rect width="1440" height="360" fill="url(#zzGlowCenter)" />
        <rect width="1440" height="360" fill="url(#zzGlowRight)" />
        <ellipse cx="720" cy="220" rx="520" ry="155" stroke="url(#zzArcStroke)" stroke-width="1.2" stroke-dasharray="5 6" />
        <ellipse cx="720" cy="220" rx="330" ry="102" stroke="url(#zzArcStroke)" stroke-width="1" />
        <ellipse cx="720" cy="220" rx="185" ry="62" stroke="#4F5BD5" stroke-opacity="0.12" stroke-width="1" />
      </svg>

      <!-- Top Executive Title & CTA Strip -->
      <div class="hero-header-bar">
        <div class="hero-copy">
          <div class="hero-status-row">
            <span class="hero-live-pill">
              <i class="live-dot" />
              <BrandWordmark variant="zhizhi" />
              <span class="hero-live-pill-meta">STUDIO · 开源企业级 Agent 平台</span>
            </span>
            <span class="hero-tenant-pill">当前租户 · {{ tenantLabel }}</span>
          </div>
          <h1>
            格物致知，让企业知识成为<span class="hero-accent-text">可执行的能力</span>
          </h1>
        </div>

        <div class="hero-actions">
          <el-button v-if="canVisit('/agents')" type="primary" @click="go('/agents')">
            进入智能体编排
            <el-icon style="margin-left: 6px"><ArrowRight /></el-icon>
          </el-button>
          <el-button v-if="canVisit('/global/prompts')" @click="go('/global/prompts')">
            系统提示词
          </el-button>
          <el-button v-if="access.scenes" @click="go('/scenes')">
            业务场景 Wiki
          </el-button>
        </div>
      </div>

      <!-- Panoramic 3-Stage Architecture Flowchart (Full Width) -->
      <div class="hero-flow-stage" aria-label="致知企业级智能体架构流程图">
        <!-- Stage 1: Enterprise Inputs -->
        <div class="flow-column">
          <div class="flow-col-label">01 · 企业知识与协议接入</div>
          <button
            type="button"
            class="flow-node"
            :disabled="!access.scenes"
            @click="go('/scenes')"
          >
            <span class="flow-node-icon tone-indigo"><NavIcon name="scenes" /></span>
            <span class="flow-node-copy">
              <strong>业务场景 Wiki & 技能</strong>
              <small>{{ sceneCount }} 场景 · {{ skillCount }} 技能</small>
            </span>
            <span class="flow-dot" :class="{ ok: sceneCount > 0 || skillCount > 0 }" />
          </button>

          <button
            type="button"
            class="flow-node"
            :disabled="!access.sources && !canVisit('/global/data-sources')"
            @click="go(access.sources ? '/tenant-defaults?tab=data-source' : '/global/data-sources')"
          >
            <span class="flow-node-icon tone-emerald"><NavIcon name="data-sources" /></span>
            <span class="flow-node-copy">
              <strong>只读业务数据源</strong>
              <small>{{ sourceActive ? (source?.tag || sourceName) : "SQL 安全取数源" }}</small>
            </span>
            <span class="flow-dot" :class="{ ok: sourceActive }" />
          </button>

          <button
            type="button"
            class="flow-node"
            :disabled="!canVisit('/global/mcp')"
            @click="go('/global/mcp')"
          >
            <span class="flow-node-icon tone-sky"><NavIcon name="mcp" /></span>
            <span class="flow-node-copy">
              <strong>MCP 开放工具协议</strong>
              <small>参数注入 · 字段屏蔽</small>
            </span>
            <span class="flow-dot" />
          </button>
        </div>

        <!-- Left Converging Flow Lines -->
        <svg class="flow-connector-svg" viewBox="0 0 110 190" fill="none" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id="zzFlowIn" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#94A3B8" stop-opacity="0.35" />
              <stop offset="100%" stop-color="#4F5BD5" stop-opacity="0.85" />
            </linearGradient>
          </defs>
          <path d="M0 34 C46 34, 58 95, 110 95" stroke="url(#zzFlowIn)" stroke-width="1.6" />
          <path d="M0 95 L110 95" stroke="url(#zzFlowIn)" stroke-width="1.8" />
          <path d="M0 156 C46 156, 58 95, 110 95" stroke="url(#zzFlowIn)" stroke-width="1.6" />
          <circle cx="106" cy="95" r="3.5" fill="#4F5BD5" />
        </svg>

        <!-- Stage 2: Central Gewu Agent Harness Engine -->
        <div class="flow-center-hub" @click="go('/agents')">
          <div class="hub-top-tag">
            <span class="hub-badge-dot" />
            <span>CORE ENGINE ·</span>
            <BrandWordmark variant="gewu" />
            <span>HARNESS</span>
          </div>
          <div class="hub-main-row">
            <span class="hub-emblem">
              <NavIcon name="agents" />
            </span>
            <div>
              <h2>致知 · 智能体编排引擎</h2>
              <p>多智能体主从委派 · 只读安全沙箱 · 配置快照热更新</p>
            </div>
          </div>

          <div class="hub-pillar-grid">
            <span class="hub-chip">
              <NavIcon name="models" />
              <span>模型：{{ modelActive ? modelName : "待绑定" }}</span>
            </span>
            <span class="hub-chip">
              <NavIcon name="prompts" />
              <span>动静分层提示词</span>
            </span>
            <span class="hub-chip">
              <NavIcon name="variables" />
              <span>全局变量注入</span>
            </span>
            <span class="hub-chip">
              <NavIcon name="global-config" />
              <span>就绪度 {{ readinessPercent }}%</span>
            </span>
          </div>
        </div>

        <!-- Right Radiating Flow Lines -->
        <svg class="flow-connector-svg" viewBox="0 0 110 190" fill="none" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id="zzFlowOut" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#4F5BD5" stop-opacity="0.85" />
              <stop offset="100%" stop-color="#0EA5E9" stop-opacity="0.7" />
            </linearGradient>
          </defs>
          <path d="M0 95 C52 95, 64 34, 110 34" stroke="url(#zzFlowOut)" stroke-width="1.6" />
          <path d="M0 95 L110 95" stroke="url(#zzFlowOut)" stroke-width="1.8" />
          <path d="M0 95 C52 95, 64 156, 110 156" stroke="url(#zzFlowOut)" stroke-width="1.6" />
          <circle cx="4" cy="95" r="3.5" fill="#4F5BD5" />
        </svg>

        <!-- Stage 3: Enterprise Governance & Delivery -->
        <div class="flow-column">
          <div class="flow-col-label">03 · 治理授权与业务交付</div>
          <button
            type="button"
            class="flow-node"
            :disabled="!canVisit('/resource-grants')"
            @click="go('/resource-grants')"
          >
            <span class="flow-node-icon tone-violet"><NavIcon name="resource-grants" /></span>
            <span class="flow-node-copy">
              <strong>多级组织资源授权</strong>
              <small>租户与组织树向下继承</small>
            </span>
            <span class="flow-dot ok" />
          </button>

          <button
            type="button"
            class="flow-node"
            :disabled="!canVisit('/agents')"
            @click="go('/agents')"
          >
            <span class="flow-node-icon tone-indigo"><NavIcon name="dashboard" /></span>
            <span class="flow-node-copy">
              <strong>企业级对话工作台</strong>
              <small>多轮流式 · 过程可观测</small>
            </span>
            <span class="flow-dot ok" />
          </button>

          <button
            type="button"
            class="flow-node"
            :disabled="!canVisit('/runtime-monitor')"
            @click="go('/runtime-monitor')"
          >
            <span class="flow-node-icon tone-emerald"><NavIcon name="runtime-monitor" /></span>
            <span class="flow-node-copy">
              <strong>运行态健康监控</strong>
              <small>实例心跳 · 并发水位</small>
            </span>
            <span class="flow-dot" />
          </button>
        </div>
      </div>
    </header>

    <!-- 2. High-Craft Telemetry KPI Strip -->
    <section aria-labelledby="overview-title" class="overview-section">
      <div class="section-heading">
        <div class="section-heading-left">
          <h2 id="overview-title">租户能力概览</h2>
          <span class="section-meta-pill">{{ tenantLabel }}</span>
        </div>
        <button type="button" class="text-button" @click="reload">刷新状态</button>
      </div>

      <div class="overview-cards">
        <article
          v-for="card in cards"
          :key="card.path"
          class="overview-card"
          :class="`tone-${card.tone}`"
          :aria-busy="card.status === 'loading'"
          @click="go(card.path)"
        >
          <div class="overview-card-top">
            <div class="overview-card-head">
              <span class="overview-icon-box" :class="`tone-${card.tone}`">
                <NavIcon :name="card.iconKey" />
              </span>
              <h3>{{ card.title }}</h3>
            </div>
            <span v-if="card.pending" class="state-badge pending">待配置</span>
            <span v-else-if="card.ready" class="state-badge ready">已就绪</span>
            <el-icon v-else class="card-arrow"><ArrowRight /></el-icon>
          </div>

          <div class="overview-card-metric">
            <strong class="overview-count">{{ card.count ?? "—" }}</strong>
            <span class="overview-caption" :class="{ 'error-text': card.status === 'error' }">
              {{ card.status === "ready" ? card.caption : unavailable(card.status) }}
            </span>
          </div>

          <div class="overview-progress-track">
            <div
              class="overview-progress-fill"
              :class="[`tone-${card.tone}`, { filled: card.ready }]"
            />
          </div>
        </article>
      </div>
    </section>

    <!-- 3. Asymmetric 12-Column Command Bento (7fr : 5fr) -->
    <div class="bento-grid">
      <div class="bento-main">
        <section class="bento-card" aria-labelledby="readiness-title">
          <header class="bento-card-head">
            <div>
              <h2 id="readiness-title">智能体上线就绪清单</h2>
              <p>完成以下核心配置，即可在致知工作台发起完整的多工具与知识问答。</p>
            </div>
            <div class="readiness-meter">
              <span class="readiness-ratio">{{ completedReadinessCount }} / {{ readinessSteps.length }}</span>
              <div class="readiness-bar">
                <div class="readiness-bar-fill" :style="{ width: `${readinessPercent}%` }" />
              </div>
            </div>
          </header>

          <div class="readiness-list">
            <div v-for="(step, idx) in readinessSteps" :key="step.key" class="readiness-row">
              <span class="readiness-check" :class="{ done: step.done }">
                <el-icon v-if="step.done"><Check /></el-icon>
                <span v-else>{{ idx + 1 }}</span>
              </span>
              <div class="readiness-copy">
                <strong>{{ step.title }}</strong>
                <small>{{ step.detail }}</small>
              </div>
              <button
                v-if="step.visible"
                type="button"
                class="readiness-action"
                :class="{ primary: !step.done }"
                @click="go(step.path)"
              >
                {{ step.actionLabel }}
                <el-icon><ArrowRight /></el-icon>
              </button>
            </div>
          </div>
        </section>

        <section class="bento-card" aria-labelledby="knowledge-title">
          <header class="bento-card-head">
            <div>
              <h2 id="knowledge-title">知识与技能资产</h2>
              <p>业务场景 Wiki 与 SOP 技能共同构成智能体的领域长期记忆。</p>
            </div>
            <div class="bento-head-links">
              <button v-if="access.scenes" type="button" class="text-button" @click="go('/scenes')">
                场景管理 <el-icon><ArrowRight /></el-icon>
              </button>
              <button v-if="access.skills" type="button" class="text-button" @click="go('/skills')">
                技能管理 <el-icon><ArrowRight /></el-icon>
              </button>
            </div>
          </header>

          <div class="assets-split">
            <div class="assets-col">
              <div class="assets-col-title">
                <span class="col-icon"><NavIcon name="scenes" /></span>
                <span>业务场景 Wiki</span>
                <span class="col-count">{{ sceneCount }}</span>
              </div>

              <div v-if="dashboard.scenes.status !== 'ready'" class="assets-placeholder">
                <span>{{ unavailable(dashboard.scenes.status) }}</span>
              </div>
              <div v-else-if="missingWiki" class="assets-empty">
                <p>尚未创建业务场景，添加业务口径与表字典即可激活精准取数能力。</p>
                <el-button v-if="access.scenes" size="small" type="primary" plain @click="go('/scenes')">
                  创建第一个场景
                </el-button>
              </div>
              <div v-else class="assets-rows">
                <button
                  v-for="scene in dashboard.scenes.data?.slice(0, 4)"
                  :key="scene.id"
                  type="button"
                  class="asset-line"
                  @click="go('/scenes')"
                >
                  <span class="asset-line-main">
                    <strong>{{ scene.name || scene.asset_key }}</strong>
                    <small>{{ scene.description || "业务场景 Wiki" }}</small>
                  </span>
                  <el-icon class="row-arrow"><ArrowRight /></el-icon>
                </button>
              </div>
            </div>

            <div class="assets-col">
              <div class="assets-col-title">
                <span class="col-icon"><NavIcon name="skills" /></span>
                <span>技能资源</span>
                <span class="col-count">{{ skillCount }}</span>
              </div>

              <div v-if="dashboard.skills.status !== 'ready'" class="assets-placeholder">
                <span>{{ unavailable(dashboard.skills.status) }}</span>
              </div>
              <div v-else-if="skillCount === 0" class="assets-empty">
                <p>尚未登记领域技能，可编写可复用的 SOP 技能供智能体按需加载。</p>
                <el-button v-if="access.skills" size="small" plain @click="go('/skills')">
                  前往技能管理
                </el-button>
              </div>
              <div v-else class="assets-rows">
                <button
                  v-for="skill in dashboard.skills.data?.slice(0, 4)"
                  :key="skill.id"
                  type="button"
                  class="asset-line"
                  @click="go('/skills')"
                >
                  <span class="asset-line-main">
                    <strong>{{ skill.name || skill.asset_key }}</strong>
                    <small>{{ skill.description || "Skill 领域技能" }}</small>
                  </span>
                  <span class="skill-chip">Skill</span>
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>

      <div class="bento-side">
        <section class="bento-card" aria-labelledby="runtime-title">
          <header class="bento-card-head">
            <div>
              <h2 id="runtime-title">当前运行时配置</h2>
              <p>租户级默认路由与执行策略摘要。</p>
            </div>
            <button
              v-if="canVisit('/global-config')"
              type="button"
              class="text-button"
              @click="go('/global-config')"
            >
              全局参数 <el-icon><ArrowRight /></el-icon>
            </button>
          </header>

          <div class="spec-rows">
            <div class="spec-row">
              <div class="spec-row-label">
                <span class="spec-icon tone-sky"><NavIcon name="models" /></span>
                <div>
                  <strong>默认推理模型</strong>
                  <small>租户级生效模型</small>
                </div>
              </div>
              <div class="spec-row-val">
                <span class="spec-primary">{{ modelName }}</span>
                <span class="spec-dot-tag" :class="{ ok: modelActive }">
                  <i />{{ modelActive ? "已启用" : "未设置" }}
                </span>
              </div>
            </div>

            <div class="spec-row">
              <div class="spec-row-label">
                <span class="spec-icon tone-emerald"><NavIcon name="data-sources" /></span>
                <div>
                  <strong>默认业务数据源</strong>
                  <small>{{ source?.driver ? `${source.driver.toUpperCase()} · 只读连接` : "SQL 查询路由源" }}</small>
                </div>
              </div>
              <div class="spec-row-val">
                <span class="spec-primary">{{ sourceName }}</span>
                <code v-if="source?.tag" class="spec-code">{{ source.tag }}</code>
              </div>
            </div>

            <div class="spec-row">
              <div class="spec-row-label">
                <span class="spec-icon tone-indigo"><NavIcon name="resource-grants" /></span>
                <div>
                  <strong>安全隔离与授权</strong>
                  <small>多级组织树向下继承</small>
                </div>
              </div>
              <div class="spec-row-val">
                <span class="spec-dot-tag ok"><i />沙箱隔离</span>
              </div>
            </div>

            <div class="spec-row">
              <div class="spec-row-label">
                <span class="spec-icon tone-violet"><NavIcon name="runtime-monitor" /></span>
                <div>
                  <strong>配置热更新机制</strong>
                  <small>快照定时刷新 · 无需重启</small>
                </div>
              </div>
              <div class="spec-row-val">
                <span class="spec-dot-tag ok"><i />自动生效</span>
              </div>
            </div>
          </div>
        </section>

        <section v-if="shortcutTiles.length" class="bento-card" aria-labelledby="shortcuts-title">
          <header class="bento-card-head">
            <div>
              <h2 id="shortcuts-title">核心能力入口</h2>
              <p>直达高频编排与平台治理模块。</p>
            </div>
          </header>

          <div class="shortcut-matrix">
            <button
              v-for="item in shortcutTiles"
              :key="item.path"
              type="button"
              class="shortcut-tile"
              @click="go(item.path)"
            >
              <span class="shortcut-icon"><NavIcon :name="item.iconKey" /></span>
              <span class="shortcut-copy">
                <strong>{{ item.title }}</strong>
                <small>{{ item.subtitle }}</small>
              </span>
              <el-icon class="shortcut-arrow"><ArrowRight /></el-icon>
            </button>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped src="@/styles/dashboard.css"></style>
