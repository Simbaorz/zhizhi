<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Check,
  Delete,
  Edit,
  Plus,
  Refresh,
  Search,
} from "@element-plus/icons-vue";
import { ElMessageBox } from "element-plus";

import {
  createMcpServer,
  deleteMcpServer,
  getMcpPage,
  syncMcpServer,
  updateMcpServer,
  updateMcpTool,
  type McpHeaderInput,
  type McpProfile,
  type McpServerRecord,
  type McpToolRecord,
  type VariableDefinition,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useUiStore } from "@/stores/ui";

interface ToolDraft {
  display_name: string;
  custom_name: string;
  custom_description: string;
  enabled: boolean;
  bindings: Array<{ parameter: string; source: string }>;
}

const ui = useUiStore();
const loading = ref(false);
const saving = ref(false);
const savingToolId = ref("");
const syncingId = ref("");

const viewMode = ref<"list" | "detail">("list");
const servers = ref<McpServerRecord[]>([]);
const tools = ref<McpToolRecord[]>([]);
const variables = ref<VariableDefinition[]>([]);
const selectedServerId = ref("");
const searchKeyword = ref("");
const toolSearch = ref("");
const openToolCards = ref<Record<string, boolean>>({});
const toolDrafts = reactive<Record<string, ToolDraft>>({});

const filteredServers = computed(() => {
  const q = searchKeyword.value.trim().toLowerCase();
  return servers.value
    .filter((s) => !q || `${s.name} ${s.endpoint_url}`.toLowerCase().includes(q))
    .map((server) => {
      const ownedTools = tools.value.filter((t) => t.server_id === server.id);
      const availableCount = ownedTools.filter((t) => t.available && t.enabled).length;
      const syncStatus =
        server.status !== "active"
          ? "已停用"
          : server.discovery_error
            ? "同步异常"
            : ownedTools.length > 0
              ? "已同步"
              : "待同步";
      return {
        ...server,
        toolCount: ownedTools.length,
        availableCount,
        syncStatus,
      };
    });
});

const selectedServer = computed(
  () => servers.value.find((s) => s.id === selectedServerId.value) ?? null,
);

const serverTools = computed(() =>
  selectedServer.value
    ? tools.value.filter((t) => t.server_id === selectedServer.value?.id)
    : [],
);

const filteredTools = computed(() => {
  const q = toolSearch.value.trim().toLowerCase();
  if (!q) return serverTools.value;
  return serverTools.value.filter((t) =>
    `${t.display_name} ${t.custom_name ?? ""} ${t.name} ${t.remote_name} ${t.custom_description} ${t.original_description}`
      .toLowerCase()
      .includes(q),
  );
});

const headerVariableOptions = computed(() => {
  const seen = new Set<string>();
  const options: Array<{ key: string; label: string }> = [];
  for (const row of serverForm.variableRows) {
    const k = row.key.trim();
    if (!k || seen.has(k)) continue;
    seen.add(k);
    options.push({ key: k, label: `${k} (服务变量)` });
  }
  for (const v of variables.value) {
    if (seen.has(v.key)) continue;
    seen.add(v.key);
    options.push({ key: v.key, label: `${v.key} (${v.name})` });
  }
  return options;
});

const toolVariableOptions = computed(() => {
  const seen = new Set<string>();
  const options: Array<{ key: string; label: string }> = [];
  for (const key of Object.keys(selectedServer.value?.variables ?? {})) {
    const trimmed = key.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    options.push({ key: trimmed, label: `${trimmed} (服务变量)` });
  }
  for (const v of variables.value) {
    if (seen.has(v.key)) continue;
    seen.add(v.key);
    options.push({ key: v.key, label: `${v.key} (${v.name})` });
  }
  return options;
});

function hydrateToolDrafts(toolList: McpToolRecord[], onlyToolId?: string): void {
  const targetToolId = typeof onlyToolId === "string" && onlyToolId ? onlyToolId : undefined;
  for (const tool of toolList) {
    if (targetToolId && tool.id !== targetToolId && toolDrafts[tool.id]) {
      continue;
    }
    toolDrafts[tool.id] = {
      display_name: tool.display_name,
      custom_name: tool.custom_name ?? "",
      custom_description: tool.custom_description,
      enabled: tool.enabled,
      bindings: Object.entries(tool.argument_bindings ?? {}).map(([parameter, source]) => ({
        parameter,
        source,
      })),
    };
  }
}

function resetToolDraft(tool: McpToolRecord): void {
  toolDrafts[tool.id] = {
    display_name: tool.display_name,
    custom_name: tool.custom_name ?? "",
    custom_description: tool.custom_description,
    enabled: tool.enabled,
    bindings: Object.entries(tool.argument_bindings ?? {}).map(([parameter, source]) => ({
      parameter,
      source,
    })),
  };
}

function schemaPropertiesFor(tool: McpToolRecord): string[] {
  const schema = tool.input_schema;
  if (!schema || typeof schema !== "object") return [];
  const props = (schema as { properties?: Record<string, unknown> }).properties;
  if (!props || typeof props !== "object") return [];
  return Object.keys(props);
}

function openServerDetail(server: McpServerRecord): void {
  selectedServerId.value = server.id;
  toolSearch.value = "";
  openToolCards.value = {};
  viewMode.value = "detail";
}

function backToList(): void {
  viewMode.value = "list";
}

function toggleToolCard(toolId: string): void {
  openToolCards.value[toolId] = !openToolCards.value[toolId];
}

function addBindingRow(toolId: string): void {
  toolDrafts[toolId]?.bindings.push({ parameter: "", source: "__omit__" });
}

function removeBindingRow(toolId: string, index: number): void {
  toolDrafts[toolId]?.bindings.splice(index, 1);
}

const serverDialogOpen = ref(false);
const editingServer = ref<McpServerRecord | null>(null);
const serverForm = reactive({
  name: "",
  endpoint_url: "",
  profile: "generic" as McpProfile,
  host: "",
  verify_tls: true,
  timeout_seconds: 60,
  refresh_interval_seconds: 60,
  status: "active" as "active" | "inactive",
  headers: [] as Array<{
    name: string;
    source: "static" | "variable";
    value: string;
    variable_key: string;
    has_value?: boolean;
  }>,
  variableRows: [] as Array<{ key: string; valueText: string }>,
});

const MCP_SERVICE_VAR_KEY_RE = /^mcp\.[a-z][a-z0-9_]{0,63}$/;

function formatServiceVariableValue(value: unknown): string {
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (
      trimmed === "true"
      || trimmed === "false"
      || trimmed === "null"
      || /^[\[{"]/.test(trimmed)
      || /^-?\d+(?:\.\d+)?$/.test(trimmed)
    ) {
      return JSON.stringify(value);
    }
    return value;
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value ?? "");
  }
}

function parseServiceVariableValue(raw: string): unknown {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (
    trimmed === "true"
    || trimmed === "false"
    || trimmed === "null"
    || /^[\[{"]/.test(trimmed)
    || /^-?\d+(?:\.\d+)?$/.test(trimmed)
  ) {
    try {
      return JSON.parse(trimmed);
    } catch {
      return raw;
    }
  }
  return raw;
}

async function load(onlyToolId?: string): Promise<void> {
  loading.value = true;
  try {
    const data = await getMcpPage();
    servers.value = data.servers ?? [];
    tools.value = data.tools ?? [];
    variables.value = data.variables ?? [];
    hydrateToolDrafts(tools.value, onlyToolId);
    if (viewMode.value === "detail" && !data.servers.some((s) => s.id === selectedServerId.value)) {
      viewMode.value = "list";
      selectedServerId.value = "";
    }
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载 MCP 服务失败",
    });
  } finally {
    loading.value = false;
  }
}

function openCreateServer(): void {
  editingServer.value = null;
  serverForm.name = "";
  serverForm.endpoint_url = "";
  serverForm.profile = "generic";
  serverForm.host = "";
  serverForm.verify_tls = true;
  serverForm.timeout_seconds = 60;
  serverForm.refresh_interval_seconds = 60;
  serverForm.status = "active";
  serverForm.headers = [];
  serverForm.variableRows = [];
  serverDialogOpen.value = true;
}

function openEditServer(server: McpServerRecord): void {
  editingServer.value = server;
  serverForm.name = server.name;
  serverForm.endpoint_url = server.endpoint_url;
  serverForm.profile = server.profile;
  serverForm.host = server.host;
  serverForm.verify_tls = server.verify_tls;
  serverForm.timeout_seconds = server.timeout_seconds;
  serverForm.refresh_interval_seconds = server.refresh_interval_seconds;
  serverForm.status = server.status;
  serverForm.headers = server.headers.map((h) => ({
    name: h.name,
    source: h.source,
    value: "",
    variable_key: h.variable_key,
    has_value: h.has_value,
  }));
  serverForm.variableRows = Object.entries(server.variables ?? {}).map(([key, value]) => ({
    key,
    valueText: formatServiceVariableValue(value),
  }));
  serverDialogOpen.value = true;
}

function addHeaderRow(): void {
  serverForm.headers.push({ name: "", source: "static", value: "", variable_key: "" });
}

function removeHeaderRow(index: number): void {
  serverForm.headers.splice(index, 1);
}

function addVariableRow(): void {
  serverForm.variableRows.push({ key: "mcp.", valueText: "" });
}

function removeVariableRow(index: number): void {
  serverForm.variableRows.splice(index, 1);
}

async function submitServer(): Promise<void> {
  if (!serverForm.name.trim() || !serverForm.endpoint_url.trim()) {
    ui.pushNotice({ tone: "danger", title: "请填写 MCP 服务名称与 Endpoint URL" });
    return;
  }
  const parsedVariables: Record<string, unknown> = {};
  for (const row of serverForm.variableRows) {
    const key = row.key.trim();
    if (!key && !row.valueText.trim()) continue;
    if (!MCP_SERVICE_VAR_KEY_RE.test(key)) {
      ui.pushNotice({
        tone: "danger",
        title: `服务变量 Key 格式无效：${key || "(空)"}，需使用 mcp.小写字母数字下划线`,
      });
      return;
    }
    if (key in parsedVariables) {
      ui.pushNotice({ tone: "danger", title: `服务变量 Key 重复：${key}` });
      return;
    }
    parsedVariables[key] = parseServiceVariableValue(row.valueText);
  }
  saving.value = true;
  try {
    const headers: McpHeaderInput[] = serverForm.headers
      .filter((h) => h.name.trim())
      .map((h) =>
        h.source === "variable"
          ? { name: h.name.trim(), source: "variable", variable_key: h.variable_key }
          : {
              name: h.name.trim(),
              source: "static",
              ...(h.value ? { value: h.value } : {}),
            },
      );
    const payload = {
      name: serverForm.name.trim(),
      endpoint_url: serverForm.endpoint_url.trim(),
      profile: serverForm.profile,
      host: serverForm.host.trim(),
      verify_tls: serverForm.verify_tls,
      timeout_seconds: serverForm.timeout_seconds,
      refresh_interval_seconds: serverForm.refresh_interval_seconds,
      status: serverForm.status,
      headers,
      variables: parsedVariables,
      version: editingServer.value?.version ?? 0,
    };
    const isEditing = Boolean(editingServer.value);
    if (editingServer.value) {
      await updateMcpServer(editingServer.value.id, payload);
    } else {
      await createMcpServer(payload);
    }
    serverDialogOpen.value = false;
    ui.pushNotice({ tone: "success", title: isEditing ? "MCP 服务已更新" : "MCP 服务已创建" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存 MCP 服务失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleSync(server: McpServerRecord): Promise<void> {
  syncingId.value = server.id;
  try {
    await syncMcpServer(server.id);
    ui.pushNotice({ tone: "success", title: `已同步「${server.name}」的工具列表` });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "同步 MCP 工具失败",
    });
  } finally {
    syncingId.value = "";
  }
}

async function handleDeleteServer(server: McpServerRecord): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除 MCP 服务「${server.name}」及其所有工具定义吗？`, "删除 MCP 服务", {
      type: "warning",
      confirmButtonText: "确认删除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  try {
    await deleteMcpServer(server.id, server.version);
    ui.pushNotice({ tone: "success", title: "MCP 服务已删除" });
    if (selectedServerId.value === server.id) {
      selectedServerId.value = "";
      viewMode.value = "list";
    }
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除 MCP 服务失败",
    });
  }
}

async function submitTool(tool: McpToolRecord): Promise<void> {
  const draft = toolDrafts[tool.id];
  if (!draft) return;
  savingToolId.value = tool.id;
  try {
    const argument_bindings: Record<string, string> = {};
    for (const row of draft.bindings) {
      if (row.parameter.trim() && row.source.trim()) {
        argument_bindings[row.parameter.trim()] = row.source.trim();
      }
    }
    await updateMcpTool(tool.id, {
      display_name: draft.display_name.trim(),
      custom_name: draft.custom_name.trim(),
      custom_description: draft.custom_description.trim(),
      argument_bindings,
      enabled: draft.enabled,
      version: tool.version,
    });
    ui.pushNotice({ tone: "success", title: `工具「${draft.display_name || tool.name}」配置已保存` });
    await load(tool.id);
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存工具配置失败",
    });
  } finally {
    savingToolId.value = "";
  }
}

onMounted(() => {
  void load();
});
</script>

<template>
  <!-- LIST MODE: Unified 12px Surface Card -->
  <div v-if="viewMode === 'list'" class="mcp-page" v-loading="loading">
    <div class="zz-table-card">
      <div class="zz-table-card-toolbar">
        <div class="mcp-toolbar-left">
          <strong class="mcp-toolbar-title">MCP 服务</strong>
          <span class="mcp-count">{{ servers.length }}</span>
          <el-input
            v-model="searchKeyword"
            :prefix-icon="Search"
            clearable
            placeholder="搜索服务名称或 Endpoint URL"
            style="width: 300px"
          />
        </div>
        <div class="mcp-list-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load()">刷新</el-button>
          <el-button type="primary" :icon="Plus" @click="openCreateServer">新增服务</el-button>
        </div>
      </div>

      <div class="zz-table-region">
      <el-table :data="filteredServers" height="100%" class="mcp-server-table" row-key="id">
        <el-table-column label="服务名称" min-width="280">
          <template #default="{ row }">
            <div class="mcp-server-identity">
              <button type="button" class="mcp-server-link" @click="openServerDetail(row)">
                {{ row.name }}
              </button>
              <div class="mcp-server-url" :title="row.endpoint_url">{{ row.endpoint_url }}</div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="服务类型" width="130">
          <template #default="{ row }">
            <el-tag effect="plain" type="info" size="small">
              {{ row.profile === "business_data" ? "业务数据 MCP" : "通用 MCP" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="工具统计" width="150">
          <template #default="{ row }">
            <strong>{{ row.toolCount }}</strong>
            <span class="muted"> 项 · {{ row.availableCount }} 项可用</span>
          </template>
        </el-table-column>
        <el-table-column label="启用状态" width="110">
          <template #default="{ row }">
            <span class="mcp-service-status" :class="{ inactive: row.status !== 'active' }">
              <i />{{ row.status === "active" ? "已启用" : "已停用" }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="同步状态" min-width="160">
          <template #default="{ row }">
            <el-tooltip :disabled="!row.discovery_error" :content="row.discovery_error" placement="top">
              <span :class="{ 'mcp-sync-error': row.discovery_error }">{{ row.syncStatus }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="260" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openServerDetail(row)">
              工具与配置<el-icon style="margin-left: 3px"><ArrowRight /></el-icon>
            </el-button>
            <el-button
              link
              type="primary"
              :loading="syncingId === row.id"
              @click="handleSync(row)"
            >
              同步
            </el-button>
            <el-button link type="primary" @click="openEditServer(row)">编辑</el-button>
            <el-button link type="danger" @click="handleDeleteServer(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty
            :description="searchKeyword.trim() ? '没有匹配的 MCP 服务' : '暂无 MCP 服务，点击右上角「新增服务」接入知识库、工单或业务系统'"
            :image-size="68"
          />
        </template>
      </el-table>
      </div>

      <footer class="zz-table-footer">
        <span>共 {{ filteredServers.length }} 个服务</span>
        <span>点击服务名称进入全页工具配置；工具授权请在「组织与授权 → 统一资源授权」中配置</span>
      </footer>
    </div>
  </div>

  <!-- DETAIL MODE: Full-Page Naturally Scrollable MCP Service & Tool Cards (ZERO Drawers) -->
  <div v-else-if="selectedServer" class="zz-flow-page mcp-detail-page" v-loading="loading">
    <header class="mcp-detail-topbar">
      <div class="mcp-detail-left">
        <el-button text :icon="ArrowLeft" @click="backToList">返回 MCP 服务</el-button>
        <span class="topbar-divider" />
        <div class="mcp-detail-title">
          <h3>{{ selectedServer.name }}</h3>
          <el-tag effect="plain" type="info" size="small">
            {{ selectedServer.profile === "business_data" ? "业务数据 MCP" : "通用 MCP" }}
          </el-tag>
          <span class="mcp-service-status" :class="{ inactive: selectedServer.status !== 'active' }">
            <i />{{ selectedServer.status === "active" ? "已启用" : "已停用" }}
          </span>
        </div>
      </div>
      <div class="mcp-detail-actions">
        <el-button :icon="Refresh" :loading="syncingId === selectedServer.id" @click="handleSync(selectedServer)">
          立即同步工具
        </el-button>
        <el-button :icon="Edit" @click="openEditServer(selectedServer)">编辑连接设置</el-button>
        <el-button type="danger" plain :icon="Delete" @click="handleDeleteServer(selectedServer)">删除</el-button>
      </div>
    </header>

    <div class="zz-flow-body">
      <!-- Service Connection Summary Strip -->
      <div class="mcp-summary-strip">
        <div class="summary-item">
          <small>Endpoint URL</small>
          <code>{{ selectedServer.endpoint_url }}</code>
        </div>
        <div class="summary-item">
          <small>请求超时 / 巡检间隔</small>
          <span>{{ selectedServer.timeout_seconds }}s / {{ selectedServer.refresh_interval_seconds }}s</span>
        </div>
        <div class="summary-item">
          <small>请求头规则</small>
          <span>{{ selectedServer.headers.length }} 条</span>
        </div>
        <div class="summary-item">
          <small>已发现工具</small>
          <span><strong>{{ serverTools.length }}</strong> 项</span>
        </div>
      </div>

      <el-alert
        v-if="selectedServer.discovery_error"
        type="warning"
        show-icon
        :closable="false"
        :title="`最近同步异常：${selectedServer.discovery_error}`"
      />

      <div class="detail-tools-toolbar">
        <el-input
          v-model="toolSearch"
          :prefix-icon="Search"
          clearable
          placeholder="搜索工具名称、远端名或描述..."
          style="width: 340px"
        />
        <span class="muted">共 {{ filteredTools.length }} 项工具 · 点击任意卡片展开内联配置</span>
      </div>

      <div v-if="filteredTools.length === 0" class="empty-tools-card">
        <el-empty
          :description="toolSearch.trim() ? '未找到匹配的工具' : '该服务尚未发现工具，请点击右上角「立即同步工具」。'"
          :image-size="68"
        />
      </div>

      <!-- Naturally Scrollable Inline Tool Cards -->
      <div v-else class="tool-cards-list">
        <article
          v-for="tool in filteredTools"
          :key="tool.id"
          class="tool-card"
          :class="{ expanded: Boolean(openToolCards[tool.id]) }"
        >
          <header class="tool-card-head" @click="toggleToolCard(tool.id)">
            <div class="tool-card-head-left">
              <button type="button" class="tool-expand-icon" :aria-label="openToolCards[tool.id] ? '收起' : '展开'">
                <el-icon><ArrowUp v-if="openToolCards[tool.id]" /><ArrowDown v-else /></el-icon>
              </button>
              <div class="tool-card-identity">
                <div class="tool-card-title-row">
                  <strong>{{ tool.display_name || tool.custom_name || tool.remote_name }}</strong>
                  <code class="mono-pill">{{ tool.custom_name || tool.name }}</code>
                  <span v-if="tool.custom_name" class="muted">远端：{{ tool.remote_name }}</span>
                </div>
                <p class="tool-card-desc">
                  {{ tool.custom_description || tool.original_description || "远端未提供工具说明" }}
                </p>
              </div>
            </div>
            <div class="tool-card-head-right" @click.stop>
              <el-space wrap :size="6">
                <el-tag
                  v-for="(val, key) in tool.argument_bindings"
                  :key="key"
                  size="small"
                  :type="val === '__omit__' ? 'warning' : 'primary'"
                  effect="light"
                >
                  {{ key }} → {{ val === "__omit__" ? "屏蔽" : val }}
                </el-tag>
              </el-space>
              <el-tag
                v-if="tool.configuration_error"
                type="danger"
                effect="light"
                size="small"
              >
                配置异常
              </el-tag>
              <el-tag
                :type="tool.enabled && tool.available ? 'success' : 'info'"
                effect="light"
                size="small"
              >
                {{ !tool.available ? "远端下线" : tool.enabled ? "已启用" : "已停用" }}
              </el-tag>
              <el-button link type="primary" @click="toggleToolCard(tool.id)">
                {{ openToolCards[tool.id] ? "收起" : "配置" }}
              </el-button>
            </div>
          </header>

          <el-alert
            v-if="tool.configuration_error"
            type="error"
            :title="tool.configuration_error"
            :closable="false"
            show-icon
            style="width: auto; margin: 0 16px 12px"
          />

          <div v-if="openToolCards[tool.id] && toolDrafts[tool.id]" class="tool-card-body">
            <el-form label-position="top">
              <el-row :gutter="16">
                <el-col :span="9">
                  <el-form-item label="显示名称">
                    <el-input v-model="toolDrafts[tool.id]!.display_name" placeholder="管理后台展示名称" />
                  </el-form-item>
                </el-col>
                <el-col :span="9">
                  <el-form-item label="自定义工具名（模型可见名，留空沿用默认）">
                    <el-input v-model="toolDrafts[tool.id]!.custom_name" placeholder="例如：kb_search" />
                  </el-form-item>
                </el-col>
                <el-col :span="6">
                  <el-form-item label="启用状态">
                    <el-switch v-model="toolDrafts[tool.id]!.enabled" active-text="启用" inactive-text="停用" />
                  </el-form-item>
                </el-col>
              </el-row>

              <el-form-item label="自定义工具描述（覆盖远端 description，留空则沿用远端原始说明）">
                <el-input
                  v-model="toolDrafts[tool.id]!.custom_description"
                  type="textarea"
                  :rows="3"
                  :placeholder="tool.original_description || '输入给模型阅读的工具说明'"
                />
              </el-form-item>

              <div class="sub-header">
                <span>参数注入 / 屏蔽规则（从模型 Schema 中隐藏并由服务端自动填充或彻底屏蔽）</span>
                <el-button size="small" :icon="Plus" @click="addBindingRow(tool.id)">添加规则</el-button>
              </div>

              <div v-if="toolDrafts[tool.id]!.bindings.length === 0" class="muted" style="margin-bottom: 12px">
                当前所有参数均由模型自行提供。
              </div>

              <div v-for="(binding, idx) in toolDrafts[tool.id]!.bindings" :key="idx" class="header-row">
                <el-select
                  v-model="binding.parameter"
                  filterable
                  allow-create
                  placeholder="参数名或路径（如 filters.flag）"
                  style="width: 240px"
                >
                  <el-option v-for="prop in schemaPropertiesFor(tool)" :key="prop" :value="prop" :label="prop" />
                </el-select>
                <el-select v-model="binding.source" filterable allow-create placeholder="变量或屏蔽" style="flex: 1">
                  <el-option value="__omit__" label="__omit__（彻底屏蔽，不暴露给模型）" />
                  <el-option v-for="opt in toolVariableOptions" :key="opt.key" :value="opt.key" :label="opt.label" />
                </el-select>
                <el-button link type="danger" :icon="Delete" @click="removeBindingRow(tool.id, idx)" />
              </div>
            </el-form>

            <footer class="tool-card-footer">
              <span class="muted">远端原始名：<code>{{ tool.remote_name }}</code></span>
              <div class="tool-card-footer-actions">
                <el-button size="small" @click="resetToolDraft(tool)">重置</el-button>
                <el-button
                  size="small"
                  type="primary"
                  :icon="Check"
                  :loading="savingToolId === tool.id"
                  @click="submitTool(tool)"
                >
                  保存工具配置
                </el-button>
              </div>
            </footer>
          </div>
        </article>
      </div>
    </div>
  </div>

  <!-- Server Create / Edit Centered Modal -->
  <el-dialog
    v-model="serverDialogOpen"
    :title="editingServer ? '编辑 MCP 服务' : '新增 MCP 服务'"
    width="680px"
    align-center
    destroy-on-close
  >
    <el-form label-position="top">
      <el-row :gutter="14">
        <el-col :span="14">
          <el-form-item label="服务名称" required>
            <el-input v-model="serverForm.name" placeholder="例如：企业知识库 MCP" />
          </el-form-item>
        </el-col>
        <el-col :span="10">
          <el-form-item label="服务类型">
            <el-select v-model="serverForm.profile" :disabled="Boolean(editingServer)" style="width: 100%">
              <el-option value="generic" label="通用 MCP 服务" />
              <el-option value="business_data" label="业务数据查询 MCP" />
            </el-select>
          </el-form-item>
        </el-col>
      </el-row>

      <el-form-item label="Streamable HTTP Endpoint URL" required>
        <el-input v-model="serverForm.endpoint_url" placeholder="https://mcp.example.internal/mcp" />
      </el-form-item>

      <el-row :gutter="14">
        <el-col :span="8">
          <el-form-item label="Host Header（可选）">
            <el-input v-model="serverForm.host" placeholder="留空默认跟随 URL" />
          </el-form-item>
        </el-col>
        <el-col :span="8">
          <el-form-item label="超时时间（秒）">
            <el-input-number v-model="serverForm.timeout_seconds" :min="5" :max="300" style="width: 100%" />
          </el-form-item>
        </el-col>
        <el-col :span="8">
          <el-form-item label="巡检间隔（秒）">
            <el-input-number v-model="serverForm.refresh_interval_seconds" :min="15" :max="3600" style="width: 100%" />
          </el-form-item>
        </el-col>
      </el-row>

      <el-row :gutter="14">
        <el-col :span="12">
          <el-form-item label="启用状态">
            <el-radio-group v-model="serverForm.status">
              <el-radio-button value="active">启用</el-radio-button>
              <el-radio-button value="inactive">停用</el-radio-button>
            </el-radio-group>
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <el-form-item label="TLS 证书校验">
            <el-switch v-model="serverForm.verify_tls" active-text="开启校验" inactive-text="跳过校验" />
          </el-form-item>
        </el-col>
      </el-row>

      <div class="sub-header">
        <span>自定义请求头（支持静态密文或变量绑定）</span>
        <el-button size="small" :icon="Plus" @click="addHeaderRow">添加请求头</el-button>
      </div>
      <div v-for="(h, idx) in serverForm.headers" :key="idx" class="header-row">
        <el-input v-model="h.name" placeholder="Header 名称，如 Authorization" style="width: 180px" />
        <el-select v-model="h.source" style="width: 110px">
          <el-option value="static" label="静态值" />
          <el-option value="variable" label="变量" />
        </el-select>
        <el-input
          v-if="h.source === 'static'"
          v-model="h.value"
          type="password"
          show-password
          :placeholder="h.has_value ? '留空保持原密文不变' : '输入静态请求头值'"
          style="flex: 1"
        />
        <el-select
          v-else
          v-model="h.variable_key"
          filterable
          allow-create
          default-first-option
          placeholder="选择或输入变量（支持 mcp.*）"
          style="flex: 1"
        >
          <el-option v-for="v in headerVariableOptions" :key="v.key" :value="v.key" :label="v.label" />
        </el-select>
        <el-button link type="danger" :icon="Delete" @click="removeHeaderRow(idx)" />
      </div>

      <div class="sub-header" style="margin-top: 16px">
        <span>服务变量（mcp.*，供请求头或工具参数绑定）</span>
        <el-button size="small" :icon="Plus" @click="addVariableRow">添加服务变量</el-button>
      </div>
      <div v-for="(v, idx) in serverForm.variableRows" :key="`var-${idx}`" class="header-row">
        <el-input v-model="v.key" placeholder="例如：mcp.api_version" style="width: 220px" />
        <el-input v-model="v.valueText" placeholder="字符串或 JSON 值（如 123 / true / {&quot;k&quot;:&quot;v&quot;}）" style="flex: 1" />
        <el-button link type="danger" :icon="Delete" @click="removeVariableRow(idx)" />
      </div>
    </el-form>

    <template #footer>
      <el-button @click="serverDialogOpen = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submitServer">保存服务</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.mcp-page {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  padding: 0;
  background: transparent;
}

.mcp-toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.mcp-toolbar-title {
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-primary);
}

.mcp-list-heading,
.mcp-list-actions,
.mcp-list-toolbar,
.mcp-list-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.mcp-list-heading {
  margin-bottom: 18px;
  flex-wrap: wrap;
}

.mcp-list-heading h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.mcp-list-heading p,
.mcp-list-footer {
  margin: 0;
  font-size: 12px;
  color: var(--text-tertiary);
}

.mcp-list-footer {
  margin-top: 12px;
}

.mcp-count {
  border-radius: 6px;
  background: var(--bg-muted);
  padding: 2px 8px;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.mcp-list-actions {
  gap: 8px;
}

.mcp-list-toolbar {
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.mcp-server-identity {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 2px 0;
  min-width: 0;
}

.mcp-server-link {
  border: 0;
  background: transparent;
  padding: 0;
  text-align: left;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--text-primary);
  cursor: pointer;
}

.mcp-server-link:hover {
  color: var(--accent);
}

.mcp-server-url {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mcp-service-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--success);
}

.mcp-service-status i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
}

.mcp-service-status.inactive {
  color: var(--text-tertiary);
}

.mcp-service-status.inactive i {
  background: var(--text-tertiary);
}

.mcp-sync-error {
  color: var(--danger);
  font-weight: 560;
}

/* Detail Full-Page View */
.mcp-detail-topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 60px;
  padding: 10px 28px;
  border-bottom: 1px solid var(--border-weak);
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(8px);
}

.mcp-detail-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.topbar-divider {
  width: 1px;
  height: 18px;
  background: var(--border-weak);
}

.mcp-detail-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.mcp-detail-title h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.mcp-detail-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.mcp-summary-strip {
  display: grid;
  grid-template-columns: minmax(0, 2fr) repeat(3, minmax(120px, 1fr));
  gap: 16px;
  padding: 16px 20px;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
}

.summary-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.summary-item small {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.summary-item code {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.summary-item span {
  font-size: 13.5px;
  color: var(--text-primary);
}

.detail-tools-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.empty-tools-card {
  padding: 36px 20px;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
}

.tool-cards-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.tool-card {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  overflow: hidden;
  transition: border-color 140ms ease;
}

.tool-card.expanded {
  border-color: #b8c1f2;
}

.tool-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 15px 18px;
  cursor: pointer;
}

.tool-card-head:hover {
  background: #fafbfe;
}

.tool-card-head-left {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
  flex: 1;
}

.tool-expand-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  border: 1px solid var(--border-weak);
  border-radius: 6px;
  background: var(--bg-panel);
  color: var(--text-secondary);
  cursor: pointer;
  flex-shrink: 0;
}

.tool-card-identity {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.tool-card-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.tool-card-title-row strong {
  font-size: 14px;
  font-weight: 660;
  color: var(--text-primary);
}

.tool-card-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tool-card-head-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.tool-card-body {
  padding: 18px 20px 16px;
  border-top: 1px solid var(--border-weak);
  background: #fcfdff;
}

.tool-card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #eef1f7;
}

.tool-card-footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sub-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 10px 0 10px;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--text-secondary);
}

.header-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.mono-pill {
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--bg-muted);
  color: var(--accent-strong);
  font-family: var(--font-mono);
  font-size: 12px;
}

.muted {
  color: var(--text-tertiary);
  font-size: 12px;
}

@media (max-width: 960px) {
  .mcp-summary-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
