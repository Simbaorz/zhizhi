<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  ArrowDown,
  ArrowRight,
  Cpu,
  DataBoard,
  Monitor,
  QuestionFilled,
  Refresh,
  SetUp,
  WarningFilled,
} from "@element-plus/icons-vue";

import { ApiError } from "@/api/http";
import {
  getRuntimeMonitorOverview,
  type LaneMetrics,
  type RuntimeInstanceView,
  type RuntimeMonitorOverview,
  type ServiceRole,
  type ServiceRoleSummary,
} from "@/api/runtimeMonitor";
import { useUiStore } from "@/stores/ui";

const POLL_INTERVAL_MS = 5000;

const ui = useUiStore();
const loading = ref(false);
const errorMessage = ref("");
const autoRefresh = ref(true);
const includeOffline = ref(false);
const overview = ref<RuntimeMonitorOverview | null>(null);
const selectedRole = ref<ServiceRole>("admin-api");
const hasManualSelection = ref(false);
const expandedInstanceIds = ref<string[]>([]);
const lastUpdatedAt = ref("");

let pollTimer: number | null = null;
let inFlight = false;

const METRIC_HELP = {
  rss: "该服务角色下所有在线实例的常驻物理内存（RSS）总和。若持续单调上涨不回落，需排查内存泄漏或大对象未释放。",
  eventLoop:
    "asyncio 事件循环调度延迟（取所有在线实例中的最大值）。正常应低于 20ms；超过 50ms 说明主线程出现同步阻塞；历史峰值反映进程启动至今最严重的一次卡顿。",
  dbPool:
    "SQLAlchemy 平台数据库连接池水位（使用中 / 容量上限）。容量持续接近 100% 或频繁溢出，说明存在慢 SQL、长事务或并发超出连接池配额。",
  loggingQueue:
    "非阻塞日志异步队列水位。正常应接近 0；一旦出现丢弃数，表示日志输出速率已超过磁盘或标准输出吞吐能力。",
  agentTurns:
    "当前并发执行的 Agent 对话轮次（活跃 / 进程上限）。排队数上升表示进入背压保护；累计拒绝数大于 0 说明并发已超出限流阈值。",
  memoryBudgets:
    "进程级在途字节内存配额（多模态图片原图/编码/模型载荷、MCP 响应缓冲、上传/下载缓冲），防止大载荷导致 OOM。",
  httpIo:
    "HTTP 文件上传接收、下载输出与同时打开文件句柄的并发准入控制器水位，避免大文件传输挤占业务请求线程。",
  outboundPools:
    "向外呼出的 HTTP 持久连接池（LLM 模型接口与远端 MCP 服务）。Queued > 0 表示连接池已打满，上游响应变慢或并发过高。",
  dataMcp:
    "业务数据查询 MCP 的受控数据源引擎池配额与当前活跃只读 SQL 查询数。",
  worker:
    "后台异步 Worker 进程的消费状态，承载场景 Git 同步与过期附件清理等任务。",
  lanes:
    "同步阻塞操作（CPU 密集型、同步外部 SDK、文件系统读写）卸载到独立有界线程池执行，避免卡死异步事件循环。",
  laneRunning: "当前正在线程池中执行同步任务的线程数 / 最大工作线程数。",
  laneQueued: "工作线程全部占满后正在等待调度的任务数 / 队列容量上限。",
  laneErrors: "拒绝（队列满直接拒收）/ 超时（排队超过等待时限）/ 失败（任务执行抛出异常）。",
  laneDuration: "最慢在途（当前仍在运行中最久任务的耗时）/ 历史最大（启动以来单次任务最长耗时）。",
  laneSaturated:
    "该通道当前连续处于满载状态的时间。filesystem 通道持续饱和过久会触发进程就绪探针降级。",
} as const;

const LANE_LABELS: Record<string, { name: string; hint: string }> = {
  cpu: { name: "CPU 计算", hint: "密码学、JSON/文本计算等 CPU 密集型同步任务" },
  external: { name: "外部同步客户端", hint: "Git、对象存储、同步 SDK 等外部 I/O 调用" },
  file_interactive: { name: "文件交互读写", hint: "面向在线请求的轻量工作区文件读写" },
  file_bulk: { name: "文件批量操作", hint: "压缩包解压、目录遍历与大文件批量操作" },
};

const BUDGET_LABELS: Record<string, string> = {
  image_raw: "图片原始字节",
  image_encoded: "图片编码字节",
  image_provider_payload: "模型图片载荷",
  mcp_response: "MCP 响应缓冲",
  mcp_response_buffer: "MCP 响应缓冲",
  upload_buffer: "上传内存缓冲",
  download_media: "下载流缓冲",
};

const HTTP_IO_LABELS: Record<string, string> = {
  upload_ingress: "上传并发接收",
  download_egress: "下载并发输出",
  download_open_files: "下载打开文件数",
};

const OUTBOUND_POOL_LABELS: Record<string, string> = {
  llm_provider: "LLM 模型外呼池",
  mcp_remote: "远端 MCP 连接池",
};

const REASON_LABELS: Record<string, string> = {
  heartbeat_timeout: "心跳上报超时，实例可能已退出或网络中断",
  process_not_started: "进程尚未完成初始化",
  database_not_started: "数据库连接尚未就绪",
  redis_not_started: "Redis 连接尚未就绪",
  iam_not_started: "IAM 认证模块尚未就绪",
  filesystem_interactive_saturated: "文件交互读写线程池持续饱和",
  filesystem_bulk_saturated: "文件批量操作线程池持续饱和",
};

const services = computed<ServiceRoleSummary[]>(() => overview.value?.services ?? []);

const activeService = computed<ServiceRoleSummary | null>(() => {
  if (!services.value.length) return null;
  return (
    services.value.find((item) => item.role === selectedRole.value) ?? services.value[0] ?? null
  );
});

const activeAggregated = computed(() => activeService.value?.aggregated ?? null);

const activeLaneRows = computed(() => buildLaneRows(activeAggregated.value?.blocking_lanes));

const activeMemoryBudgetEntries = computed(() =>
  Object.entries(activeAggregated.value?.memory_budgets ?? {}),
);

const activeHttpIoEntries = computed(() => Object.entries(activeAggregated.value?.http_io ?? {}));

const activeOutboundPoolEntries = computed(() =>
  Object.entries(activeAggregated.value?.outbound_http_pools ?? {}),
);

const hasExtendedTelemetry = computed(
  () =>
    activeMemoryBudgetEntries.value.length > 0 ||
    activeHttpIoEntries.value.length > 0 ||
    activeOutboundPoolEntries.value.length > 0,
);

const hasSnapshotDrift = computed(
  () => (activeAggregated.value?.snapshot_versions.length ?? 0) > 1,
);

function buildLaneRows(
  lanes: Record<string, LaneMetrics> | undefined | null,
): Array<{ key: string; label: string; hint: string; metrics: LaneMetrics }> {
  if (!lanes) return [];
  const order = ["cpu", "external", "file_interactive", "file_bulk"];
  const keys = [
    ...order.filter((k) => k in lanes),
    ...Object.keys(lanes).filter((k) => !order.includes(k)).sort(),
  ];
  return keys.map((key) => ({
    key,
    label: LANE_LABELS[key]?.name ?? key,
    hint: LANE_LABELS[key]?.hint ?? "同步阻塞任务执行通道",
    metrics: lanes[key],
  }));
}

function roleIcon(role: ServiceRole) {
  if (role === "web-api") return Monitor;
  if (role === "admin-api") return SetUp;
  if (role === "data-mcp") return DataBoard;
  return Cpu;
}

function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value >= 100 || index === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[index]}`;
}

function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  return `${ms.toFixed(ms >= 100 ? 0 : 1)} ms`;
}

function formatSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds <= 0) return "0s";
  if (seconds < 1) return `${(seconds * 1000).toFixed(0)} ms`;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}m ${secs}s`;
}

function formatUptime(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "< 1m";
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  if (mins > 0) return `${mins}m`;
  return `${total}s`;
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function ratioPercent(used: number, capacity: number): number {
  if (!capacity || capacity <= 0) return 0;
  return Math.min(100, Math.round((used / capacity) * 100));
}

function ratioTone(used: number, capacity: number): "ok" | "warn" | "danger" {
  const pct = ratioPercent(used, capacity);
  if (pct >= 90) return "danger";
  if (pct >= 70) return "warn";
  return "ok";
}

function outboundPoolTone(active: number, capacity: number, queued: number): "ok" | "warn" | "danger" {
  const base = ratioTone(active, capacity);
  if (base === "danger") return "danger";
  if (queued > 0) return "warn";
  return base;
}

function jobStatusMeta(status: "idle" | "running" | "ok" | "error"): {
  label: string;
  tagType: "info" | "primary" | "success" | "danger";
} {
  if (status === "running") return { label: "运行中", tagType: "primary" };
  if (status === "ok") return { label: "正常", tagType: "success" };
  if (status === "error") return { label: "异常", tagType: "danger" };
  return { label: "待触发", tagType: "info" };
}

function lagTone(ms: number | null | undefined): "ok" | "warn" | "danger" {
  if (ms === null || ms === undefined) return "ok";
  if (ms >= 100) return "danger";
  if (ms >= 35) return "warn";
  return "ok";
}

function roleHealthClass(svc: ServiceRoleSummary): "ok" | "warn" | "idle" {
  if (svc.online_instances === 0) return "idle";
  if (svc.degraded_instances > 0) return "warn";
  return "ok";
}

function roleHeadlineMetric(svc: ServiceRoleSummary): string {
  if (svc.online_instances === 0) {
    return svc.offline_instances > 0 ? `近期离线 ${svc.offline_instances}` : "暂无在线上报";
  }
  if (svc.role === "web-api" && svc.aggregated.agent_turns) {
    const t = svc.aggregated.agent_turns;
    return `并发 ${t.active}/${t.capacity} · ${formatBytes(svc.aggregated.total_rss_bytes)}`;
  }
  if (svc.role === "data-mcp" && svc.aggregated.data_mcp) {
    const m = svc.aggregated.data_mcp;
    return `业务池 ${m.active_pools}/${m.max_active_pools} · 查询 ${m.active_queries}`;
  }
  if (svc.role === "worker" && svc.aggregated.worker) {
    const w = svc.aggregated.worker;
    return `活跃任务 ${w.active_tasks} · ${formatBytes(svc.aggregated.total_rss_bytes)}`;
  }
  if (svc.aggregated.db_pool && svc.aggregated.db_pool.capacity > 0) {
    const p = svc.aggregated.db_pool;
    return `DB 池 ${p.checked_out}/${p.capacity} · ${formatBytes(svc.aggregated.total_rss_bytes)}`;
  }
  return `内存 ${formatBytes(svc.aggregated.total_rss_bytes)}`;
}

function reasonLabel(reason: string): string {
  return REASON_LABELS[reason] ?? reason;
}

function selectRole(role: ServiceRole): void {
  hasManualSelection.value = true;
  selectedRole.value = role;
}

function isExpanded(instanceId: string): boolean {
  return expandedInstanceIds.value.includes(instanceId);
}

function toggleExpanded(instanceId: string): void {
  if (isExpanded(instanceId)) {
    expandedInstanceIds.value = expandedInstanceIds.value.filter((id) => id !== instanceId);
  } else {
    expandedInstanceIds.value = [...expandedInstanceIds.value, instanceId];
  }
}

function instanceStatusMeta(inst: RuntimeInstanceView): {
  label: string;
  tagType: "success" | "warning" | "danger" | "info";
  dotClass: string;
} {
  if (inst.status === "offline") {
    return { label: "已离线", tagType: "info", dotClass: "dot-offline" };
  }
  if (!inst.ready) {
    return { label: "降级", tagType: "warning", dotClass: "dot-warn" };
  }
  return { label: "就绪", tagType: "success", dotClass: "dot-ok" };
}

let pendingReload: { silent: boolean } | null = null;
let isUnmounted = false;

async function loadOverview(silent = false): Promise<void> {
  if (isUnmounted) return;
  if (inFlight) {
    if (!silent || !pendingReload) {
      pendingReload = { silent: pendingReload ? pendingReload.silent && silent : silent };
    }
    return;
  }
  inFlight = true;
  if (!silent) {
    loading.value = true;
  }
  try {
    const data = await getRuntimeMonitorOverview(includeOffline.value);
    if (isUnmounted) return;
    overview.value = data;
    errorMessage.value = "";
    lastUpdatedAt.value = formatTime(data.generated_at);

    if (!hasManualSelection.value && data.services.length > 0) {
      const current = data.services.find((s) => s.role === selectedRole.value);
      if (!current || current.online_instances === 0) {
        const preferred =
          data.services.find((s) => s.role === "web-api" && s.online_instances > 0) ??
          data.services.find((s) => s.online_instances > 0) ??
          data.services[0];
        if (preferred) {
          selectedRole.value = preferred.role;
        }
      }
    }
  } catch (err) {
    if (isUnmounted) return;
    const msg = err instanceof ApiError ? err.message : "加载运行状态监控失败";
    errorMessage.value = msg;
    if (!silent) {
      ui.pushNotice({ tone: "danger", title: msg });
    }
  } finally {
    inFlight = false;
    if (isUnmounted) {
      pendingReload = null;
      return;
    }
    loading.value = false;
    if (pendingReload) {
      const next = pendingReload;
      pendingReload = null;
      void loadOverview(next.silent);
    }
  }
}

function clearPollTimer(): void {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
}

function syncPollTimer(): void {
  clearPollTimer();
  if (isUnmounted || !autoRefresh.value || document.hidden) return;
  pollTimer = window.setInterval(() => {
    void loadOverview(true);
  }, POLL_INTERVAL_MS);
}

function handleVisibilityChange(): void {
  if (isUnmounted) return;
  if (document.hidden) {
    clearPollTimer();
  } else {
    if (autoRefresh.value) {
      void loadOverview(true);
    }
    syncPollTimer();
  }
}

watch(autoRefresh, () => {
  syncPollTimer();
});

watch(includeOffline, () => {
  void loadOverview(false);
});

onMounted(() => {
  void loadOverview(false);
  syncPollTimer();
  document.addEventListener("visibilitychange", handleVisibilityChange);
});

onBeforeUnmount(() => {
  isUnmounted = true;
  pendingReload = null;
  clearPollTimer();
  document.removeEventListener("visibilitychange", handleVisibilityChange);
});
</script>

<template>
  <div class="zz-flow-page runtime-monitor-page">
    <!-- Top Flat Header -->
    <header class="zz-sheet-header">
      <div class="zz-sheet-heading">
        <div class="monitor-title-row">
          <h2>运行状态监控</h2>
          <span v-if="overview" class="monitor-heartbeat-pill">
            <span class="pulse-dot" :class="{ paused: !autoRefresh }" />
            每 {{ overview.heartbeat_interval_seconds }}s 心跳 ·
            {{ overview.online_threshold_seconds }}s 离线判定
          </span>
        </div>
        <p>
          实时观测平台各服务角色的内存、事件循环、数据库连接池、阻塞线程池通道、对话并发与外呼连接水位。
        </p>
      </div>
      <div class="zz-sheet-actions">
        <span v-if="lastUpdatedAt" class="updated-stamp">更新于 {{ lastUpdatedAt }}</span>
        <div class="control-chip">
          <span class="control-chip-label">显示近期离线</span>
          <el-switch v-model="includeOffline" size="small" />
        </div>
        <div class="control-chip">
          <span class="control-chip-label">自动刷新 5s</span>
          <el-switch v-model="autoRefresh" size="small" />
        </div>
        <el-button :icon="Refresh" :loading="loading" @click="loadOverview(false)">刷新</el-button>
      </div>
    </header>

    <div class="zz-flow-body">
      <el-alert
        v-if="errorMessage"
        :title="errorMessage"
        type="error"
        show-icon
        :closable="false"
      />

      <!-- Cluster Summary Strip -->
      <section class="cluster-pulse-strip">
        <div class="pulse-stat">
          <span class="pulse-stat-label">在线 / 就绪实例</span>
          <div class="pulse-stat-value">
            <strong class="num-accent">{{ overview?.summary.online_instances ?? 0 }}</strong>
            <span class="num-slash">/</span>
            <span class="num-sub">就绪 {{ overview?.summary.ready_instances ?? 0 }}</span>
          </div>
        </div>
        <div class="pulse-divider" />
        <div class="pulse-stat">
          <span class="pulse-stat-label">降级 / 近期离线</span>
          <div class="pulse-stat-value">
            <strong :class="{ 'num-warn': (overview?.summary.degraded_instances ?? 0) > 0 }">
              {{ overview?.summary.degraded_instances ?? 0 }}
            </strong>
            <span class="num-slash">/</span>
            <span class="num-sub">{{ overview?.summary.offline_instances ?? 0 }}</span>
          </div>
        </div>
        <div class="pulse-divider" />
        <div class="pulse-stat">
          <span class="pulse-stat-label">活跃对话 / 排队</span>
          <div class="pulse-stat-value">
            <strong>{{ overview?.summary.total_active_turns ?? 0 }}</strong>
            <span class="num-slash">/</span>
            <span
              class="num-sub"
              :class="{ 'num-warn': (overview?.summary.total_queued_turns ?? 0) > 0 }"
            >
              排队 {{ overview?.summary.total_queued_turns ?? 0 }}
            </span>
          </div>
        </div>
        <div class="pulse-divider" />
        <div class="pulse-stat">
          <span class="pulse-stat-label">集群总内存 (RSS)</span>
          <div class="pulse-stat-value">
            <strong>{{ formatBytes(overview?.summary.total_rss_bytes ?? 0) }}</strong>
          </div>
        </div>
      </section>

      <!-- Service Role Selector Cards -->
      <section class="role-selector-grid">
        <button
          v-for="svc in services"
          :key="svc.role"
          type="button"
          class="role-card"
          :class="{
            active: activeService?.role === svc.role,
            'is-degraded': svc.degraded_instances > 0,
          }"
          @click="selectRole(svc.role)"
        >
          <div class="role-card-head">
            <div class="role-card-title">
              <span class="role-icon-box" :class="`tone-${roleHealthClass(svc)}`">
                <el-icon><component :is="roleIcon(svc.role)" /></el-icon>
              </span>
              <div class="role-name-stack">
                <strong>{{ svc.label }}</strong>
                <code class="role-code">{{ svc.role }}</code>
              </div>
            </div>
            <span class="role-status-pill" :class="`tone-${roleHealthClass(svc)}`">
              <span class="status-dot" />
              <template v-if="svc.online_instances === 0">未上报</template>
              <template v-else-if="svc.degraded_instances > 0">
                降级 {{ svc.degraded_instances }}
              </template>
              <template v-else>在线 {{ svc.online_instances }}</template>
            </span>
          </div>

          <div class="role-card-foot">
            <span class="role-headline">{{ roleHeadlineMetric(svc) }}</span>
            <span class="role-counts">
              就绪 {{ svc.ready_instances }}
              <template v-if="svc.offline_instances > 0">
                · 离线 {{ svc.offline_instances }}
              </template>
            </span>
          </div>
        </button>
      </section>

      <!-- Selected Role Detail Workspace -->
      <template v-if="activeService && activeAggregated">
        <!-- 1. Cluster Aggregated Watermarks -->
        <section class="monitor-surface">
          <header class="surface-head">
            <div class="surface-heading">
              <div class="surface-title-line">
                <h3>{{ activeService.label }} · 集群聚合水位</h3>
                <code class="mono-chip">{{ activeService.role }}</code>
                <template v-if="activeAggregated.snapshot_versions.length > 0">
                  <el-tooltip
                    :content="
                      hasSnapshotDrift
                        ? '不同在线实例当前加载的智能体快照版本不一致，等待热更新周期对齐'
                        : '当前所有在线实例生效中的智能体配置快照版本'
                    "
                    placement="top"
                  >
                    <span class="snapshot-chip" :class="{ 'is-drift': hasSnapshotDrift }">
                      <el-icon v-if="hasSnapshotDrift"><WarningFilled /></el-icon>
                      快照 {{ activeAggregated.snapshot_versions.join(" / ") }}
                    </span>
                  </el-tooltip>
                </template>
              </div>
              <p>{{ activeService.description }}</p>
            </div>
            <div class="surface-badges">
              <span class="count-badge ok">在线 {{ activeService.online_instances }}</span>
              <span class="count-badge">就绪 {{ activeService.ready_instances }}</span>
              <span v-if="activeService.degraded_instances > 0" class="count-badge warn">
                降级 {{ activeService.degraded_instances }}
              </span>
              <span v-if="activeService.offline_instances > 0" class="count-badge muted">
                离线 {{ activeService.offline_instances }}
              </span>
            </div>
          </header>

          <div v-if="activeService.online_instances === 0" class="surface-empty">
            <el-empty
              :description="`暂无在线的 ${activeService.label}（${activeService.role}）实例心跳上报`"
              :image-size="64"
            />
          </div>

          <div v-else class="surface-body">
            <!-- Primary KPI Watermark Cards -->
            <div class="watermark-grid">
              <!-- Process RSS -->
              <article class="wm-card">
                <div class="wm-card-head">
                  <span class="wm-title">
                    常驻内存 (RSS)
                    <el-tooltip :content="METRIC_HELP.rss" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="wm-tag">合计</span>
                </div>
                <div class="wm-primary">{{ formatBytes(activeAggregated.total_rss_bytes) }}</div>
                <div class="wm-sub">
                  跨 {{ activeService.online_instances }} 个在线实例汇总
                </div>
              </article>

              <!-- Event Loop Lag -->
              <article v-if="activeAggregated.max_event_loop_current_ms !== null" class="wm-card">
                <div class="wm-card-head">
                  <span class="wm-title">
                    事件循环延迟
                    <el-tooltip :content="METRIC_HELP.eventLoop" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span
                    class="wm-tag"
                    :class="`tone-${lagTone(activeAggregated.max_event_loop_current_ms)}`"
                  >
                    MAX
                  </span>
                </div>
                <div
                  class="wm-primary"
                  :class="`text-${lagTone(activeAggregated.max_event_loop_current_ms)}`"
                >
                  {{ formatMs(activeAggregated.max_event_loop_current_ms) }}
                </div>
                <div class="wm-sub">
                  历史峰值 {{ formatMs(activeAggregated.max_event_loop_max_ms) }}
                </div>
              </article>

              <!-- Platform DB Pool -->
              <article v-if="activeAggregated.db_pool" class="wm-card">
                <div class="wm-card-head">
                  <span class="wm-title">
                    平台数据库连接池
                    <el-tooltip :content="METRIC_HELP.dbPool" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="wm-tag">{{ activeAggregated.db_pool.pool_type }}</span>
                </div>
                <div class="wm-primary">
                  {{ activeAggregated.db_pool.checked_out }}
                  <span class="wm-cap">/ {{ activeAggregated.db_pool.capacity }}</span>
                </div>
                <div v-if="activeAggregated.db_pool.capacity > 0" class="wm-bar-track">
                  <div
                    class="wm-bar-fill"
                    :class="
                      `fill-${ratioTone(
                        activeAggregated.db_pool.checked_out,
                        activeAggregated.db_pool.capacity,
                      )}`
                    "
                    :style="{
                      width: `${ratioPercent(
                        activeAggregated.db_pool.checked_out,
                        activeAggregated.db_pool.capacity,
                      )}%`,
                    }"
                  />
                </div>
                <div class="wm-sub">
                  空闲 {{ activeAggregated.db_pool.checked_in }} · 溢出
                  {{ activeAggregated.db_pool.overflow }}
                </div>
              </article>

              <!-- Logging Async Queue -->
              <article v-if="activeAggregated.logging_queue" class="wm-card">
                <div class="wm-card-head">
                  <span class="wm-title">
                    日志异步队列
                    <el-tooltip
                      :content="METRIC_HELP.loggingQueue"
                      placement="top"
                      :show-after="150"
                    >
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span
                    class="wm-tag"
                    :class="
                      activeAggregated.logging_queue.listener_alive ? 'tone-ok' : 'tone-danger'
                    "
                  >
                    {{ activeAggregated.logging_queue.listener_alive ? "监听正常" : "监听异常" }}
                  </span>
                </div>
                <div class="wm-primary">
                  {{ activeAggregated.logging_queue.queued }}
                  <span class="wm-cap">/ {{ activeAggregated.logging_queue.capacity }}</span>
                </div>
                <div class="wm-bar-track">
                  <div
                    class="wm-bar-fill"
                    :class="
                      `fill-${ratioTone(
                        activeAggregated.logging_queue.queued,
                        activeAggregated.logging_queue.capacity,
                      )}`
                    "
                    :style="{
                      width: `${ratioPercent(
                        activeAggregated.logging_queue.queued,
                        activeAggregated.logging_queue.capacity,
                      )}%`,
                    }"
                  />
                </div>
                <div
                  class="wm-sub"
                  :class="{ 'text-danger': activeAggregated.logging_queue.dropped_total > 0 }"
                >
                  累计丢弃 {{ activeAggregated.logging_queue.dropped_total }}
                </div>
              </article>

              <!-- Agent Turns (web-api) -->
              <article v-if="activeAggregated.agent_turns" class="wm-card wm-card--highlight">
                <div class="wm-card-head">
                  <span class="wm-title">
                    对话执行并发
                    <el-tooltip
                      :content="METRIC_HELP.agentTurns"
                      placement="top"
                      :show-after="150"
                    >
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span
                    class="wm-tag"
                    :class="
                      `tone-${ratioTone(
                        activeAggregated.agent_turns.active,
                        activeAggregated.agent_turns.capacity,
                      )}`
                    "
                  >
                    {{
                      ratioPercent(
                        activeAggregated.agent_turns.active,
                        activeAggregated.agent_turns.capacity,
                      )
                    }}%
                  </span>
                </div>
                <div class="wm-primary">
                  {{ activeAggregated.agent_turns.active }}
                  <span class="wm-cap">/ {{ activeAggregated.agent_turns.capacity }}</span>
                </div>
                <div class="wm-bar-track">
                  <div
                    class="wm-bar-fill"
                    :class="
                      `fill-${ratioTone(
                        activeAggregated.agent_turns.active,
                        activeAggregated.agent_turns.capacity,
                      )}`
                    "
                    :style="{
                      width: `${ratioPercent(
                        activeAggregated.agent_turns.active,
                        activeAggregated.agent_turns.capacity,
                      )}%`,
                    }"
                  />
                </div>
                <div class="wm-sub">
                  排队 {{ activeAggregated.agent_turns.queued }}/{{
                    activeAggregated.agent_turns.queue_capacity
                  }}
                  · 接纳 {{ activeAggregated.agent_turns.admitted_total }} · 拒绝
                  <span
                    :class="{ 'text-danger': activeAggregated.agent_turns.rejected_total > 0 }"
                  >
                    {{ activeAggregated.agent_turns.rejected_total }}
                  </span>
                </div>
              </article>

              <!-- Data MCP Pools -->
              <article v-if="activeAggregated.data_mcp" class="wm-card wm-card--highlight">
                <div class="wm-card-head">
                  <span class="wm-title">
                    业务数据源池
                    <el-tooltip :content="METRIC_HELP.dataMcp" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="wm-tag">
                    活跃查询 {{ activeAggregated.data_mcp.active_queries }}
                  </span>
                </div>
                <div class="wm-primary">
                  {{ activeAggregated.data_mcp.active_pools }}
                  <span class="wm-cap">/ {{ activeAggregated.data_mcp.max_active_pools }} 池</span>
                </div>
                <div class="wm-bar-track">
                  <div
                    class="wm-bar-fill"
                    :class="
                      `fill-${ratioTone(
                        activeAggregated.data_mcp.used_pool_capacity,
                        activeAggregated.data_mcp.max_pool_capacity,
                      )}`
                    "
                    :style="{
                      width: `${ratioPercent(
                        activeAggregated.data_mcp.used_pool_capacity,
                        activeAggregated.data_mcp.max_pool_capacity,
                      )}%`,
                    }"
                  />
                </div>
                <div class="wm-sub">
                  连接配额 {{ activeAggregated.data_mcp.used_pool_capacity }} /
                  {{ activeAggregated.data_mcp.max_pool_capacity }}
                </div>
                <div
                  v-if="activeAggregated.data_mcp.pools.length > 0"
                  class="mcp-pool-pills"
                >
                  <span
                    v-for="pool in activeAggregated.data_mcp.pools"
                    :key="pool.source_id"
                    class="mcp-pool-pill"
                    :class="{ draining: pool.draining }"
                  >
                    {{ pool.source_id }} · {{ pool.active }}/{{ pool.capacity }}
                    <template v-if="pool.draining">(排空中)</template>
                  </span>
                </div>
              </article>

              <!-- Worker Metrics -->
              <article v-if="activeAggregated.worker" class="wm-card wm-card--highlight">
                <div class="wm-card-head">
                  <span class="wm-title">
                    后台任务消费
                    <el-tooltip :content="METRIC_HELP.worker" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="wm-tag">
                    消费者 {{ activeAggregated.worker.connected_consumers }}/{{
                      activeAggregated.worker.consumer_instances
                    }}
                  </span>
                </div>
                <div class="wm-primary">
                  {{ activeAggregated.worker.active_tasks }}
                  <span class="wm-cap">活跃任务</span>
                </div>
                <div class="wm-sub">
                  已处理 {{ activeAggregated.worker.handled_total }} · 失败
                  {{ activeAggregated.worker.failed_total }} · 死信
                  {{ activeAggregated.worker.dead_letter_total }}
                </div>
              </article>
            </div>

            <!-- Secondary Resource Budgets / HTTP IO / Outbound HTTP Pools -->
            <div v-if="hasExtendedTelemetry" class="extended-grid">
              <!-- Memory Budgets -->
              <div v-if="activeMemoryBudgetEntries.length > 0" class="sub-panel">
                <div class="sub-panel-head">
                  <span class="sub-panel-title">
                    内存预算水位
                    <el-tooltip
                      :content="METRIC_HELP.memoryBudgets"
                      placement="top"
                      :show-after="150"
                    >
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="sub-panel-count">{{ activeMemoryBudgetEntries.length }} 项</span>
                </div>
                <div class="budget-list">
                  <div
                    v-for="[key, budget] in activeMemoryBudgetEntries"
                    :key="key"
                    class="budget-row"
                  >
                    <div class="budget-row-top">
                      <span class="budget-name">{{ BUDGET_LABELS[key] ?? key }}</span>
                      <span class="budget-val">
                        {{ formatBytes(budget.used_bytes) }} /
                        {{ formatBytes(budget.capacity_bytes) }}
                      </span>
                    </div>
                    <div class="wm-bar-track">
                      <div
                        class="wm-bar-fill"
                        :class="`fill-${ratioTone(budget.used_bytes, budget.capacity_bytes)}`"
                        :style="{
                          width: `${ratioPercent(budget.used_bytes, budget.capacity_bytes)}%`,
                        }"
                      />
                    </div>
                  </div>
                </div>
              </div>

              <!-- HTTP I/O Admission -->
              <div v-if="activeHttpIoEntries.length > 0" class="sub-panel">
                <div class="sub-panel-head">
                  <span class="sub-panel-title">
                    HTTP I/O 并发限流
                    <el-tooltip :content="METRIC_HELP.httpIo" placement="top" :show-after="150">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="sub-panel-count">{{ activeHttpIoEntries.length }} 项</span>
                </div>
                <div class="io-list">
                  <div v-for="[key, io] in activeHttpIoEntries" :key="key" class="io-row">
                    <div class="io-row-main">
                      <span class="io-name">{{ HTTP_IO_LABELS[key] ?? key }}</span>
                      <strong class="io-ratio">{{ io.active }} / {{ io.capacity }}</strong>
                    </div>
                    <div class="wm-bar-track">
                      <div
                        class="wm-bar-fill"
                        :class="`fill-${ratioTone(io.active, io.capacity)}`"
                        :style="{ width: `${ratioPercent(io.active, io.capacity)}%` }"
                      />
                    </div>
                    <div class="io-row-meta">
                      <span>排队 {{ io.queued }}/{{ io.queue_capacity }}</span>
                      <span>接纳 {{ io.admitted_total }}</span>
                      <span :class="{ 'text-danger': io.rejected_total > 0 }">
                        拒绝 {{ io.rejected_total }}
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              <!-- Outbound HTTP Pools -->
              <div v-if="activeOutboundPoolEntries.length > 0" class="sub-panel">
                <div class="sub-panel-head">
                  <span class="sub-panel-title">
                    外呼 HTTP 连接池
                    <el-tooltip
                      :content="METRIC_HELP.outboundPools"
                      placement="top"
                      :show-after="150"
                    >
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                  <span class="sub-panel-count">{{ activeOutboundPoolEntries.length }} 个</span>
                </div>
                <div class="io-list">
                  <div
                    v-for="[key, pool] in activeOutboundPoolEntries"
                    :key="key"
                    class="io-row"
                  >
                    <div class="io-row-main">
                      <span class="io-name">{{ OUTBOUND_POOL_LABELS[key] ?? key }}</span>
                      <strong class="io-ratio">{{ pool.active }} / {{ pool.capacity }}</strong>
                    </div>
                    <div class="wm-bar-track">
                      <div
                        class="wm-bar-fill"
                        :class="`fill-${outboundPoolTone(pool.active, pool.capacity, pool.queued)}`"
                        :style="{ width: `${ratioPercent(pool.active, pool.capacity)}%` }"
                      />
                    </div>
                    <div class="io-row-meta">
                      <span>空闲保活 {{ pool.idle }}/{{ pool.keepalive_capacity }}</span>
                      <span :class="{ 'text-warn': pool.queued > 0 }">
                        等待 {{ pool.queued }}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- 2. Blocking Thread-Pool Lanes Table -->
        <section v-if="activeLaneRows.length > 0" class="monitor-surface">
          <header class="surface-head">
            <div class="surface-heading">
              <div class="surface-title-line">
                <h3>
                  阻塞线程池通道
                  <el-tooltip :content="METRIC_HELP.lanes" placement="top" :show-after="150">
                    <el-icon class="help-icon"><QuestionFilled /></el-icon>
                  </el-tooltip>
                </h3>
                <span class="sub-panel-count">集群聚合视图</span>
              </div>
              <p>将同步 CPU、外部 SDK 与文件系统阻塞操作隔离到独立有界线程池，保护事件循环。</p>
            </div>
          </header>

          <div class="flush-table-wrap">
            <el-table :data="activeLaneRows" class="monitor-lane-table">
              <el-table-column label="通道" min-width="200">
                <template #default="{ row }">
                  <div class="lane-name-cell">
                    <strong>{{ row.label }}</strong>
                    <span>{{ row.hint }}</span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column width="160">
                <template #header>
                  <span class="th-help">
                    运行 / 容量
                    <el-tooltip :content="METRIC_HELP.laneRunning" placement="top">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <template #default="{ row }">
                  <div class="cell-progress-stack">
                    <span class="mono-num">
                      {{ row.metrics.running }} / {{ row.metrics.capacity }}
                    </span>
                    <div class="mini-bar-track">
                      <div
                        class="wm-bar-fill"
                        :class="`fill-${ratioTone(row.metrics.running, row.metrics.capacity)}`"
                        :style="{
                          width: `${ratioPercent(row.metrics.running, row.metrics.capacity)}%`,
                        }"
                      />
                    </div>
                  </div>
                </template>
              </el-table-column>

              <el-table-column width="135">
                <template #header>
                  <span class="th-help">
                    排队 / 上限
                    <el-tooltip :content="METRIC_HELP.laneQueued" placement="top">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <template #default="{ row }">
                  <span
                    class="mono-num"
                    :class="{ 'text-warn': row.metrics.queued > 0 }"
                  >
                    {{ row.metrics.queued }} / {{ row.metrics.queue_capacity }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="165">
                <template #header>
                  <span class="th-help">
                    拒绝 / 超时 / 失败
                    <el-tooltip :content="METRIC_HELP.laneErrors" placement="top">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <template #default="{ row }">
                  <span
                    class="mono-num"
                    :class="{
                      'text-danger':
                        row.metrics.rejected_total +
                          row.metrics.admission_timeout_total +
                          row.metrics.failed_total >
                        0,
                    }"
                  >
                    {{ row.metrics.rejected_total }} / {{ row.metrics.admission_timeout_total }} /
                    {{ row.metrics.failed_total }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="185">
                <template #header>
                  <span class="th-help">
                    最慢在途 / 历史最大
                    <el-tooltip :content="METRIC_HELP.laneDuration" placement="top">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <template #default="{ row }">
                  <span class="mono-num">
                    {{ formatSeconds(row.metrics.oldest_running_seconds) }} /
                    {{ formatSeconds(row.metrics.max_execution_seconds) }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="145">
                <template #header>
                  <span class="th-help">
                    持续饱和 MAX
                    <el-tooltip :content="METRIC_HELP.laneSaturated" placement="top">
                      <el-icon class="help-icon"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </span>
                </template>
                <template #default="{ row }">
                  <el-tag
                    v-if="row.metrics.saturated_seconds > 0"
                    type="danger"
                    effect="light"
                    size="small"
                  >
                    {{ formatSeconds(row.metrics.saturated_seconds) }}
                  </el-tag>
                  <span v-else class="mono-muted">0s</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </section>

        <!-- 2b. Data MCP Business Pools Table -->
        <section
          v-if="activeAggregated.data_mcp && activeAggregated.data_mcp.pools.length > 0"
          class="monitor-surface"
        >
          <header class="surface-head">
            <div class="surface-heading">
              <div class="surface-title-line">
                <h3>业务数据源连接池明细</h3>
                <span class="sub-panel-count">
                  {{ activeAggregated.data_mcp.pools.length }} 个活跃数据源
                </span>
              </div>
              <p>按数据源聚合展示只读业务数据库连接池的当前租借查询数、池容量与排空状态。</p>
            </div>
          </header>

          <div class="flush-table-wrap">
            <el-table :data="activeAggregated.data_mcp.pools" class="monitor-lane-table">
              <el-table-column prop="source_id" label="数据源 ID" min-width="220">
                <template #default="{ row }">
                  <code class="mono-chip">{{ row.source_id }}</code>
                </template>
              </el-table-column>
              <el-table-column prop="revision" label="配置版本" width="110">
                <template #default="{ row }">
                  <span class="mono-num">rev {{ row.revision }}</span>
                </template>
              </el-table-column>
              <el-table-column label="活跃查询 / 池容量" width="180">
                <template #default="{ row }">
                  <div class="cell-progress-stack">
                    <span class="mono-num">{{ row.active }} / {{ row.capacity }}</span>
                    <div class="mini-bar-track">
                      <div
                        class="wm-bar-fill"
                        :class="`fill-${ratioTone(row.active, row.capacity)}`"
                        :style="{ width: `${ratioPercent(row.active, row.capacity)}%` }"
                      />
                    </div>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="池状态" width="120">
                <template #default="{ row }">
                  <el-tag
                    :type="row.draining ? 'warning' : 'success'"
                    effect="light"
                    size="small"
                  >
                    {{ row.draining ? "排空中" : "正常" }}
                  </el-tag>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </section>

        <!-- 2c. Worker Scheduled Jobs Table -->
        <section
          v-if="activeAggregated.worker && activeAggregated.worker.scheduled_jobs.length > 0"
          class="monitor-surface"
        >
          <header class="surface-head">
            <div class="surface-heading">
              <div class="surface-title-line">
                <h3>定时调度任务状态</h3>
                <span class="sub-panel-count">
                  {{ activeAggregated.worker.scheduled_jobs.length }} 项 Celery Beat 任务
                </span>
              </div>
              <p>实时追踪 Worker 进程执行的周期性维护任务与最近一次运行状态。</p>
            </div>
          </header>

          <div class="flush-table-wrap">
            <el-table :data="activeAggregated.worker.scheduled_jobs" class="monitor-lane-table">
              <el-table-column label="任务标识" min-width="220">
                <template #default="{ row }">
                  <div class="lane-name-cell">
                    <strong>{{ row.job_id }}</strong>
                    <span>{{ row.task_name }}</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="调度周期" width="120">
                <template #default="{ row }">
                  <span class="mono-num">
                    {{ row.interval_seconds ? formatSeconds(row.interval_seconds) : "—" }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="最近状态" width="115">
                <template #default="{ row }">
                  <el-tag :type="jobStatusMeta(row.last_status).tagType" effect="light" size="small">
                    {{ jobStatusMeta(row.last_status).label }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="累计执行 / 失败" width="150">
                <template #default="{ row }">
                  <span class="mono-num" :class="{ 'text-danger': row.failure_count > 0 }">
                    {{ row.run_count }} / {{ row.failure_count }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="最近执行时间" min-width="175">
                <template #default="{ row }">
                  <span class="mono-muted">{{ formatDateTime(row.last_run_at) }}</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </section>

        <!-- 3. Per-Instance Real-Time Cards -->
        <section class="monitor-surface">
          <header class="surface-head">
            <div class="surface-heading">
              <div class="surface-title-line">
                <h3>实例实时明细</h3>
                <span class="sub-panel-count">
                  展示 {{ activeService.instances.length }} 个实例
                </span>
              </div>
              <p>点击任意实例右侧按钮展开单节点完整资源预算、外呼连接池与线程池明细。</p>
            </div>
          </header>

          <div v-if="activeService.instances.length === 0" class="surface-empty">
            <el-empty
              :description="
                includeOffline
                  ? '暂无任何运行实例记录'
                  : '暂无在线实例（可开启右上角「显示近期离线」查看 5 分钟内离线节点）'
              "
              :image-size="64"
            />
          </div>

          <div v-else class="instance-list">
            <article
              v-for="inst in activeService.instances"
              :key="inst.instance_id"
              class="instance-card"
              :class="{
                'is-offline': inst.status === 'offline',
                'is-degraded': inst.status === 'online' && !inst.ready,
              }"
            >
              <div class="instance-top">
                <div class="instance-identity">
                  <span class="status-dot" :class="instanceStatusMeta(inst).dotClass" />
                  <strong class="instance-host">{{ inst.hostname }}</strong>
                  <code class="pid-pill">PID {{ inst.pid }}</code>
                  <el-tag
                    :type="instanceStatusMeta(inst).tagType"
                    effect="light"
                    size="small"
                  >
                    {{ instanceStatusMeta(inst).label }}
                  </el-tag>
                  <code v-if="inst.agent_snapshot_version" class="mono-chip">
                    快照 {{ inst.agent_snapshot_version }}
                  </code>
                </div>

                <div class="instance-meta-right">
                  <span class="meta-item">运行 {{ formatUptime(inst.metrics.process.uptime_seconds) }}</span>
                  <span class="meta-dot">·</span>
                  <span class="meta-item">{{ inst.age_seconds.toFixed(1) }}s 前上报</span>
                  <button
                    type="button"
                    class="expand-btn"
                    @click="toggleExpanded(inst.instance_id)"
                  >
                    <el-icon>
                      <ArrowDown v-if="isExpanded(inst.instance_id)" />
                      <ArrowRight v-else />
                    </el-icon>
                    <span>{{ isExpanded(inst.instance_id) ? "收起详情" : "展开详情" }}</span>
                  </button>
                </div>
              </div>

              <!-- Readiness Reasons Warning -->
              <div v-if="inst.readiness_reasons.length > 0" class="instance-reasons">
                <el-icon><WarningFilled /></el-icon>
                <span>
                  异常原因：{{ inst.readiness_reasons.map(reasonLabel).join("；") }}
                </span>
              </div>

              <!-- Compact Live Telemetry Strip -->
              <div class="instance-chips">
                <div class="metric-chip">
                  <span>内存 RSS</span>
                  <strong>{{ formatBytes(inst.metrics.process.rss_bytes) }}</strong>
                </div>
                <div v-if="inst.metrics.process.open_fds !== null" class="metric-chip">
                  <span>打开 FD</span>
                  <strong>{{ inst.metrics.process.open_fds }}</strong>
                </div>
                <div v-if="inst.metrics.event_loop" class="metric-chip">
                  <span>事件循环</span>
                  <strong :class="`text-${lagTone(inst.metrics.event_loop.current_ms)}`">
                    {{ formatMs(inst.metrics.event_loop.current_ms) }}
                    <em>(峰值 {{ formatMs(inst.metrics.event_loop.max_ms) }})</em>
                  </strong>
                </div>
                <div v-if="inst.metrics.db_pool" class="metric-chip">
                  <span>DB 连接池</span>
                  <strong>
                    {{ inst.metrics.db_pool.checked_out }}/{{ inst.metrics.db_pool.capacity }}
                    <em>(空闲 {{ inst.metrics.db_pool.checked_in }})</em>
                  </strong>
                </div>
                <div v-if="inst.metrics.logging_queue" class="metric-chip">
                  <span>日志队列</span>
                  <strong
                    :class="{ 'text-danger': inst.metrics.logging_queue.dropped_total > 0 }"
                  >
                    {{ inst.metrics.logging_queue.queued }}/{{ inst.metrics.logging_queue.capacity }}
                    <em v-if="inst.metrics.logging_queue.dropped_total > 0">
                      (丢弃 {{ inst.metrics.logging_queue.dropped_total }})
                    </em>
                  </strong>
                </div>
                <div v-if="inst.metrics.agent_turns" class="metric-chip metric-chip--accent">
                  <span>对话并发</span>
                  <strong>
                    {{ inst.metrics.agent_turns.active }}/{{ inst.metrics.agent_turns.capacity }}
                    <em>(排队 {{ inst.metrics.agent_turns.queued }})</em>
                  </strong>
                </div>
                <div v-if="inst.metrics.outbound_http_pools?.llm_provider" class="metric-chip">
                  <span>LLM 连接</span>
                  <strong>
                    {{ inst.metrics.outbound_http_pools.llm_provider.active }}/{{
                      inst.metrics.outbound_http_pools.llm_provider.capacity
                    }}
                  </strong>
                </div>
                <div v-if="inst.metrics.outbound_http_pools?.mcp_remote" class="metric-chip">
                  <span>MCP 连接</span>
                  <strong>
                    {{ inst.metrics.outbound_http_pools.mcp_remote.active }}/{{
                      inst.metrics.outbound_http_pools.mcp_remote.capacity
                    }}
                  </strong>
                </div>
                <div v-if="inst.metrics.worker" class="metric-chip metric-chip--accent">
                  <span>Worker 并发</span>
                  <strong>
                    {{ inst.metrics.worker.active_tasks }}/{{
                      inst.metrics.worker.consumer_instances
                    }}
                    <em>(完成 {{ inst.metrics.worker.handled_total }})</em>
                  </strong>
                </div>
                <div v-if="inst.metrics.data_mcp" class="metric-chip metric-chip--accent">
                  <span>业务库池</span>
                  <strong>
                    {{ inst.metrics.data_mcp.active_pools }}/{{
                      inst.metrics.data_mcp.max_active_pools
                    }}
                    <em>(查询 {{ inst.metrics.data_mcp.active_queries }})</em>
                  </strong>
                </div>
              </div>

              <!-- Expanded Inline Diagnostics (Zero Drawers) -->
              <div v-if="isExpanded(inst.instance_id)" class="instance-expanded">
                <div class="expanded-meta-bar">
                  <span>
                    实例 ID：<code>{{ inst.instance_id }}</code>
                  </span>
                  <span>启动时间：{{ formatDateTime(inst.started_at) }}</span>
                  <span>最近心跳：{{ formatDateTime(inst.reported_at) }}</span>
                </div>

                <!-- Per-Instance Budgets / IO / Outbound Pools -->
                <div
                  v-if="
                    Object.keys(inst.metrics.memory_budgets).length > 0 ||
                    Object.keys(inst.metrics.http_io).length > 0 ||
                    Object.keys(inst.metrics.outbound_http_pools).length > 0
                  "
                  class="expanded-sub-grid"
                >
                  <div
                    v-if="Object.keys(inst.metrics.memory_budgets).length > 0"
                    class="expanded-box"
                  >
                    <h4>内存预算</h4>
                    <div
                      v-for="[k, b] in Object.entries(inst.metrics.memory_budgets)"
                      :key="k"
                      class="kv-line"
                    >
                      <span>{{ BUDGET_LABELS[k] ?? k }}</span>
                      <strong>
                        {{ formatBytes(b.used_bytes) }} / {{ formatBytes(b.capacity_bytes) }}
                      </strong>
                    </div>
                  </div>

                  <div v-if="Object.keys(inst.metrics.http_io).length > 0" class="expanded-box">
                    <h4>HTTP I/O 准入</h4>
                    <div
                      v-for="[k, io] in Object.entries(inst.metrics.http_io)"
                      :key="k"
                      class="kv-line"
                    >
                      <span>{{ HTTP_IO_LABELS[k] ?? k }}</span>
                      <strong>
                        {{ io.active }}/{{ io.capacity }} · 排队 {{ io.queued }} · 拒绝
                        {{ io.rejected_total }}
                      </strong>
                    </div>
                  </div>

                  <div
                    v-if="Object.keys(inst.metrics.outbound_http_pools).length > 0"
                    class="expanded-box"
                  >
                    <h4>外呼 HTTP 连接池</h4>
                    <div
                      v-for="[k, p] in Object.entries(inst.metrics.outbound_http_pools)"
                      :key="k"
                      class="kv-line"
                    >
                      <span>{{ OUTBOUND_POOL_LABELS[k] ?? k }}</span>
                      <strong>
                        活跃 {{ p.active }}/{{ p.capacity }} · 空闲 {{ p.idle }} · 等待
                        {{ p.queued }}
                      </strong>
                    </div>
                  </div>
                </div>

                <!-- Per-Instance Blocking Lanes -->
                <div
                  v-if="Object.keys(inst.metrics.blocking_lanes).length > 0"
                  class="expanded-lanes"
                >
                  <h4>单实例线程池通道</h4>
                  <el-table
                    :data="buildLaneRows(inst.metrics.blocking_lanes)"
                    size="small"
                    class="monitor-lane-table"
                  >
                    <el-table-column prop="label" label="通道" min-width="140" />
                    <el-table-column label="运行 / 容量" width="110">
                      <template #default="{ row }">
                        {{ row.metrics.running }} / {{ row.metrics.capacity }}
                      </template>
                    </el-table-column>
                    <el-table-column label="排队 / 上限" width="110">
                      <template #default="{ row }">
                        {{ row.metrics.queued }} / {{ row.metrics.queue_capacity }}
                      </template>
                    </el-table-column>
                    <el-table-column label="拒绝 / 超时 / 失败" width="145">
                      <template #default="{ row }">
                        {{ row.metrics.rejected_total }} /
                        {{ row.metrics.admission_timeout_total }} / {{ row.metrics.failed_total }}
                      </template>
                    </el-table-column>
                    <el-table-column label="最慢在途 / 历史最大" width="165">
                      <template #default="{ row }">
                        {{ formatSeconds(row.metrics.oldest_running_seconds) }} /
                        {{ formatSeconds(row.metrics.max_execution_seconds) }}
                      </template>
                    </el-table-column>
                    <el-table-column label="持续饱和" width="100">
                      <template #default="{ row }">
                        {{ formatSeconds(row.metrics.saturated_seconds) }}
                      </template>
                    </el-table-column>
                  </el-table>
                </div>
              </div>
            </article>
          </div>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* Header Accents */
.monitor-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.monitor-heartbeat-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--bg-muted);
  border: 1px solid var(--border-weak);
  font-size: 11.5px;
  font-weight: 560;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.pulse-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #10b981;
  box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.18);
}

.pulse-dot.paused {
  background: #94a3b8;
  box-shadow: none;
}

.updated-stamp {
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.control-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--border-weak);
  background: #ffffff;
}

.control-chip-label {
  font-size: 12px;
  font-weight: 540;
  color: var(--text-secondary);
}

/* Cluster Summary Strip */
.cluster-pulse-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 22px;
  border-radius: 12px;
  border: 1px solid var(--border-weak);
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
}

.pulse-stat {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.pulse-stat-label {
  font-size: 12px;
  font-weight: 540;
  color: var(--text-tertiary);
}

.pulse-stat-value {
  display: flex;
  align-items: baseline;
  gap: 5px;
  font-variant-numeric: tabular-nums;
}

.pulse-stat-value strong {
  font-size: 20px;
  font-weight: 720;
  color: var(--text-primary);
  line-height: 1.2;
}

.pulse-stat-value .num-accent {
  color: var(--accent);
}

.pulse-stat-value .num-warn {
  color: #d97706;
}

.pulse-stat-value .num-slash {
  color: #cbd5e1;
  font-size: 14px;
}

.pulse-stat-value .num-sub {
  font-size: 12.5px;
  font-weight: 560;
  color: var(--text-secondary);
}

.pulse-divider {
  width: 1px;
  height: 32px;
  background: #eef1f7;
  flex: 0 0 auto;
}

/* Service Role Selector Grid */
.role-selector-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.role-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px;
  border-radius: 12px;
  border: 1px solid var(--border-weak);
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
  text-align: left;
  cursor: pointer;
  transition:
    border-color 140ms ease,
    box-shadow 140ms ease,
    background-color 140ms ease,
    transform 140ms ease;
}

.role-card:hover {
  border-color: #c7d2fe;
  transform: translateY(-1px);
}

.role-card.active {
  border-color: var(--accent);
  background: linear-gradient(180deg, #f8f9ff 0%, #ffffff 70%);
  box-shadow: 0 0 0 3px rgba(79, 91, 213, 0.1), 0 4px 12px rgba(79, 91, 213, 0.07);
}

.role-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.role-card-title {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.role-icon-box {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 16px;
  flex: 0 0 auto;
  background: var(--bg-muted);
  color: var(--text-secondary);
}

.role-card.active .role-icon-box {
  background: var(--accent-soft);
  color: var(--accent);
}

.role-icon-box.tone-ok {
  background: #eef2ff;
  color: var(--accent);
}

.role-icon-box.tone-warn {
  background: #fffbeb;
  color: #d97706;
}

.role-name-stack {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.role-name-stack strong {
  font-size: 13.5px;
  font-weight: 680;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.role-code {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-tertiary);
}

.role-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.role-status-pill.tone-ok {
  background: #ecfdf5;
  color: #047857;
}

.role-status-pill.tone-ok .status-dot {
  background: #10b981;
}

.role-status-pill.tone-warn {
  background: #fffbeb;
  color: #b45309;
}

.role-status-pill.tone-warn .status-dot {
  background: #f59e0b;
}

.role-status-pill.tone-idle {
  background: #f1f5f9;
  color: #64748b;
}

.role-status-pill.tone-idle .status-dot {
  background: #94a3b8;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: 0 0 auto;
}

.status-dot.dot-ok {
  background: #10b981;
}

.status-dot.dot-warn {
  background: #f59e0b;
}

.status-dot.dot-offline {
  background: #94a3b8;
}

.role-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid #f1f4f9;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.role-headline {
  color: var(--text-secondary);
  font-weight: 560;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.role-counts {
  color: var(--text-tertiary);
  white-space: nowrap;
}

/* Main White Surfaces */
.monitor-surface {
  border-radius: 12px;
  border: 1px solid var(--border-weak);
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
  overflow: hidden;
}

.surface-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 20px;
  border-bottom: 1px solid #eef1f7;
}

.surface-heading h3 {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-primary);
}

.surface-heading p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-tertiary);
}

.surface-title-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mono-chip {
  padding: 1px 7px;
  border-radius: 6px;
  background: var(--bg-muted);
  border: 1px solid var(--border-weak);
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
}

.snapshot-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 600;
}

.snapshot-chip.is-drift {
  background: #fffbeb;
  color: #b45309;
  border: 1px solid #fde68a;
}

.surface-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.count-badge {
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: #f3f5fa;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.count-badge.ok {
  background: #ecfdf5;
  color: #047857;
}

.count-badge.warn {
  background: #fffbeb;
  color: #b45309;
}

.count-badge.muted {
  background: #f1f5f9;
  color: #64748b;
}

.surface-empty {
  padding: 28px 20px;
}

.surface-body {
  padding: 18px 20px 20px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* Watermark Cards Grid */
.watermark-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(225px, 1fr));
  gap: 12px;
}

.wm-card {
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid #ebeff6;
  background: #fafbfe;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.wm-card--highlight {
  border-color: #dce2f9;
  background: linear-gradient(180deg, #f6f8ff 0%, #ffffff 100%);
}

.wm-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wm-title {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.help-icon {
  font-size: 13px;
  color: #94a3b8;
  cursor: help;
}

.help-icon:hover {
  color: var(--accent);
}

.wm-tag {
  padding: 1px 6px;
  border-radius: 5px;
  background: #eef2f8;
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.wm-tag.tone-ok {
  background: #ecfdf5;
  color: #047857;
}

.wm-tag.tone-warn {
  background: #fffbeb;
  color: #b45309;
}

.wm-tag.tone-danger {
  background: #fef2f2;
  color: #b91c1c;
}

.wm-primary {
  font-size: 21px;
  font-weight: 740;
  line-height: 1.2;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.wm-cap {
  font-size: 13px;
  font-weight: 560;
  color: var(--text-tertiary);
}

.wm-bar-track,
.mini-bar-track {
  width: 100%;
  height: 5px;
  border-radius: 999px;
  background: #e9eef7;
  overflow: hidden;
}

.wm-bar-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 220ms ease;
}

.fill-ok {
  background: var(--accent);
}

.fill-warn {
  background: #f59e0b;
}

.fill-danger {
  background: #ef4444;
}

.wm-sub {
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.text-ok {
  color: var(--text-primary);
}

.text-warn {
  color: #d97706 !important;
}

.text-danger {
  color: #dc2626 !important;
}

.mcp-pool-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 2px;
}

.mcp-pool-pill {
  padding: 2px 7px;
  border-radius: 5px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  font-size: 11px;
  font-family: var(--font-mono);
  color: var(--text-secondary);
}

.mcp-pool-pill.draining {
  border-color: #fde68a;
  background: #fffbeb;
  color: #b45309;
}

/* Extended Telemetry Sub-Panels */
.extended-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 14px;
}

.sub-panel {
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid #ebeff6;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sub-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sub-panel-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  font-weight: 660;
  color: var(--text-primary);
}

.sub-panel-count {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.budget-list,
.io-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.budget-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.budget-row-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.budget-name {
  color: var(--text-secondary);
  font-weight: 540;
}

.budget-val {
  color: var(--text-primary);
  font-weight: 600;
}

.io-row {
  padding: 9px 11px;
  border-radius: 8px;
  background: #f8fafd;
  border: 1px solid #eef1f7;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-variant-numeric: tabular-nums;
}

.io-row-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12.5px;
}

.io-name {
  color: var(--text-primary);
  font-weight: 600;
}

.io-ratio {
  color: var(--accent);
  font-family: var(--font-mono);
}

.io-row-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--text-tertiary);
}

/* Flush Table Inside 12px Card */
.flush-table-wrap {
  width: 100%;
  overflow-x: auto;
}

.monitor-lane-table {
  width: 100%;
  --el-table-border-color: #eef1f7;
  --el-table-header-bg-color: #f8fafc;
}

.th-help {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.lane-name-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.lane-name-cell strong {
  font-size: 13px;
  font-weight: 640;
  color: var(--text-primary);
}

.lane-name-cell span {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.cell-progress-stack {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-width: 116px;
}

.mono-num {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 560;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.mono-muted {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-tertiary);
}

/* Per-Instance List */
.instance-list {
  padding: 16px 20px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.instance-card {
  border-radius: 10px;
  border: 1px solid #e6ebf4;
  background: #ffffff;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition: border-color 140ms ease;
}

.instance-card:hover {
  border-color: #cfd8ec;
}

.instance-card.is-degraded {
  border-color: #fcd34d;
  background: #fffdf7;
}

.instance-card.is-offline {
  opacity: 0.76;
  background: #fafbfd;
}

.instance-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.instance-identity {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.instance-host {
  font-size: 13.5px;
  font-weight: 680;
  color: var(--text-primary);
}

.pid-pill {
  padding: 1px 6px;
  border-radius: 5px;
  background: #f1f5f9;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
}

.instance-meta-right {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.meta-dot {
  color: #cbd5e1;
}

.expand-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: 7px;
  border: 1px solid var(--border-weak);
  background: #ffffff;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 560;
  cursor: pointer;
  transition:
    background-color 120ms ease,
    color 120ms ease,
    border-color 120ms ease;
}

.expand-btn:hover {
  border-color: #c7d2fe;
  background: var(--accent-soft);
  color: var(--accent);
}

.instance-reasons {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #b45309;
  font-size: 12px;
  font-weight: 540;
}

.instance-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.metric-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 7px;
  background: #f7f9fc;
  border: 1px solid #edf1f8;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.metric-chip span {
  color: var(--text-tertiary);
}

.metric-chip strong {
  color: var(--text-primary);
  font-weight: 640;
}

.metric-chip em {
  font-style: normal;
  font-weight: 500;
  color: var(--text-tertiary);
  margin-left: 3px;
}

.metric-chip--accent {
  background: #f4f6ff;
  border-color: #e0e6fc;
}

.metric-chip--accent strong {
  color: var(--accent);
}

/* Inline Expanded Instance Diagnostics */
.instance-expanded {
  padding-top: 12px;
  border-top: 1px dashed #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.expanded-meta-bar {
  display: flex;
  align-items: center;
  gap: 18px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.expanded-meta-bar code {
  font-family: var(--font-mono);
  color: var(--text-secondary);
}

.expanded-sub-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px;
}

.expanded-box {
  padding: 11px 13px;
  border-radius: 8px;
  background: #f8fafd;
  border: 1px solid #edf1f8;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.expanded-box h4,
.expanded-lanes h4 {
  margin: 0 0 4px;
  font-size: 12px;
  font-weight: 680;
  color: var(--text-secondary);
}

.kv-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.kv-line span {
  color: var(--text-tertiary);
}

.kv-line strong {
  color: var(--text-primary);
  font-weight: 600;
}

.expanded-lanes {
  border-radius: 8px;
  border: 1px solid #edf1f8;
  padding: 10px 12px 4px;
  background: #fcfdfe;
}

@media (max-width: 1180px) {
  .role-selector-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 820px) {
  .cluster-pulse-strip {
    flex-wrap: wrap;
  }

  .pulse-divider {
    display: none;
  }

  .pulse-stat {
    flex: 1 1 45%;
  }

  .role-selector-grid {
    grid-template-columns: 1fr;
  }
}
</style>
