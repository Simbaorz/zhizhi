<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import {
  Box,
  ChatDotRound,
  Checked,
  Connection,
  Cpu,
  Finished,
  InfoFilled,
  Refresh,
  Search,
} from "@element-plus/icons-vue";
import { ElMessageBox } from "element-plus";

import {
  getMicroCompactTools,
  getPlatformGlobalConfig,
  savePlatformGlobalConfigSection,
  type ContextCompactionConfig,
  type ConversationRuntimeConfig,
  type GlobalConfigSections,
  type MediaWorkspaceConfig,
  type MicroCompactToolCatalog,
  type PlatformConfigSection,
  type PlatformConfigSectionState,
  type SectionConfigMap,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { useUiStore } from "@/stores/ui";
import { formatDate } from "@/utils/format";
import {
  applyDisplayUnitUpdate,
  bytesToDisplayUnit,
  isSectionConfigDirty,
  normalizeSectionConfig,
  normalizeToolNameList,
  serializeCanonicalSection,
  validateCompactionThresholds,
} from "@/utils/globalConfig";

const KB = 1024;
const MB = 1024 * 1024;

interface SectionMeta {
  key: PlatformConfigSection;
  label: string;
  desc: string;
  count: number;
}

const SECTION_META: readonly SectionMeta[] = [
  { key: "context_compaction", label: "上下文压缩", desc: "全量摘要与工具结果精简", count: 11 },
  { key: "conversation_runtime", label: "对话与运行", desc: "心跳、超时、租约与缓存", count: 7 },
  { key: "sync_scheduler", label: "同步与调度", desc: "MCP 巡检与场景 Git 同步", count: 5 },
  { key: "media_workspace", label: "媒体与工作空间", desc: "图片、附件与包体积上限", count: 8 },
  { key: "security", label: "安全策略", desc: "管理端登录防爆破限流", count: 4 },
];

const SECTION_ORDER: readonly PlatformConfigSection[] = SECTION_META.map((item) => item.key);

const DEFAULT_CONFIGS: SectionConfigMap = {
  context_compaction: {
    full_compaction_enabled: true,
    full_compaction_wall_time_seconds: 180,
    full_compaction_summary_max_chars: 2000,
    full_compaction_trigger_percent: 75,
    full_compaction_target_percent: 50,
    full_compaction_hard_limit_percent: 90,
    full_compaction_max_output_tokens: 4096,
    micro_compact_keep_recent_tool_results: 5,
    micro_compact_tool_mode: "all",
    micro_compact_tool_names: [],
    micro_compact_excluded_tool_names: ["ask_user", "delegate_agent", "skill"],
  },
  conversation_runtime: {
    sse_heartbeat_interval_seconds: 15,
    ask_user_timeout_seconds: 300,
    run_lease_ttl_seconds: 300,
    pending_ask_cleanup_interval_seconds: 60,
    state_cache_ttl_seconds: 86400,
    snapshot_refresh_interval_seconds: 300,
    business_data_max_tool_result_bytes: 512 * KB,
  },
  sync_scheduler: {
    mcp_scan_interval_seconds: 60,
    mcp_max_concurrency: 4,
    mcp_validate_output_schema: false,
    scene_git_dispatch_interval_seconds: 60,
    scene_git_command_timeout_seconds: 120,
  },
  media_workspace: {
    max_image_bytes: 5 * MB,
    max_images_per_message: 4,
    pending_attachment_ttl_hours: 24,
    media_cleanup_interval_seconds: 3600,
    workspace_max_file_bytes: 5 * MB,
    workspace_max_skill_package_bytes: 50 * MB,
    workspace_max_scene_package_bytes: 500 * MB,
    workspace_max_listing_entries: 1000,
  },
  security: {
    login_throttle_enabled: true,
    login_throttle_max_failures: 5,
    login_throttle_window_seconds: 300,
    login_throttle_lockout_seconds: 900,
  },
};

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const auth = useAuthStore();
const ui = useUiStore();
const activeTab = ref<PlatformConfigSection>("context_compaction");
const loading = ref(false);
const savingSection = ref<PlatformConfigSection | null>(null);
const ready = ref(false);
const toolSearch = ref("");
const toolCatalogError = ref(false);
const toolCatalog = ref<MicroCompactToolCatalog>({
  default_excluded_tool_names: ["ask_user", "delegate_agent", "skill"],
  builtin_groups: [],
  mcp_servers: [],
});

const drafts = ref<SectionConfigMap>(clone(DEFAULT_CONFIGS));
const versions = ref<Record<PlatformConfigSection, number>>({
  context_compaction: 0,
  conversation_runtime: 0,
  sync_scheduler: 0,
  media_workspace: 0,
  security: 0,
});
const updateTimes = ref<Record<PlatformConfigSection, string | null>>({
  context_compaction: null,
  conversation_runtime: null,
  sync_scheduler: null,
  media_workspace: null,
  security: null,
});
const baselines = ref<Record<PlatformConfigSection, string>>({
  context_compaction: "",
  conversation_runtime: "",
  sync_scheduler: "",
  media_workspace: "",
  security: "",
});

let epoch = 0;

function isSectionDirty(section: PlatformConfigSection): boolean {
  return ready.value && isSectionConfigDirty(section, drafts.value[section], baselines.value[section]);
}

const dirtySections = computed<Record<PlatformConfigSection, boolean>>(() => ({
  context_compaction: isSectionDirty("context_compaction"),
  conversation_runtime: isSectionDirty("conversation_runtime"),
  sync_scheduler: isSectionDirty("sync_scheduler"),
  media_workspace: isSectionDirty("media_workspace"),
  security: isSectionDirty("security"),
}));

const activeDirty = computed(() => dirtySections.value[activeTab.value]);
const anyDirty = computed(() => SECTION_ORDER.some((section) => dirtySections.value[section]));
const dirtyCount = computed(
  () => SECTION_ORDER.filter((section) => dirtySections.value[section]).length,
);
const saving = computed(() => savingSection.value !== null);

const activeMeta = computed(
  () => SECTION_META.find((item) => item.key === activeTab.value) ?? SECTION_META[0]!,
);

const compaction = computed<ContextCompactionConfig>(() => drafts.value.context_compaction);
const runtimeCfg = computed<ConversationRuntimeConfig>(() => drafts.value.conversation_runtime);
const mediaCfg = computed<MediaWorkspaceConfig>(() => drafts.value.media_workspace);

const businessDataMaxKb = computed({
  get: () => bytesToDisplayUnit(runtimeCfg.value.business_data_max_tool_result_bytes, KB, 2),
  set: (value: number | undefined) => {
    drafts.value.conversation_runtime.business_data_max_tool_result_bytes = applyDisplayUnitUpdate(
      drafts.value.conversation_runtime.business_data_max_tool_result_bytes,
      value,
      KB,
      2,
    );
  },
});

const maxImageMb = computed({
  get: () => bytesToDisplayUnit(mediaCfg.value.max_image_bytes, MB, 1),
  set: (value: number | undefined) => {
    drafts.value.media_workspace.max_image_bytes = applyDisplayUnitUpdate(
      drafts.value.media_workspace.max_image_bytes,
      value,
      MB,
      1,
    );
  },
});

const workspaceMaxFileMb = computed({
  get: () => bytesToDisplayUnit(mediaCfg.value.workspace_max_file_bytes, MB, 1),
  set: (value: number | undefined) => {
    drafts.value.media_workspace.workspace_max_file_bytes = applyDisplayUnitUpdate(
      drafts.value.media_workspace.workspace_max_file_bytes,
      value,
      MB,
      1,
    );
  },
});

const workspaceMaxSkillMb = computed({
  get: () => bytesToDisplayUnit(mediaCfg.value.workspace_max_skill_package_bytes, MB, 1),
  set: (value: number | undefined) => {
    drafts.value.media_workspace.workspace_max_skill_package_bytes = applyDisplayUnitUpdate(
      drafts.value.media_workspace.workspace_max_skill_package_bytes,
      value,
      MB,
      1,
    );
  },
});

const workspaceMaxSceneMb = computed({
  get: () => bytesToDisplayUnit(mediaCfg.value.workspace_max_scene_package_bytes, MB, 1),
  set: (value: number | undefined) => {
    drafts.value.media_workspace.workspace_max_scene_package_bytes = applyDisplayUnitUpdate(
      drafts.value.media_workspace.workspace_max_scene_package_bytes,
      value,
      MB,
      1,
    );
  },
});

const allCatalogToolNames = computed<string[]>(() => {
  const names: string[] = [];
  for (const group of toolCatalog.value.builtin_groups) {
    for (const item of group.tools) {
      if (!names.includes(item.name)) names.push(item.name);
    }
  }
  for (const server of toolCatalog.value.mcp_servers) {
    for (const item of server.tools) {
      if (!names.includes(item.model_name)) names.push(item.model_name);
    }
  }
  return names;
});

const activeToolTargetList = computed<string[]>({
  get: () =>
    compaction.value.micro_compact_tool_mode === "all"
      ? drafts.value.context_compaction.micro_compact_excluded_tool_names
      : drafts.value.context_compaction.micro_compact_tool_names,
  set: (values: string[]) => {
    const normalized = normalizeToolNameList(values);
    if (compaction.value.micro_compact_tool_mode === "all") {
      drafts.value.context_compaction.micro_compact_excluded_tool_names = normalized;
    } else {
      drafts.value.context_compaction.micro_compact_tool_names = normalized;
    }
  },
});

const filteredBuiltinGroups = computed(() => {
  const q = toolSearch.value.trim().toLowerCase();
  if (!q) return toolCatalog.value.builtin_groups;
  return toolCatalog.value.builtin_groups
    .map((group) => ({
      ...group,
      tools: group.tools.filter(
        (item) => item.name.toLowerCase().includes(q) || group.label.toLowerCase().includes(q),
      ),
    }))
    .filter((group) => group.tools.length > 0);
});

const filteredMcpServers = computed(() => {
  const q = toolSearch.value.trim().toLowerCase();
  if (!q) return toolCatalog.value.mcp_servers;
  return toolCatalog.value.mcp_servers
    .map((server) => ({
      ...server,
      tools: server.tools.filter(
        (item) =>
          item.model_name.toLowerCase().includes(q) ||
          item.display_name.toLowerCase().includes(q) ||
          item.remote_name.toLowerCase().includes(q) ||
          server.server_name.toLowerCase().includes(q),
      ),
    }))
    .filter((server) => server.tools.length > 0);
});

const builtinToolTotal = computed(() =>
  toolCatalog.value.builtin_groups.reduce((sum, group) => sum + group.tools.length, 0),
);

const filteredBuiltinTotal = computed(() =>
  filteredBuiltinGroups.value.reduce((sum, group) => sum + group.tools.length, 0),
);

const mcpToolTotal = computed(() =>
  toolCatalog.value.mcp_servers.reduce((sum, server) => sum + server.tools.length, 0),
);

const filteredMcpTotal = computed(() =>
  filteredMcpServers.value.reduce((sum, server) => sum + server.tools.length, 0),
);

const unknownConfiguredTools = computed(() => {
  if (!ready.value || toolCatalogError.value) return [];
  const known = new Set(allCatalogToolNames.value);
  return activeToolTargetList.value.filter((name) => !known.has(name));
});

const thresholdInvalid = computed(() => validateCompactionThresholds(compaction.value) !== null);

function isToolChecked(name: string): boolean {
  return activeToolTargetList.value.includes(name);
}

function toggleToolName(name: string, checked?: boolean): void {
  if (!ready.value || saving.value || loading.value) return;
  const current = new Set(activeToolTargetList.value);
  const next = checked ?? !current.has(name);
  if (next) current.add(name);
  else current.delete(name);
  activeToolTargetList.value = Array.from(current);
}

function selectRecommendedToolSet(): void {
  if (!ready.value || saving.value || loading.value || toolCatalogError.value) return;
  if (compaction.value.micro_compact_tool_mode === "all") {
    drafts.value.context_compaction.micro_compact_excluded_tool_names = normalizeToolNameList(
      toolCatalog.value.default_excluded_tool_names,
    );
  } else {
    const excluded = new Set(toolCatalog.value.default_excluded_tool_names);
    drafts.value.context_compaction.micro_compact_tool_names = normalizeToolNameList(
      allCatalogToolNames.value.filter((name) => !excluded.has(name)),
    );
  }
}

function clearActiveToolSet(): void {
  if (!ready.value || saving.value || loading.value) return;
  activeToolTargetList.value = [];
}

function acceptSection<K extends PlatformConfigSection>(state: PlatformConfigSectionState<K>): void {
  const normalized = normalizeSectionConfig(state.section, state.config);
  drafts.value[state.section] = normalized;
  versions.value[state.section] = state.version;
  updateTimes.value[state.section] = state.update_time;
  baselines.value[state.section] = serializeCanonicalSection(state.section, normalized);
}

function acceptAll(sections: GlobalConfigSections): void {
  for (const section of SECTION_ORDER) {
    acceptSection(sections[section]);
  }
  ready.value = true;
}

async function confirmLeave(): Promise<boolean> {
  if (saving.value) {
    ui.pushNotice({ tone: "warning", title: "配置正在保存中，请稍候" });
    return false;
  }
  if (!anyDirty.value) return true;
  try {
    await ElMessageBox.confirm("有未保存的全局配置，是否放弃修改？", "修改尚未保存", {
      type: "warning",
      confirmButtonText: "放弃修改",
      cancelButtonText: "继续编辑",
    });
    return true;
  } catch {
    return false;
  }
}

async function load(): Promise<void> {
  if (loading.value || saving.value || !(await confirmLeave())) return;
  if (loading.value || saving.value) return;
  const current = ++epoch;
  loading.value = true;
  try {
    const [sections, catalog] = await Promise.all([
      getPlatformGlobalConfig(),
      getMicroCompactTools().catch(() => null),
    ]);
    if (current === epoch) {
      acceptAll(sections);
      if (catalog) {
        toolCatalog.value = catalog;
        toolCatalogError.value = false;
      } else {
        toolCatalogError.value = true;
        ui.pushNotice({
          tone: "warning",
          title: "工具目录加载失败，部分工具校验暂时不可用，请稍后刷新",
        });
      }
    }
  } catch (err) {
    if (current === epoch) {
      ui.pushNotice({
        tone: "danger",
        title: err instanceof ApiError ? err.message : "加载全局配置失败",
      });
    }
  } finally {
    if (current === epoch) loading.value = false;
  }
}

async function reloadSingleSection(section: PlatformConfigSection): Promise<void> {
  const current = epoch;
  loading.value = true;
  try {
    const sections = await getPlatformGlobalConfig();
    if (current === epoch) {
      acceptSection(sections[section]);
      ui.pushNotice({ tone: "info", title: "已加载该分组的最新配置，其他分组修改已保留" });
    }
  } catch (err) {
    if (current === epoch) {
      ui.pushNotice({
        tone: "danger",
        title: err instanceof ApiError ? err.message : "刷新当前分组失败",
      });
    }
  } finally {
    if (current === epoch) loading.value = false;
  }
}

async function saveSection(section: PlatformConfigSection = activeTab.value): Promise<void> {
  if (!isSectionDirty(section) || saving.value || loading.value) return;
  const currentConfig = drafts.value[section] as unknown as Record<string, unknown>;
  for (const value of Object.values(currentConfig)) {
    if (
      value === null ||
      value === undefined ||
      (typeof value === "number" && !Number.isFinite(value))
    ) {
      ui.pushNotice({ tone: "danger", title: "请填写完整的有效配置数值后再保存" });
      return;
    }
  }
  if (section === "context_compaction") {
    const thresholdErr = validateCompactionThresholds(drafts.value.context_compaction);
    if (thresholdErr) {
      ui.pushNotice({ tone: "danger", title: thresholdErr });
      return;
    }
  }
  const current = epoch;
  savingSection.value = section;
  try {
    const payloadConfig = normalizeSectionConfig(section, drafts.value[section]);
    const saved = await savePlatformGlobalConfigSection(section, {
      config: payloadConfig,
      version: versions.value[section],
    });
    if (current === epoch) {
      acceptSection(saved);
      ui.pushNotice({ tone: "success", title: "该分组全局配置已保存，将自动热生效" });
    }
  } catch (err) {
    if (current === epoch) {
      if (err instanceof ApiError && err.status === 409) {
        savingSection.value = null;
        try {
          await ElMessageBox.confirm(
            "该分组已被其他管理员更新，是否仅重新加载此分组的最新配置？（其他分组的未保存修改将被保留）",
            "配置版本冲突",
            {
              type: "warning",
              confirmButtonText: "刷新当前分组",
              cancelButtonText: "保留当前草稿",
            },
          );
          if (current === epoch) {
            await reloadSingleSection(section);
          }
        } catch {
          // User chose to keep local draft.
        }
        return;
      }
      ui.pushNotice({
        tone: "danger",
        title: err instanceof ApiError ? err.message : "保存全局配置失败",
      });
    }
  } finally {
    if (current === epoch) savingSection.value = null;
  }
}

function resetSection(section: PlatformConfigSection = activeTab.value): void {
  if (saving.value || !baselines.value[section]) return;
  drafts.value[section] = JSON.parse(baselines.value[section]);
}

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (anyDirty.value || saving.value) {
    event.preventDefault();
    event.returnValue = "";
  }
}

function sectionIcon(key: PlatformConfigSection) {
  switch (key) {
    case "context_compaction":
      return Cpu;
    case "conversation_runtime":
      return ChatDotRound;
    case "sync_scheduler":
      return Connection;
    case "media_workspace":
      return Box;
    case "security":
      return Checked;
  }
}

onMounted(() => {
  window.addEventListener("beforeunload", onBeforeUnload);
  void load();
});
onBeforeRouteLeave((to) => {
  if (to.meta.auth === false || !auth.isAuthenticated) return true;
  return confirmLeave();
});
onBeforeUnmount(() => {
  window.removeEventListener("beforeunload", onBeforeUnload);
  ++epoch;
});
</script>

<template>
  <div class="zz-sheet-page global-config-page">
    <header class="zz-sheet-header">
      <div class="zz-sheet-heading">
        <h2>全局配置管理</h2>
        <p>按模块维护平台运行参数，各分组独立保存，按服务缓存周期自动热生效（默认 1 分钟内）。</p>
      </div>
      <div class="zz-sheet-actions">
        <span v-if="dirtyCount > 0" class="unsaved-pill">{{ dirtyCount }} 个分组待保存</span>
        <el-button :icon="Refresh" :disabled="loading || saving" @click="load">刷新全部</el-button>
      </div>
    </header>

    <div class="cfg-workbench" v-loading="loading">
      <div class="cfg-layout">
        <aside class="cfg-nav" role="tablist" aria-label="全局配置分组">
          <button
            v-for="item in SECTION_META"
            :key="item.key"
            type="button"
            role="tab"
            :aria-selected="activeTab === item.key"
            class="cfg-nav-item"
            :class="{ active: activeTab === item.key }"
            @click="activeTab = item.key"
          >
            <span class="cfg-nav-icon">
              <el-icon><component :is="sectionIcon(item.key)" /></el-icon>
            </span>
            <span class="cfg-nav-text">
              <span class="cfg-nav-title">
                {{ item.label }}
                <i v-if="dirtySections[item.key]" class="cfg-dirty-dot" title="有未保存修改" />
              </span>
              <span class="cfg-nav-desc">{{ item.desc }}</span>
            </span>
          </button>
        </aside>

        <div class="cfg-main">
          <div class="cfg-scroll">
            <div class="cfg-main-head">
              <div>
                <h3>{{ activeMeta.label }}</h3>
                <p>{{ activeMeta.desc }}</p>
              </div>
              <el-tag type="info" effect="plain" size="small">自动热生效</el-tag>
            </div>

            <!-- 1. 上下文压缩 -->
            <el-form
              v-if="activeTab === 'context_compaction'"
              :disabled="!ready || saving || loading"
              class="cfg-body"
            >
              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>全量摘要压缩（Full Compact）</h4>
                    <p>会话上下文接近窗口上限时自动生成累积摘要，控制耗时与字数上限。</p>
                  </div>
                  <label class="inline-switch">
                    <span>
                      {{ drafts.context_compaction.full_compaction_enabled ? "已启用" : "已关闭" }}
                    </span>
                    <el-switch v-model="drafts.context_compaction.full_compaction_enabled" />
                  </label>
                </div>

                <div class="cfg-grid cfg-grid--3">
                  <div class="cfg-field">
                    <div class="cfg-field-label">压缩超时兜底</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.context_compaction.full_compaction_wall_time_seconds"
                        :min="30"
                        :max="900"
                        :step="30"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">单次压缩最长墙钟时间 · 默认 180 秒</div>
                  </div>

                  <div class="cfg-field">
                    <div class="cfg-field-label">摘要最大字数</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.context_compaction.full_compaction_summary_max_chars"
                        :min="300"
                        :max="8000"
                        :step="200"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">字</span>
                    </div>
                    <div class="cfg-field-hint">约束多代累积摘要长度 · 默认 2000 字</div>
                  </div>

                  <div class="cfg-field">
                    <div class="cfg-field-label">摘要最大输出 Token</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.context_compaction.full_compaction_max_output_tokens"
                        :min="512"
                        :max="16384"
                        :step="512"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">tokens</span>
                    </div>
                    <div class="cfg-field-hint">建议保留余量避免截断 · 默认 4096</div>
                  </div>
                </div>

                <div class="threshold-band" :class="{ invalid: thresholdInvalid }">
                  <div class="threshold-band-head">
                    <span class="cfg-field-label">上下文窗口占比阈值</span>
                    <span class="threshold-rule">规则：目标占比 &lt; 触发阈值 &le; 硬上限占比</span>
                  </div>
                  <div class="threshold-bar" aria-hidden="true">
                    <span
                      class="bar-target"
                      :style="{
                        width: `${Math.min(100, Math.max(0, Number(drafts.context_compaction.full_compaction_target_percent) || 0))}%`,
                      }"
                    />
                    <span
                      class="bar-trigger"
                      :style="{
                        left: `${Math.min(100, Math.max(0, Number(drafts.context_compaction.full_compaction_trigger_percent) || 0))}%`,
                      }"
                    />
                    <span
                      class="bar-hard"
                      :style="{
                        left: `${Math.min(100, Math.max(0, Number(drafts.context_compaction.full_compaction_hard_limit_percent) || 0))}%`,
                      }"
                    />
                  </div>
                  <div class="cfg-grid cfg-grid--3">
                    <div class="cfg-field cfg-field--compact">
                      <div class="cfg-field-label">
                        <i class="legend-dot legend-target" />压缩目标占比
                      </div>
                      <div class="cfg-field-control">
                        <el-input-number
                          v-model="drafts.context_compaction.full_compaction_target_percent"
                          :min="1"
                          :max="98"
                          :precision="0"
                          controls-position="right"
                        />
                        <span class="unit">%</span>
                      </div>
                    </div>
                    <div class="cfg-field cfg-field--compact">
                      <div class="cfg-field-label">
                        <i class="legend-dot legend-trigger" />触发压缩阈值
                      </div>
                      <div class="cfg-field-control">
                        <el-input-number
                          v-model="drafts.context_compaction.full_compaction_trigger_percent"
                          :min="2"
                          :max="99"
                          :precision="0"
                          controls-position="right"
                        />
                        <span class="unit">%</span>
                      </div>
                    </div>
                    <div class="cfg-field cfg-field--compact">
                      <div class="cfg-field-label">
                        <i class="legend-dot legend-hard" />上下文硬上限
                      </div>
                      <div class="cfg-field-control">
                        <el-input-number
                          v-model="drafts.context_compaction.full_compaction_hard_limit_percent"
                          :min="2"
                          :max="100"
                          :precision="0"
                          controls-position="right"
                        />
                        <span class="unit">%</span>
                      </div>
                    </div>
                  </div>
                </div>
              </section>

              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>历史工具结果精简（Micro Compact）</h4>
                    <p>同时作用于主对话与全量摘要输入，清理较早的成功工具正文，报错结果始终保留。</p>
                  </div>
                  <div class="keep-inline">
                    <span>保留最近</span>
                    <el-input-number
                      v-model="drafts.context_compaction.micro_compact_keep_recent_tool_results"
                      :min="0"
                      :max="50"
                      :precision="0"
                      controls-position="right"
                    />
                    <span>条结果</span>
                  </div>
                </div>

                <div class="tool-panel">
                  <div class="tool-toolbar">
                    <div class="segmented" role="radiogroup" aria-label="Micro Compact 工具匹配模式">
                      <button
                        type="button"
                        class="segmented-btn"
                        :class="{ active: compaction.micro_compact_tool_mode === 'all' }"
                        :disabled="!ready || saving || loading"
                        @click="drafts.context_compaction.micro_compact_tool_mode = 'all'"
                      >
                        全部工具（排除下方勾选）
                      </button>
                      <button
                        type="button"
                        class="segmented-btn"
                        :class="{ active: compaction.micro_compact_tool_mode === 'selected' }"
                        :disabled="!ready || saving || loading"
                        @click="drafts.context_compaction.micro_compact_tool_mode = 'selected'"
                      >
                        仅指定生效工具
                      </button>
                    </div>

                    <div class="tool-toolbar-right">
                      <el-input
                        v-model="toolSearch"
                        clearable
                        placeholder="搜索工具名 / 服务名"
                        :prefix-icon="Search"
                        class="tool-search"
                      />
                      <el-button
                        size="small"
                        :disabled="toolCatalogError || !ready || saving || loading"
                        @click="selectRecommendedToolSet"
                      >
                        恢复推荐
                      </el-button>
                      <el-button
                        size="small"
                        text
                        :disabled="!ready || saving || loading"
                        @click="clearActiveToolSet"
                      >
                        清空
                      </el-button>
                    </div>
                  </div>

                  <el-alert
                    v-if="toolCatalogError"
                    type="warning"
                    show-icon
                    :closable="false"
                    title="工具目录加载失败，暂时无法校验已保存工具或恢复推荐，请点击右上角刷新重试。"
                  />

                  <div class="tool-summary-strip">
                    <span class="tool-summary-badge" :class="compaction.micro_compact_tool_mode">
                      {{ compaction.micro_compact_tool_mode === "all" ? "排除模式" : "白名单模式" }}
                    </span>
                    <span v-if="compaction.micro_compact_tool_mode === 'all'">
                      所有内置与新增 MCP 工具默认自动精简；以下已勾选
                      <strong>{{ activeToolTargetList.length }}</strong> 项将被保留不清理。
                    </span>
                    <span v-else>
                      仅以下已勾选的 <strong>{{ activeToolTargetList.length }}</strong> 项工具参与历史结果精简。
                    </span>
                  </div>

                  <div class="tool-catalog">
                    <div class="tool-section">
                      <div class="tool-section-bar">
                        <span>内置工具</span>
                        <em>
                          {{
                            toolSearch.trim()
                              ? `${filteredBuiltinTotal} / ${builtinToolTotal}`
                              : builtinToolTotal
                          }}
                        </em>
                      </div>
                      <div v-if="filteredBuiltinGroups.length === 0" class="tool-empty">
                        {{ toolSearch.trim() ? "没有匹配的内置工具" : "暂无内置工具" }}
                      </div>
                      <div v-else class="tool-group-list">
                        <div
                          v-for="group in filteredBuiltinGroups"
                          :key="group.key"
                          class="tool-row"
                        >
                          <span class="tool-row-label">{{ group.label }}</span>
                          <div class="tool-chips">
                            <button
                              v-for="tool in group.tools"
                              :key="tool.name"
                              type="button"
                              class="tool-chip"
                              :class="{
                                selected: isToolChecked(tool.name),
                                excluded:
                                  compaction.micro_compact_tool_mode === 'all' &&
                                  isToolChecked(tool.name),
                              }"
                              :aria-pressed="isToolChecked(tool.name)"
                              :disabled="!ready || saving || loading"
                              @click="toggleToolName(tool.name)"
                            >
                              <span class="chip-check" aria-hidden="true">
                                {{ isToolChecked(tool.name) ? "✓" : "" }}
                              </span>
                              <span class="chip-name">{{ tool.name }}</span>
                              <span v-if="tool.recommended_excluded" class="chip-rec">推荐排除</span>
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>

                    <div class="tool-section">
                      <div class="tool-section-bar">
                        <span>可用 MCP 工具</span>
                        <em>
                          {{
                            toolSearch.trim()
                              ? `${filteredMcpTotal} / ${mcpToolTotal}`
                              : mcpToolTotal
                          }}
                        </em>
                      </div>
                      <div v-if="filteredMcpServers.length === 0" class="tool-empty">
                        {{ toolSearch.trim() ? "没有匹配的 MCP 工具" : "暂无启用中的 MCP 工具" }}
                      </div>
                      <div v-else class="tool-group-list">
                        <div
                          v-for="server in filteredMcpServers"
                          :key="server.server_id"
                          class="tool-row"
                        >
                          <span class="tool-row-label">{{ server.server_name }}</span>
                          <div class="tool-chips">
                            <button
                              v-for="tool in server.tools"
                              :key="tool.id"
                              type="button"
                              class="tool-chip"
                              :class="{
                                selected: isToolChecked(tool.model_name),
                                excluded:
                                  compaction.micro_compact_tool_mode === 'all' &&
                                  isToolChecked(tool.model_name),
                              }"
                              :aria-pressed="isToolChecked(tool.model_name)"
                              :disabled="!ready || saving || loading"
                              @click="toggleToolName(tool.model_name)"
                            >
                              <span class="chip-check" aria-hidden="true">
                                {{ isToolChecked(tool.model_name) ? "✓" : "" }}
                              </span>
                              <span class="chip-name">{{ tool.model_name }}</span>
                              <span
                                v-if="tool.display_name && tool.display_name !== tool.model_name"
                                class="chip-desc"
                              >
                                {{ tool.display_name }}
                              </span>
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>

                    <div v-if="unknownConfiguredTools.length > 0" class="unknown-bar">
                      <span>已保存但不在当前目录中：</span>
                      <el-tag
                        v-for="name in unknownConfiguredTools"
                        :key="name"
                        :closable="ready && !saving && !loading"
                        size="small"
                        type="info"
                        @close="toggleToolName(name, false)"
                      >
                        {{ name }}
                      </el-tag>
                    </div>
                  </div>
                </div>
              </section>
            </el-form>

            <!-- 2. 对话与运行 -->
            <el-form
              v-else-if="activeTab === 'conversation_runtime'"
              :disabled="!ready || saving || loading"
              class="cfg-body"
            >
              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>流式连接与交互超时</h4>
                    <p>保障长回复、长压缩期间连接不断流，控制用户追问与并发执行锁租期。</p>
                  </div>
                </div>
                <div class="cfg-grid cfg-grid--2">
                  <div class="cfg-field">
                    <div class="cfg-field-label">SSE 心跳间隔</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.sse_heartbeat_interval_seconds"
                        :min="5"
                        :max="300"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">
                      静默期间发送保活帧防网关断连 · 5～300 秒（默认 15）
                    </div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">追问用户等待超时</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.ask_user_timeout_seconds"
                        :min="30"
                        :max="3600"
                        :step="30"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">
                      ask_user 挂起等待用户补充的最长时间 · 默认 300 秒
                    </div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">单轮执行租约 TTL</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.run_lease_ttl_seconds"
                        :min="30"
                        :max="3600"
                        :step="30"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">分布式执行锁过期时间 · 默认 300 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">业务数据查询返回上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="businessDataMaxKb"
                        :min="2"
                        :max="16384"
                        :step="64"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">KB</span>
                    </div>
                    <div class="cfg-field-hint">
                      单次查询进入模型上下文前的最大截断体积 · 默认 512 KB
                    </div>
                  </div>
                </div>
              </section>

              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>缓存与后台巡检</h4>
                    <p>控制智能体快照刷新频率、Redis 状态缓存生存期及过期追问回收间隔。</p>
                  </div>
                </div>
                <div class="cfg-grid cfg-grid--3">
                  <div class="cfg-field">
                    <div class="cfg-field-label">智能体快照刷新间隔</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.snapshot_refresh_interval_seconds"
                        :min="0"
                        :max="86400"
                        :step="30"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">0 表示关闭定期刷新 · 默认 300 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">会话状态缓存 TTL</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.state_cache_ttl_seconds"
                        :min="60"
                        :max="604800"
                        :step="3600"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">文件/技能状态缓存过期时间 · 默认 86400 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">过期追问巡检间隔</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.conversation_runtime.pending_ask_cleanup_interval_seconds"
                        :min="60"
                        :max="3600"
                        :step="30"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">回收超时未答复追问 · 最小 60 秒</div>
                  </div>
                </div>
              </section>
            </el-form>

            <!-- 3. 同步与调度 -->
            <el-form
              v-else-if="activeTab === 'sync_scheduler'"
              :disabled="!ready || saving || loading"
              class="cfg-body"
            >
              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>MCP 工具目录同步</h4>
                    <p>控制 MCP 服务检查周期、并发同步数与返回 Schema 校验策略。</p>
                  </div>
                  <label class="inline-switch">
                    <span>严格校验 Output Schema</span>
                    <el-switch v-model="drafts.sync_scheduler.mcp_validate_output_schema" />
                  </label>
                </div>
                <div class="cfg-grid cfg-grid--2">
                  <div class="cfg-field">
                    <div class="cfg-field-label">服务扫描间隔</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        id="mcp-scan-interval"
                        v-model="drafts.sync_scheduler.mcp_scan_interval_seconds"
                        :min="5"
                        :max="3600"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">5～3600 秒 · 默认 60 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">最大同步并发数</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        id="mcp-sync-concurrency"
                        v-model="drafts.sync_scheduler.mcp_max_concurrency"
                        :min="1"
                        :max="16"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">个</span>
                    </div>
                    <div class="cfg-field-hint">1～16 个 · 默认 4 个</div>
                  </div>
                </div>
                <div class="cfg-inline-note">
                  <el-icon><InfoFilled /></el-icon>
                  <span>
                    单个 MCP 服务的独立刷新间隔可在
                    <router-link to="/global/mcp">MCP 服务详情</router-link>
                    中单独设置。
                  </span>
                </div>
              </section>

              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>场景 Git 同步调度</h4>
                    <p>控制业务场景 Git 仓库的定时巡检频率与单次 Git 命令超时上限。</p>
                  </div>
                </div>
                <div class="cfg-grid cfg-grid--2">
                  <div class="cfg-field">
                    <div class="cfg-field-label">定时巡检间隔</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.sync_scheduler.scene_git_dispatch_interval_seconds"
                        :min="10"
                        :max="3600"
                        :step="10"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">10～3600 秒 · 默认 60 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">Git 命令超时</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.sync_scheduler.scene_git_command_timeout_seconds"
                        :min="10"
                        :max="1800"
                        :step="10"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">探测/克隆/拉取单次超时 · 默认 120 秒</div>
                  </div>
                </div>
              </section>
            </el-form>

            <!-- 4. 媒体与工作空间 -->
            <el-form
              v-else-if="activeTab === 'media_workspace'"
              :disabled="!ready || saving || loading"
              class="cfg-body"
            >
              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>聊天图片与临时附件清理</h4>
                    <p>控制工作台图片上传限制及未发送临时附件的自动回收策略。</p>
                  </div>
                </div>
                <div class="cfg-grid cfg-grid--2">
                  <div class="cfg-field">
                    <div class="cfg-field-label">单张图片大小上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="maxImageMb"
                        :min="1"
                        :max="50"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">MB</span>
                    </div>
                    <div class="cfg-field-hint">1～50 MB · 默认 5 MB</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">单条消息最多图片数</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.media_workspace.max_images_per_message"
                        :min="1"
                        :max="20"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">张</span>
                    </div>
                    <div class="cfg-field-hint">1～20 张 · 默认 4 张</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">未发送临时附件保留时长</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.media_workspace.pending_attachment_ttl_hours"
                        :min="1"
                        :max="720"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">小时</span>
                    </div>
                    <div class="cfg-field-hint">1～720 小时 · 默认 24 小时</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">临时附件清理周期</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.media_workspace.media_cleanup_interval_seconds"
                        :min="60"
                        :max="86400"
                        :step="300"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">60～86400 秒 · 默认 3600 秒</div>
                  </div>
                </div>
              </section>

              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>工作空间与资产包限额</h4>
                    <p>工作台、管理端与 Worker 三端统一读取，避免多处配置不一致。</p>
                  </div>
                </div>
                <div class="cfg-grid cfg-grid--2">
                  <div class="cfg-field">
                    <div class="cfg-field-label">单文本文件大小上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="workspaceMaxFileMb"
                        :min="1"
                        :max="100"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">MB</span>
                    </div>
                    <div class="cfg-field-hint">1～100 MB · 默认 5 MB</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">技能包（Skill）上传上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="workspaceMaxSkillMb"
                        :min="1"
                        :max="500"
                        :step="10"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">MB</span>
                    </div>
                    <div class="cfg-field-hint">1～500 MB · 默认 50 MB</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">场景包（Scene）上传上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="workspaceMaxSceneMb"
                        :min="1"
                        :max="2048"
                        :step="50"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">MB</span>
                    </div>
                    <div class="cfg-field-hint">1～2048 MB · 默认 500 MB</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">目录列举条目上限</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.media_workspace.workspace_max_listing_entries"
                        :min="10"
                        :max="20000"
                        :step="100"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">条</span>
                    </div>
                    <div class="cfg-field-hint">10～20000 条 · 默认 1000 条</div>
                  </div>
                </div>
              </section>
            </el-form>

            <!-- 5. 安全策略 -->
            <el-form
              v-else-if="activeTab === 'security'"
              :disabled="!ready || saving || loading"
              class="cfg-body"
            >
              <section class="cfg-card">
                <div class="cfg-card-head">
                  <div>
                    <h4>管理端登录防爆破策略</h4>
                    <p>按客户端 IP 与管理员账号维度限制连续失败登录，触发后自动临时锁定。</p>
                  </div>
                  <label class="inline-switch">
                    <span>
                      {{ drafts.security.login_throttle_enabled ? "已启用" : "已关闭" }}
                    </span>
                    <el-switch v-model="drafts.security.login_throttle_enabled" />
                  </label>
                </div>
                <div class="cfg-grid cfg-grid--3">
                  <div class="cfg-field">
                    <div class="cfg-field-label">最大连续失败次数</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.security.login_throttle_max_failures"
                        :min="1"
                        :max="50"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">次</span>
                    </div>
                    <div class="cfg-field-hint">1～50 次 · 默认 5 次</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">失败统计窗口</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.security.login_throttle_window_seconds"
                        :min="30"
                        :max="86400"
                        :step="60"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">30～86400 秒 · 默认 300 秒</div>
                  </div>
                  <div class="cfg-field">
                    <div class="cfg-field-label">触发锁定时长</div>
                    <div class="cfg-field-control">
                      <el-input-number
                        v-model="drafts.security.login_throttle_lockout_seconds"
                        :min="30"
                        :max="86400"
                        :step="60"
                        :precision="0"
                        controls-position="right"
                      />
                      <span class="unit">秒</span>
                    </div>
                    <div class="cfg-field-hint">30～86400 秒 · 默认 900 秒</div>
                  </div>
                </div>
              </section>
            </el-form>
          </div>

          <footer class="cfg-footer">
            <span class="cfg-save-status">
              <i :class="{ dirty: activeDirty }" />
              {{
                !ready
                  ? "配置尚未加载"
                  : activeDirty
                    ? `「${activeMeta.label}」有未保存修改`
                    : anyDirty
                      ? `「${activeMeta.label}」已保存，另有其他分组待保存`
                      : updateTimes[activeTab]
                        ? `「${activeMeta.label}」最近保存：${formatDate(updateTimes[activeTab] ?? undefined)}（v${versions[activeTab]}）`
                        : `「${activeMeta.label}」当前使用系统默认参数`
              }}
            </span>
            <div class="cfg-footer-actions">
              <el-button :disabled="saving || !activeDirty" @click="resetSection()">
                取消修改
              </el-button>
              <el-button
                type="primary"
                :icon="Finished"
                :loading="savingSection === activeTab"
                :disabled="!activeDirty || loading || saving"
                @click="saveSection()"
              >
                保存「{{ activeMeta.label }}」
              </el-button>
            </div>
          </footer>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.global-config-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.unsaved-pill {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  background: rgba(217, 119, 6, 0.12);
  color: var(--warning);
  font-size: 12px;
  font-weight: 600;
}

.cfg-workbench {
  flex: 1 1 auto;
  min-height: 0;
  margin: 16px 24px 20px;
  padding: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: var(--bg-panel-strong);
  overflow: hidden;
}

.cfg-layout {
  display: grid;
  grid-template-columns: 224px minmax(0, 1fr);
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
}

.cfg-nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 12px;
  border-right: 1px solid var(--border-weak);
  background: var(--bg-panel);
  overflow-y: auto;
}

.cfg-nav-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  color: var(--text-secondary);
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.cfg-nav-item:hover {
  background: var(--accent-soft);
  color: var(--text-primary);
}

.cfg-nav-item.active {
  background: var(--bg-panel-strong);
  border-color: rgba(var(--el-color-primary-rgb), 0.24);
  color: var(--text-primary);
  box-shadow: 0 2px 8px rgba(29, 36, 51, 0.05);
}

.cfg-nav-icon {
  display: grid;
  place-items: center;
  flex: 0 0 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--bg-muted);
  color: var(--text-secondary);
  font-size: 15px;
  margin-top: 1px;
}

.cfg-nav-item.active .cfg-nav-icon {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
}

.cfg-nav-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}

.cfg-nav-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 650;
  line-height: 1.4;
}

.cfg-nav-desc {
  font-size: 11px;
  color: var(--text-tertiary);
  line-height: 1.45;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.cfg-dirty-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warning);
  flex-shrink: 0;
}

.cfg-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg-panel-strong);
}

.cfg-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 20px 26px 24px;
}

.cfg-main-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 16px;
  margin-bottom: 18px;
  border-bottom: 1px solid var(--border-weak);
}

.cfg-main-head h3 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--text-primary);
}

.cfg-main-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-tertiary);
}

.cfg-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-card {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: var(--bg-panel-strong);
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cfg-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.cfg-card-head h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: var(--text-primary);
}

.cfg-card-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.inline-switch,
.keep-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.keep-inline .el-input-number {
  width: 96px;
}

.cfg-grid {
  display: grid;
  gap: 14px;
}

.cfg-grid--2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.cfg-grid--3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.cfg-field {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--border-weak);
  background: var(--bg-panel);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cfg-field--compact {
  padding: 10px 12px;
  background: var(--bg-panel-strong);
}

.cfg-field-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.cfg-field-control {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cfg-field-control .el-input-number {
  width: 100%;
  max-width: 168px;
}

.unit {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.cfg-field-hint {
  font-size: 11px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.threshold-band {
  padding: 14px;
  border-radius: 10px;
  background: var(--bg-panel);
  border: 1px solid var(--border-weak);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.threshold-band.invalid {
  border-color: rgba(220, 38, 38, 0.45);
  background: var(--danger-soft);
}

.threshold-band-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.threshold-rule {
  font-size: 11px;
  color: var(--text-tertiary);
}

.threshold-bar {
  position: relative;
  height: 8px;
  border-radius: 999px;
  background: var(--bg-muted);
  overflow: visible;
}

.bar-target {
  position: absolute;
  inset: 0 auto 0 0;
  border-radius: 999px;
  background: linear-gradient(90deg, rgba(79, 91, 213, 0.35), rgba(79, 91, 213, 0.72));
}

.bar-trigger,
.bar-hard {
  position: absolute;
  top: -3px;
  width: 3px;
  height: 14px;
  border-radius: 2px;
  transform: translateX(-50%);
}

.bar-trigger {
  background: var(--warning);
}

.bar-hard {
  background: var(--danger);
}

.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}

.legend-target {
  background: var(--accent);
}

.legend-trigger {
  background: var(--warning);
}

.legend-hard {
  background: var(--danger);
}

.tool-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tool-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.segmented {
  display: inline-flex;
  padding: 3px;
  border-radius: 9px;
  background: var(--bg-muted);
  border: 1px solid var(--border-weak);
}

.segmented-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 600;
  padding: 6px 12px;
  border-radius: 6px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.segmented-btn.active {
  background: var(--bg-panel-strong);
  color: var(--accent);
  box-shadow: 0 1px 3px rgba(29, 36, 51, 0.1);
}

.segmented-btn:disabled,
.tool-chip:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.tool-toolbar-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tool-search {
  width: 210px;
}

.tool-summary-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--bg-panel);
  font-size: 12px;
  color: var(--text-secondary);
}

.tool-summary-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 650;
}

.tool-summary-badge.all {
  background: rgba(217, 119, 6, 0.12);
  color: var(--warning);
}

.tool-summary-badge.selected {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
}

.tool-catalog {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.tool-section {
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  overflow: hidden;
  background: var(--bg-panel-strong);
}

.tool-section-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px;
  background: var(--bg-panel);
  border-bottom: 1px solid var(--border-weak);
  font-size: 12px;
  font-weight: 650;
  color: var(--text-secondary);
}

.tool-section-bar em {
  font-style: normal;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg-muted);
  color: var(--text-secondary);
  font-size: 11px;
}

.tool-group-list {
  display: flex;
  flex-direction: column;
}

.tool-row {
  display: grid;
  grid-template-columns: 116px minmax(0, 1fr);
  align-items: flex-start;
  gap: 12px;
  padding: 10px 14px;
}

.tool-row + .tool-row {
  border-top: 1px solid var(--border-weak);
}

.tool-row-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  padding-top: 5px;
  line-height: 1.4;
}

.tool-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.tool-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  border: 1px solid var(--border-weak);
  background: var(--bg-panel-strong);
  color: var(--text-primary);
  font-size: 12px;
  line-height: 1.3;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}

.tool-chip:hover {
  border-color: var(--border-strong);
  background: var(--bg-panel);
}

.tool-chip.selected {
  border-color: rgba(var(--el-color-primary-rgb), 0.5);
  background: var(--el-color-primary-light-9);
  color: var(--accent-strong);
}

.tool-chip.selected.excluded {
  border-color: rgba(217, 119, 6, 0.45);
  background: rgba(217, 119, 6, 0.09);
  color: #92400e;
}

.chip-check {
  display: inline-grid;
  place-items: center;
  width: 14px;
  height: 14px;
  border-radius: 4px;
  border: 1px solid var(--border-strong);
  font-size: 10px;
  font-weight: 700;
  background: var(--bg-panel-strong);
  flex-shrink: 0;
}

.tool-chip.selected .chip-check {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.tool-chip.selected.excluded .chip-check {
  border-color: var(--warning);
  background: var(--warning);
  color: #fff;
}

.chip-name {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
}

.chip-desc {
  font-size: 11px;
  color: var(--text-tertiary);
}

.chip-rec {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(217, 119, 6, 0.14);
  color: var(--warning);
  font-weight: 600;
}

.tool-empty {
  padding: 18px 14px;
  text-align: center;
  font-size: 12px;
  color: var(--text-tertiary);
}

.unknown-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.cfg-inline-note {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.cfg-inline-note a {
  color: var(--accent);
  text-decoration: none;
  margin-inline: 3px;
}

.cfg-inline-note a:hover {
  text-decoration: underline;
}

.cfg-footer {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 14px 26px;
  border-top: 1px solid var(--border-weak);
  background: var(--bg-panel);
}

.cfg-save-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-secondary);
}

.cfg-save-status i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
}

.cfg-save-status i.dirty {
  background: var(--warning);
}

.cfg-footer-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

@media (max-width: 1080px) {
  .cfg-grid--3 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 860px) {
  .cfg-layout {
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
  }
  .cfg-nav {
    flex-direction: row;
    overflow-x: auto;
    border-right: none;
    border-bottom: 1px solid var(--border-weak);
    padding: 10px 12px;
  }
  .cfg-nav-item {
    flex: 0 0 auto;
    width: auto;
  }
  .cfg-nav-desc {
    display: none;
  }
  .cfg-grid--2,
  .cfg-grid--3 {
    grid-template-columns: 1fr;
  }
  .tool-row {
    grid-template-columns: 1fr;
    gap: 6px;
  }
}
</style>
