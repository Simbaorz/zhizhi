<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CopyDocument,
  Cpu,
  Delete,
  Edit,
  MoreFilled,
  Plus,
  Refresh,
  Search,
  Setting,
  View,
} from "@element-plus/icons-vue";
import { ElMessageBox } from "element-plus";
import { storeToRefs } from "pinia";

import {
  cloneAgent,
  createAgent,
  deleteAgent,
  getPromptCatalog,
  getPromptLibrary,
  listAgentsPage,
  previewAgentPrompt,
  previewPromptTemplate,
  saveDefaultAgent,
  updateAgent,
  type AgentPageResponse,
  type ManagedAgentConfig,
  type ManagedAgentView,
  type PromptPreviewResponse,
  type SubAgentDefinition,
  type SystemPromptDefinition,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { useScopeStore } from "@/stores/scope";
import { useUiStore } from "@/stores/ui";
import { scopeKey } from "@/utils/scope";

const authStore = useAuthStore();
const scopeStore = useScopeStore();
const ui = useUiStore();
const { selectedScope, nodes: scopeNodes, currentTenantId } = storeToRefs(scopeStore);

const viewMode = ref<"list" | "detail">("list");
const selectedMember = ref<"main" | number>("main");
const searchKeyword = ref("");

const tenantScopeOptions = computed(() => {
  const tid = currentTenantId.value;
  const list = scopeNodes.value.filter(
    (node) => !tid || node.scope.scope_tenant_id === tid,
  );
  return list.map((node) => ({
    key: scopeKey(node.scope),
    label: node.label,
    scopeType: node.scope.scope_type,
    scope: node.scope,
  }));
});

const selectedScopeKey = computed({
  get: () => (selectedScope.value ? scopeKey(selectedScope.value) : ""),
  set: (value: string) => {
    const matched = tenantScopeOptions.value.find((item) => item.key === value);
    if (matched) {
      scopeStore.setSelectedScope(matched.scope);
    }
  },
});

const loading = ref(false);
const saving = ref(false);
const pageData = ref<AgentPageResponse | null>(null);

const defaultDialogOpen = ref(false);
const defaultMode = ref<"inherit" | "configured">("configured");
const defaultAgentId = ref("");

const editingAgent = ref<ManagedAgentView | null>(null);

function emptyToolGroups(isSubagent = false): Record<string, boolean> {
  return {
    workspace: true,
    skill: true,
    ask_user: !isSubagent,
    business_data: true,
    subagent: !isSubagent,
  };
}

const form = reactive({
  agent_key: "",
  name: "",
  description: "",
  status: "active" as "active" | "inactive",
  grant_to_owner: true,
  include_descendants: true,
  prompt_id: "",
  model_id: "",
  vision_model_id: "",
  auto_title_enabled: true,
  title_model_id: "",
  max_iterations: 50,
  max_delegations: 8,
  tool_groups: emptyToolGroups(false),
  tools_mode: "all" as "all" | "selected",
  tool_names: [] as string[],
  mcp_mode: "all" as "all" | "selected",
  mcp_tool_ids: [] as string[],
  skills_mode: "all" as "all" | "selected",
  skill_asset_keys: [] as string[],
  startup_skill_asset_key: "",
  show_scene: true,
  show_skill: true,
  show_subagent: true,
  subagents: [] as SubAgentDefinition[],
});

const cloneDialogOpen = ref(false);
const cloningSource = ref<ManagedAgentView | null>(null);
const cloneForm = reactive({
  agent_key: "",
  name: "",
  grant_to_owner: true,
  include_descendants: true,
});

// Prompt preview dialog
const previewDialogOpen = ref(false);
const previewLoading = ref(false);
const previewPromptTitle = ref("");
const previewResult = ref<PromptPreviewResponse | null>(null);
const cachedPrompts = ref<SystemPromptDefinition[]>([]);

const filteredAgents = computed(() => {
  const list = pageData.value?.agents ?? [];
  const q = searchKeyword.value.trim().toLowerCase();
  if (!q) return list;
  return list.filter(
    (item) =>
      item.name.toLowerCase().includes(q)
      || item.agent_key.toLowerCase().includes(q)
      || item.description.toLowerCase().includes(q),
  );
});

const activeAgents = computed(() =>
  (pageData.value?.agents ?? []).filter((a) => a.status === "active"),
);

const visionModels = computed(() =>
  (pageData.value?.options.models ?? []).filter((m) => m.support_vision),
);

const modelNameMap = computed(() => {
  const map = new Map<string, string>();
  for (const m of pageData.value?.options.models ?? []) {
    map.set(m.id, m.name || m.model_name);
  }
  return map;
});

const promptNameMap = computed(() => {
  const map = new Map<string, string>();
  for (const p of pageData.value?.options.prompts ?? []) {
    map.set(p.id, p.name);
  }
  return map;
});

const effectiveDefaultAgentId = computed(() => {
  const slot = pageData.value?.default_agent;
  if (!slot) return "";
  return slot.effective_agent_id || slot.agent_id || "";
});

const effectiveDefaultAgentName = computed(() => {
  const slot = pageData.value?.default_agent;
  const id = effectiveDefaultAgentId.value;
  if (!id) return "未指定";
  const found = pageData.value?.agents.find((a) => a.id === id);
  if (!found) return "已继承上级默认";
  return slot?.mode === "inherit" ? `${found.name}（继承上级）` : found.name;
});

const canManageCurrentScope = computed(() => Boolean(pageData.value?.can_edit));
const canEditCurrentAgent = computed(() =>
  editingAgent.value ? editingAgent.value.can_edit : canManageCurrentScope.value,
);

const activeSubagent = computed<SubAgentDefinition | null>(() => {
  if (typeof selectedMember.value !== "number") return null;
  return form.subagents[selectedMember.value] ?? null;
});

const mainStartupSkillOptions = computed(() => {
  const skills = pageData.value?.options.skills ?? [];
  if (form.skills_mode === "selected") {
    const allowed = new Set(form.skill_asset_keys);
    return skills.filter((s) => allowed.has(s.asset_key));
  }
  return skills;
});

const subStartupSkillOptions = computed(() => {
  const skills = pageData.value?.options.skills ?? [];
  const sub = activeSubagent.value;
  if (sub && sub.skills_mode === "selected") {
    const allowed = new Set(sub.skill_asset_keys);
    return skills.filter((s) => allowed.has(s.asset_key));
  }
  return skills;
});

function syncMainStartupSkill(): void {
  if (
    form.skills_mode === "selected"
    && form.startup_skill_asset_key
    && !form.skill_asset_keys.includes(form.startup_skill_asset_key)
  ) {
    form.startup_skill_asset_key = "";
  }
}

function syncSubStartupSkill(): void {
  const sub = activeSubagent.value;
  if (
    sub
    && sub.skills_mode === "selected"
    && sub.startup_skill_asset_key
    && !sub.skill_asset_keys.includes(sub.startup_skill_asset_key)
  ) {
    sub.startup_skill_asset_key = "";
  }
}

const mainToolGroupItems = [
  { key: "workspace", title: "工作区只读检索", desc: "允许智能体读取业务场景 Wiki 与共享文档目录" },
  { key: "skill", title: "技能加载 (Skill)", desc: "按需动态加载已配置的领域技能与 SOP 指引" },
  { key: "business_data", title: "业务数据查询", desc: "通过授权的只读数据源执行安全 SQL 分析" },
  { key: "ask_user", title: "主动向用户提问", desc: "信息不明确时暂停推理并向用户发起澄清问答" },
  { key: "subagent", title: "子智能体委派", desc: "将专项子任务委派给下方绑定的私有子智能体" },
] as const;

const subToolGroupItems = [
  { key: "workspace", title: "工作区只读检索", desc: "允许子智能体读取业务场景知识库文件" },
  { key: "skill", title: "技能加载 (Skill)", desc: "允许子智能体加载技能指令" },
  { key: "business_data", title: "业务数据查询", desc: "允许子智能体查询已授权的业务数据源" },
] as const;

function modelLabel(modelId: string): string {
  if (!modelId) return "未绑定模型";
  return modelNameMap.value.get(modelId) ?? modelId;
}

function promptLabel(promptId: string): string {
  if (!promptId) return "未绑定提示词";
  return promptNameMap.value.get(promptId) ?? promptId;
}

function isDefaultAgent(agentId: string): boolean {
  return Boolean(agentId) && effectiveDefaultAgentId.value === agentId;
}

let loadRequestSeq = 0;

async function load(): Promise<void> {
  const reqId = ++loadRequestSeq;
  if (!selectedScope.value) {
    pageData.value = null;
    return;
  }
  loading.value = true;
  try {
    const data = await listAgentsPage(selectedScope.value);
    if (reqId !== loadRequestSeq) return;
    pageData.value = data;
    defaultMode.value =
      selectedScope.value?.scope_type === "tenant" ? "configured" : data.default_agent.mode;
    defaultAgentId.value = data.default_agent.agent_id;
  } catch (err) {
    if (reqId !== loadRequestSeq) return;
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载智能体列表失败",
    });
  } finally {
    if (reqId === loadRequestSeq) {
      loading.value = false;
    }
  }
}

watch(
  () => selectedScope.value,
  () => {
    viewMode.value = "list";
    editingAgent.value = null;
    void load();
  },
  { immediate: true, deep: true },
);

function openCreate(): void {
  editingAgent.value = null;
  const firstPrompt = pageData.value?.options.prompts[0]?.id ?? "";
  const firstModel = pageData.value?.options.models[0]?.id ?? "";
  form.agent_key = "";
  form.name = "";
  form.description = "";
  form.status = "active";
  form.grant_to_owner = true;
  form.include_descendants = true;
  form.prompt_id = firstPrompt;
  form.model_id = firstModel;
  form.vision_model_id = "";
  form.auto_title_enabled = true;
  form.title_model_id = "";
  form.max_iterations = 50;
  form.max_delegations = 8;
  form.tool_groups = emptyToolGroups(false);
  form.tools_mode = "all";
  form.tool_names = [];
  form.mcp_mode = "all";
  form.mcp_tool_ids = [];
  form.skills_mode = "all";
  form.skill_asset_keys = [];
  form.startup_skill_asset_key = "";
  form.show_scene = true;
  form.show_skill = true;
  form.show_subagent = true;
  form.subagents = [];
  selectedMember.value = "main";
  viewMode.value = "detail";
}

function openEdit(agent: ManagedAgentView): void {
  editingAgent.value = agent;
  const main = agent.config.main;
  form.agent_key = agent.agent_key;
  form.name = agent.name;
  form.description = agent.description;
  form.status = agent.status;
  form.prompt_id = main.prompt_id;
  form.model_id = main.model_id;
  form.vision_model_id = main.vision_model_id;
  form.auto_title_enabled = main.auto_title_enabled;
  form.title_model_id = main.title_model_id;
  form.max_iterations = main.max_iterations;
  form.max_delegations = agent.config.max_delegations;
  form.tool_groups = { ...emptyToolGroups(false), ...main.tool_groups };
  form.tools_mode = main.tools_mode;
  form.tool_names = [...main.tool_names];
  form.mcp_mode = main.mcp_mode;
  form.mcp_tool_ids = [...main.mcp_tool_ids];
  form.skills_mode = main.skills_mode;
  form.skill_asset_keys = [...main.skill_asset_keys];
  form.startup_skill_asset_key = main.startup_skill_asset_key;
  form.show_scene = main.slash_menu.show_scene;
  form.show_skill = main.slash_menu.show_skill;
  form.show_subagent = main.slash_menu.show_subagent;
  form.subagents = agent.config.subagents.map((s) => ({
    ...s,
    tool_groups: { ...emptyToolGroups(true), ...s.tool_groups },
    tool_names: [...s.tool_names],
    mcp_tool_ids: [...s.mcp_tool_ids],
    skill_asset_keys: [...s.skill_asset_keys],
  }));
  selectedMember.value = "main";
  viewMode.value = "detail";
}

function backToList(): void {
  viewMode.value = "list";
  editingAgent.value = null;
}

function addSubagent(): void {
  form.subagents.push({
    agent_key: `sub_${form.subagents.length + 1}`,
    name: `子智能体 ${form.subagents.length + 1}`,
    description: "",
    prompt_id: form.prompt_id || pageData.value?.options.prompts[0]?.id || "",
    model_id: form.model_id || pageData.value?.options.models[0]?.id || "",
    enabled: true,
    tool_groups: emptyToolGroups(true),
    tools_mode: "all",
    tool_names: [],
    mcp_mode: "all",
    mcp_tool_ids: [],
    skills_mode: "all",
    skill_asset_keys: [],
    startup_skill_asset_key: "",
    max_iterations: 30,
    timeout_seconds: 180,
  });
  selectedMember.value = form.subagents.length - 1;
}

function removeSubagent(index: number): void {
  form.subagents.splice(index, 1);
  if (selectedMember.value === index) {
    selectedMember.value = "main";
  } else if (typeof selectedMember.value === "number" && selectedMember.value > index) {
    selectedMember.value -= 1;
  }
}

function buildConfig(): ManagedAgentConfig {
  return {
    main: {
      prompt_id: form.prompt_id,
      model_id: form.model_id,
      vision_model_id: form.vision_model_id,
      auto_title_enabled: form.auto_title_enabled,
      title_model_id: form.title_model_id,
      tool_groups: { ...form.tool_groups },
      tools_mode: form.tools_mode,
      tool_names: form.tools_mode === "selected" ? [...form.tool_names] : [],
      mcp_mode: form.mcp_mode,
      mcp_tool_ids: form.mcp_mode === "selected" ? [...form.mcp_tool_ids] : [],
      skills_mode: form.skills_mode,
      skill_asset_keys: form.skills_mode === "selected" ? [...form.skill_asset_keys] : [],
      startup_skill_asset_key: form.startup_skill_asset_key,
      max_iterations: form.max_iterations,
      slash_menu: {
        show_scene: form.show_scene,
        show_skill: form.show_skill,
        show_subagent: form.show_subagent,
      },
    },
    subagents: form.subagents.map((child) => ({
      ...child,
      agent_key: child.agent_key.trim(),
      name: child.name.trim(),
      description: child.description.trim(),
      tool_names: child.tools_mode === "selected" ? [...child.tool_names] : [],
      mcp_tool_ids: child.mcp_mode === "selected" ? [...child.mcp_tool_ids] : [],
      skill_asset_keys: child.skills_mode === "selected" ? [...child.skill_asset_keys] : [],
      tool_groups: {
        workspace: Boolean(child.tool_groups.workspace),
        skill: Boolean(child.tool_groups.skill),
        ask_user: false,
        business_data: Boolean(child.tool_groups.business_data),
        subagent: false,
      },
    })),
    max_delegations: form.max_delegations,
  };
}

async function submitAgent(): Promise<void> {
  if (!selectedScope.value) return;
  if (!form.name.trim() || !form.prompt_id || !form.model_id) {
    ui.pushNotice({ tone: "danger", title: "请填写智能体名称，并选择主模型与系统提示词" });
    return;
  }
  saving.value = true;
  try {
    const config = buildConfig();
    if (editingAgent.value) {
      const updated = await updateAgent(editingAgent.value.id, {
        name: form.name.trim(),
        description: form.description.trim(),
        status: form.status,
        config,
        version: editingAgent.value.version,
      });
      ui.pushNotice({ tone: "success", title: "智能体配置已保存，运行态将按快照周期自动热更新" });
      await load();
      const refreshed = pageData.value?.agents.find((item) => item.id === updated.id);
      if (refreshed) {
        openEdit(refreshed);
      } else {
        viewMode.value = "list";
      }
    } else {
      if (!form.agent_key.trim()) {
        ui.pushNotice({ tone: "danger", title: "请填写智能体调用标识（agent_key）" });
        return;
      }
      const created = await createAgent(selectedScope.value.scope_tenant_id, {
        scope_type: selectedScope.value.scope_type,
        organization_unit_id: selectedScope.value.scope_organization_unit_id,
        agent_key: form.agent_key.trim(),
        name: form.name.trim(),
        description: form.description.trim(),
        status: form.status,
        config,
        grant_to_owner: form.status === "active" && form.grant_to_owner,
        include_descendants: form.include_descendants,
      });
      ui.pushNotice({ tone: "success", title: "主智能体已创建" });
      await load();
      const refreshed = pageData.value?.agents.find((item) => item.id === created.id);
      if (refreshed) {
        openEdit(refreshed);
      } else {
        viewMode.value = "list";
      }
    }
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存智能体失败",
    });
  } finally {
    saving.value = false;
  }
}

function openClone(agent: ManagedAgentView): void {
  cloningSource.value = agent;
  cloneForm.agent_key = `${agent.agent_key}_copy`;
  cloneForm.name = `${agent.name}（副本）`;
  cloneForm.grant_to_owner = true;
  cloneForm.include_descendants = true;
  cloneDialogOpen.value = true;
}

async function submitClone(): Promise<void> {
  if (!cloningSource.value || !selectedScope.value) return;
  saving.value = true;
  try {
    const created = await cloneAgent(cloningSource.value.id, {
      scope_type: selectedScope.value.scope_type,
      organization_unit_id: selectedScope.value.scope_organization_unit_id,
      agent_key: cloneForm.agent_key.trim(),
      name: cloneForm.name.trim(),
      grant_to_owner: cloneForm.grant_to_owner,
      include_descendants: cloneForm.include_descendants,
    });
    cloneDialogOpen.value = false;
    ui.pushNotice({ tone: "success", title: "已克隆智能体到当前组织" });
    await load();
    const refreshed = pageData.value?.agents.find((item) => item.id === created.id);
    if (refreshed) {
      openEdit(refreshed);
    }
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "克隆智能体失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleDelete(agent: ManagedAgentView): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除主智能体「${agent.name}」吗？`, "删除智能体", {
      type: "warning",
      confirmButtonText: "确认删除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  try {
    await deleteAgent(agent.id, agent.version);
    ui.pushNotice({ tone: "success", title: "智能体已删除" });
    if (editingAgent.value?.id === agent.id) {
      viewMode.value = "list";
      editingAgent.value = null;
    }
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除智能体失败",
    });
  }
}

function openDefaultDialog(): void {
  if (pageData.value) {
    defaultMode.value =
      selectedScope.value?.scope_type === "tenant" ? "configured" : pageData.value.default_agent.mode;
    defaultAgentId.value = pageData.value.default_agent.agent_id;
  }
  defaultDialogOpen.value = true;
}

async function quickSetDefault(agent: ManagedAgentView): Promise<void> {
  defaultMode.value = "configured";
  defaultAgentId.value = agent.id;
  await handleSaveDefault();
}

async function handleSaveDefault(): Promise<void> {
  if (!selectedScope.value || !pageData.value) return;
  const effectiveMode =
    selectedScope.value.scope_type === "tenant" ? "configured" : defaultMode.value;
  saving.value = true;
  try {
    await saveDefaultAgent(selectedScope.value.scope_tenant_id, {
      scope_type: selectedScope.value.scope_type,
      organization_unit_id: selectedScope.value.scope_organization_unit_id,
      mode: effectiveMode,
      agent_id: effectiveMode === "inherit" ? "" : defaultAgentId.value,
      version: pageData.value.default_agent.version,
    });
    defaultDialogOpen.value = false;
    ui.pushNotice({ tone: "success", title: "默认主智能体已保存" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存默认智能体失败",
    });
  } finally {
    saving.value = false;
  }
}

function handleCardCommand(command: string, agent: ManagedAgentView): void {
  if (command === "edit") openEdit(agent);
  else if (command === "default") void quickSetDefault(agent);
  else if (command === "clone") openClone(agent);
  else if (command === "delete") void handleDelete(agent);
}

async function openPromptPreview(promptId: string, subagentKey?: string): Promise<void> {
  if (!promptId) return;
  if (!authStore.isSuper) {
    if (!editingAgent.value) {
      ui.pushNotice({ tone: "info", title: "请先保存智能体后再预览系统提示词" });
      return;
    }
    const savedPromptIds = new Set<string>([
      editingAgent.value.config.main.prompt_id,
      ...editingAgent.value.config.subagents.map((s) => s.prompt_id),
    ]);
    if (!savedPromptIds.has(promptId)) {
      ui.pushNotice({ tone: "info", title: "当前仅支持预览已保存的主/子智能体提示词，请先保存变更" });
      return;
    }
    previewDialogOpen.value = true;
    previewLoading.value = true;
    previewResult.value = null;
    previewPromptTitle.value = promptLabel(promptId);
    try {
      previewResult.value = await previewAgentPrompt(
        editingAgent.value.id,
        {},
        promptId,
        subagentKey,
      );
    } catch (err) {
      ui.pushNotice({
        tone: "danger",
        title: err instanceof ApiError ? err.message : "加载提示词预览失败",
      });
    } finally {
      previewLoading.value = false;
    }
    return;
  }
  previewDialogOpen.value = true;
  previewLoading.value = true;
  previewResult.value = null;
  previewPromptTitle.value = promptLabel(promptId);
  try {
    if (!cachedPrompts.value.length) {
      const lib = await getPromptLibrary();
      cachedPrompts.value = lib.prompts;
    }
    const target = cachedPrompts.value.find((p) => p.id === promptId);
    if (!target) {
      const lib = await getPromptLibrary();
      cachedPrompts.value = lib.prompts;
    }
    const prompt = cachedPrompts.value.find((p) => p.id === promptId);
    if (!prompt) {
      ui.pushNotice({ tone: "danger", title: "未找到对应系统提示词定义" });
      previewDialogOpen.value = false;
      return;
    }
    const cat = await getPromptCatalog();
    const sampleVars: Record<string, string> = {};
    for (const v of cat.variables) {
      if (v.category === "custom" || v.generated || !v.prompt_allowed) {
        continue;
      }
      sampleVars[v.key] = v.example || v.name;
    }
    previewPromptTitle.value = prompt.name;
    previewResult.value = await previewPromptTemplate({
      prompt: {
        name: prompt.name,
        description: prompt.description,
        status: prompt.status,
        static_items: prompt.static_items,
        dynamic_items: prompt.dynamic_items,
        version: prompt.version,
      },
      context: {
        tool_names: cat.example_tools,
        variables: sampleVars,
      },
    });
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载提示词预览失败",
    });
  } finally {
    previewLoading.value = false;
  }
}
</script>

<template>
  <div class="zz-flow-page agent-studio" v-loading="loading">
    <!-- LIST MODE: Dify-style Agent Card Gallery -->
    <template v-if="viewMode === 'list'">
      <header class="zz-sheet-header">
        <div class="zz-sheet-heading">
          <h2>智能体管理</h2>
          <p>以可视化工作台编排主智能体、专属子智能体、模型、系统提示词与安全工具边界。</p>
        </div>
        <div class="zz-sheet-actions">
          <el-select
            v-model="selectedScopeKey"
            class="agent-scope-select"
            placeholder="选择组织范围"
            :disabled="tenantScopeOptions.length === 0"
          >
            <template #prefix>
              <span class="scope-select-prefix">组织</span>
            </template>
            <el-option
              v-for="item in tenantScopeOptions"
              :key="item.key"
              :value="item.key"
              :label="item.label"
            >
              <span class="scope-option-row">
                <el-tag size="small" :type="item.scopeType === 'tenant' ? 'primary' : 'info'" effect="plain">
                  {{ item.scopeType === "tenant" ? "租户" : "组织" }}
                </el-tag>
                <span>{{ item.label }}</span>
              </span>
            </el-option>
          </el-select>
          <el-button :icon="Setting" :disabled="!pageData || !canManageCurrentScope" @click="openDefaultDialog">
            默认主智能体
          </el-button>
          <el-button :icon="Refresh" @click="load">刷新</el-button>
          <el-button
            v-if="canManageCurrentScope"
            type="primary"
            :icon="Plus"
            :disabled="!selectedScope"
            @click="openCreate"
          >
            新建主智能体
          </el-button>
        </div>
      </header>

      <div class="zz-flow-body">
        <div class="gallery-toolbar">
          <div class="gallery-toolbar-left">
            <el-input
              v-model="searchKeyword"
              :prefix-icon="Search"
              clearable
              placeholder="搜索智能体名称、调用标识或职责说明..."
              style="width: 320px"
            />
            <span class="gallery-count">共 {{ filteredAgents.length }} 个主智能体</span>
          </div>
          <div
            v-if="pageData"
            class="gallery-default-pill"
            :class="{ 'is-readonly': !canManageCurrentScope }"
            @click="canManageCurrentScope && openDefaultDialog()"
          >
            <span class="pill-dot" />
            <span>当前默认：<strong>{{ effectiveDefaultAgentName }}</strong></span>
          </div>
        </div>

        <div class="agent-card-grid">
          <article
            v-for="item in filteredAgents"
            :key="item.id"
            class="agent-card"
            role="button"
            tabindex="0"
            @click="openEdit(item)"
            @keydown.enter.prevent="openEdit(item)"
          >
            <span v-if="isDefaultAgent(item.id)" class="agent-default-ribbon">默认智能体</span>

            <div class="agent-card-body">
              <header class="agent-card-head">
                <div class="agent-card-identity">
                  <span class="agent-avatar">
                    <el-icon><Cpu /></el-icon>
                  </span>
                  <div class="agent-title-group">
                    <h3 :title="item.name">{{ item.name }}</h3>
                    <code :title="item.agent_key">{{ item.agent_key }}</code>
                  </div>
                </div>

                <div class="agent-card-status-actions" @click.stop>
                  <span class="card-status-pill" :class="item.status === 'active' ? 'is-active' : 'is-off'">
                    <i />{{ item.status === "active" ? "启用" : "停用" }}
                  </span>
                  <el-dropdown trigger="click" @command="(cmd: string) => handleCardCommand(cmd, item)">
                    <button type="button" class="card-more-btn" aria-label="更多操作">
                      <el-icon><MoreFilled /></el-icon>
                    </button>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item command="edit" :icon="Edit">
                          {{ item.can_edit ? "编排配置" : "查看配置" }}
                        </el-dropdown-item>
                        <el-dropdown-item
                          v-if="canManageCurrentScope && item.status === 'active' && !isDefaultAgent(item.id)"
                          command="default"
                          :icon="Check"
                        >
                          设为本级默认
                        </el-dropdown-item>
                        <el-dropdown-item v-if="canManageCurrentScope" command="clone" :icon="CopyDocument">
                          克隆到本级
                        </el-dropdown-item>
                        <el-dropdown-item v-if="item.can_edit" command="delete" :icon="Delete" divided>
                          <span style="color: var(--danger)">删除主智能体</span>
                        </el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                </div>
              </header>

              <p class="agent-card-desc">
                {{ item.description || "暂无职责说明，点击进入工作台配置模型、系统提示词与专属子智能体。" }}
              </p>

              <div class="agent-card-tags">
                <span class="card-meta-tag">{{ item.config.subagents.length }} 个子智能体</span>
                <span v-if="item.config.main.vision_model_id" class="card-meta-tag is-accent">多模态视觉</span>
                <span v-if="item.config.main.auto_title_enabled" class="card-meta-tag">自动标题</span>
                <span class="card-meta-tag">
                  {{ item.config.main.mcp_mode === "all" ? "全部 MCP" : `${item.config.main.mcp_tool_ids.length} 项 MCP` }}
                </span>
              </div>
            </div>

            <footer class="agent-card-footer">
              <span class="model-chip">
                <el-icon><Cpu /></el-icon>
                <span>{{ modelLabel(item.config.main.model_id) }}</span>
              </span>
              <span class="card-enter-link">
                进入配置
                <el-icon><ArrowRight /></el-icon>
              </span>
            </footer>
          </article>

          <button
            v-if="selectedScope && canManageCurrentScope && !searchKeyword.trim()"
            type="button"
            class="agent-create-card"
            @click="openCreate"
          >
            <span class="create-card-plus"><el-icon><Plus /></el-icon></span>
            <strong>新建主智能体</strong>
            <small>独立编排系统提示词、推理模型、工具组与子智能体团队</small>
          </button>
        </div>

        <div v-if="filteredAgents.length === 0 && searchKeyword.trim()" class="empty-search-card">
          <el-empty description="没有找到匹配的主智能体" :image-size="68" />
        </div>
      </div>
    </template>

    <!-- DETAIL MODE: OC / Dify-style Full-Page Orchestration Studio (ZERO Drawers) -->
    <template v-else>
      <header class="studio-topbar">
        <div class="studio-topbar-left">
          <el-button text :icon="ArrowLeft" :disabled="saving" @click="backToList">
            返回列表
          </el-button>
          <span class="topbar-divider" />
          <div class="studio-title-block">
            <h2>{{ form.name || (editingAgent ? editingAgent.name : "新建主智能体") }}</h2>
            <code v-if="form.agent_key" class="mono-pill">{{ form.agent_key }}</code>
            <el-tag :type="form.status === 'active' ? 'success' : 'info'" effect="light" size="small">
              {{ form.status === "active" ? "启用" : "停用" }}
            </el-tag>
            <el-tag v-if="editingAgent && isDefaultAgent(editingAgent.id)" type="primary" effect="plain" size="small">
              当前默认
            </el-tag>
          </div>
        </div>
        <div class="studio-topbar-actions">
          <el-button
            v-if="canManageCurrentScope && editingAgent && editingAgent.status === 'active' && !isDefaultAgent(editingAgent.id)"
            size="small"
            @click="quickSetDefault(editingAgent)"
          >
            设为默认
          </el-button>
          <el-button
            v-if="canManageCurrentScope && editingAgent"
            size="small"
            :icon="CopyDocument"
            @click="openClone(editingAgent)"
          >
            克隆
          </el-button>
          <el-button
            v-if="editingAgent && editingAgent.can_edit"
            size="small"
            type="danger"
            plain
            :icon="Delete"
            @click="handleDelete(editingAgent)"
          >
            删除
          </el-button>
          <el-button :disabled="saving" @click="backToList">{{ canEditCurrentAgent ? "取消" : "返回" }}</el-button>
          <el-button
            v-if="canEditCurrentAgent"
            type="primary"
            :icon="Check"
            :loading="saving"
            @click="submitAgent"
          >
            保存配置
          </el-button>
        </div>
      </header>

      <!-- Member Switcher: Main Agent + Sub-Agents -->
      <div class="member-bar">
        <div class="member-tabs" role="tablist" aria-label="主智能体与子智能体切换">
          <button
            type="button"
            role="tab"
            class="member-pill"
            :class="{ active: selectedMember === 'main' }"
            @click="selectedMember = 'main'"
          >
            <el-icon><Cpu /></el-icon>
            <span>主智能体</span>
          </button>

          <button
            v-for="(sub, idx) in form.subagents"
            :key="idx"
            type="button"
            role="tab"
            class="member-pill"
            :class="{ active: selectedMember === idx, off: !sub.enabled }"
            @click="selectedMember = idx"
          >
            <span class="sub-dot" :class="{ active: sub.enabled }" />
            <span>{{ sub.name || sub.agent_key || `子智能体 ${idx + 1}` }}</span>
          </button>

          <button v-if="canEditCurrentAgent" type="button" class="member-add-btn" @click="addSubagent">
            <el-icon><Plus /></el-icon>
            <span>添加子智能体</span>
          </button>
        </div>
        <span class="member-hint">保存后运行态将在下一个快照周期自动热更新</span>
      </div>

      <!-- Naturally Scrollable Dify-Style Dual-Column Orchestration Canvas -->
      <div class="zz-flow-body studio-canvas">
        <!-- MAIN AGENT CONFIGURATION -->
        <div v-if="selectedMember === 'main'" class="studio-grid">
          <div class="studio-col-main">
            <!-- Card 1: Identity & Basics -->
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>基础信息与身份</h3>
                  <p>定义主智能体的对外名称、唯一调用标识与适用职责范围。</p>
                </div>
                <el-segmented
                  v-model="form.status"
                  :disabled="!canEditCurrentAgent"
                  size="small"
                  :options="[
                    { label: '启用', value: 'active' },
                    { label: '停用', value: 'inactive' },
                  ]"
                />
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-row :gutter="16">
                  <el-col :span="12">
                    <el-form-item label="智能体名称" required>
                      <el-input v-model="form.name" placeholder="例如：企业研发知识助手" />
                    </el-form-item>
                  </el-col>
                  <el-col :span="12">
                    <el-form-item label="调用标识 (agent_key)" required>
                      <el-input
                        v-model="form.agent_key"
                        :disabled="Boolean(editingAgent)"
                        placeholder="小写字母与下划线，例如 enterprise_assistant"
                      />
                    </el-form-item>
                  </el-col>
                </el-row>
                <el-form-item label="职责与场景说明">
                  <el-input
                    v-model="form.description"
                    type="textarea"
                    :rows="2"
                    placeholder="向终端用户说明该智能体擅长解决哪些问题"
                  />
                </el-form-item>
                <div v-if="!editingAgent" class="grant-init-bar">
                  <el-checkbox v-model="form.grant_to_owner">创建后自动授权给当前组织使用</el-checkbox>
                  <el-checkbox v-model="form.include_descendants" :disabled="!form.grant_to_owner">
                    向下共享给所有子组织
                  </el-checkbox>
                </div>
              </el-form>
            </section>

            <!-- Card 2: System Prompt -->
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>系统提示词（Prompt）</h3>
                  <p>绑定平台提示词模板，控制智能体的角色设定、推理纪律与回复规范。</p>
                </div>
                <el-button
                  size="small"
                  :icon="View"
                  :disabled="!form.prompt_id"
                  @click="openPromptPreview(form.prompt_id)"
                >
                  预览最终提示词
                </el-button>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-form-item label="选择系统提示词模板" required>
                  <el-select v-model="form.prompt_id" filterable placeholder="请选择系统提示词" style="width: 100%">
                    <el-option
                      v-for="p in pageData?.options.prompts ?? []"
                      :key="p.id"
                      :value="p.id"
                      :label="p.name"
                    />
                  </el-select>
                </el-form-item>
              </el-form>
            </section>

            <!-- Card 3: Built-in Tool Groups & MCP Tools -->
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>能力与工具编排</h3>
                  <p>按需开关内置安全工具组，并配置远端 MCP 工具白名单与斜杠入口。</p>
                </div>
              </header>

              <div class="sub-section-label">内置工具组</div>
              <div class="tool-card-grid">
                <div
                  v-for="tool in mainToolGroupItems"
                  :key="tool.key"
                  class="tool-toggle-card"
                  :class="{ enabled: form.tool_groups[tool.key] }"
                >
                  <div class="tool-toggle-copy">
                    <strong>{{ tool.title }}</strong>
                    <span>{{ tool.desc }}</span>
                  </div>
                  <el-switch v-model="form.tool_groups[tool.key]" :disabled="!canEditCurrentAgent" />
                </div>
              </div>

              <div class="sub-section-label" style="margin-top: 20px">MCP 工具接入</div>
              <div class="mcp-config-box">
                <el-radio-group v-model="form.mcp_mode" :disabled="!canEditCurrentAgent">
                  <el-radio value="all">允许调用当前组织全部已授权 MCP 工具</el-radio>
                  <el-radio value="selected">仅允许指定 MCP 工具白名单</el-radio>
                </el-radio-group>
                <el-select
                  v-if="form.mcp_mode === 'selected'"
                  v-model="form.mcp_tool_ids"
                  :disabled="!canEditCurrentAgent"
                  multiple
                  filterable
                  placeholder="搜索并选择允许调用的 MCP 工具"
                  style="width: 100%; margin-top: 12px"
                >
                  <el-option
                    v-for="t in pageData?.options.mcp_tools ?? []"
                    :key="t.id"
                    :value="t.id"
                    :label="`${t.name} (${t.model_name})`"
                  />
                </el-select>
              </div>

              <div class="sub-section-label" style="margin-top: 20px">技能访问范围 (Skill)</div>
              <div class="mcp-config-box">
                <el-radio-group
                  v-model="form.skills_mode"
                  :disabled="!canEditCurrentAgent"
                  @change="syncMainStartupSkill"
                >
                  <el-radio value="all">允许加载当前组织全部可用技能</el-radio>
                  <el-radio value="selected">仅允许指定技能白名单</el-radio>
                </el-radio-group>
                <el-select
                  v-if="form.skills_mode === 'selected'"
                  v-model="form.skill_asset_keys"
                  :disabled="!canEditCurrentAgent"
                  multiple
                  filterable
                  placeholder="搜索并选择允许加载的技能"
                  style="width: 100%; margin-top: 12px"
                  @change="syncMainStartupSkill"
                >
                  <el-option
                    v-for="s in pageData?.options.skills ?? []"
                    :key="s.asset_key"
                    :value="s.asset_key"
                    :label="`${s.name} (${s.asset_key})`"
                  />
                </el-select>
                <el-select
                  v-model="form.startup_skill_asset_key"
                  :disabled="!canEditCurrentAgent"
                  clearable
                  filterable
                  placeholder="启动时预加载技能（可选）"
                  style="width: 100%; margin-top: 12px"
                >
                  <el-option
                    v-for="s in mainStartupSkillOptions"
                    :key="s.asset_key"
                    :value="s.asset_key"
                    :label="`${s.name} (${s.asset_key})`"
                  />
                </el-select>
              </div>

              <div class="sub-section-label" style="margin-top: 20px">对话工作台斜杠能力展示</div>
              <div class="slash-toggle-row">
                <label class="slash-switch-item">
                  <span>业务场景 (/scene)</span>
                  <el-switch v-model="form.show_scene" :disabled="!canEditCurrentAgent" />
                </label>
                <label class="slash-switch-item">
                  <span>技能指引 (/skill)</span>
                  <el-switch v-model="form.show_skill" :disabled="!canEditCurrentAgent" />
                </label>
                <label class="slash-switch-item">
                  <span>子智能体委派展示</span>
                  <el-switch v-model="form.show_subagent" :disabled="!canEditCurrentAgent" />
                </label>
              </div>
            </section>
          </div>

          <!-- Right Sidebar Column: Models, Guardrails & Summary -->
          <div class="studio-col-side">
            <!-- Card 4: Model Settings -->
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>模型配置</h3>
                  <p>配置主推理、多模态图片理解与自动标题生成模型。</p>
                </div>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-form-item label="主推理模型" required>
                  <el-select v-model="form.model_id" filterable placeholder="选择主模型" style="width: 100%">
                    <el-option
                      v-for="m in pageData?.options.models ?? []"
                      :key="m.id"
                      :value="m.id"
                      :label="`${m.name || m.model_name} (${m.provider})`"
                    />
                  </el-select>
                </el-form-item>
                <el-form-item label="视觉理解模型（可选）">
                  <el-select
                    v-model="form.vision_model_id"
                    clearable
                    filterable
                    placeholder="默认复用主模型"
                    style="width: 100%"
                  >
                    <el-option
                      v-for="m in visionModels"
                      :key="m.id"
                      :value="m.id"
                      :label="`${m.name || m.model_name} (${m.provider})`"
                    />
                  </el-select>
                </el-form-item>
                <div class="inline-switch-field">
                  <div>
                    <strong>自动生成会话标题</strong>
                    <small>首轮对话结束后异步归纳简短标题</small>
                  </div>
                  <el-switch v-model="form.auto_title_enabled" />
                </div>
                <el-form-item v-if="form.auto_title_enabled" label="标题生成模型（可选）" style="margin-top: 12px">
                  <el-select
                    v-model="form.title_model_id"
                    clearable
                    filterable
                    placeholder="默认复用主模型"
                    style="width: 100%"
                  >
                    <el-option
                      v-for="m in pageData?.options.models ?? []"
                      :key="m.id"
                      :value="m.id"
                      :label="`${m.name || m.model_name} (${m.provider})`"
                    />
                  </el-select>
                </el-form-item>
              </el-form>
            </section>

            <!-- Card 5: Runtime Guardrails -->
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>运行策略与安全上限</h3>
                  <p>限制单次推理最大步数与子智能体委派次数，防止死循环与超额消耗。</p>
                </div>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-form-item label="单轮最大迭代次数 (max_iterations)">
                  <el-input-number v-model="form.max_iterations" :min="1" :max="100" style="width: 100%" />
                </el-form-item>
                <el-form-item label="单轮最大子智能体委派次数 (max_delegations)">
                  <el-input-number v-model="form.max_delegations" :min="0" :max="32" style="width: 100%" />
                </el-form-item>
              </el-form>
            </section>

            <!-- Card 6: Live Readiness Summary -->
            <section class="studio-card summary-card">
              <h3>配置检查清单</h3>
              <ul class="checklist">
                <li :class="{ ready: Boolean(form.name.trim() && form.agent_key.trim()) }">
                  <span class="check-dot" />
                  <span>基础名称与调用标识</span>
                  <strong>{{ form.name.trim() && form.agent_key.trim() ? "已就绪" : "待完善" }}</strong>
                </li>
                <li :class="{ ready: Boolean(form.model_id) }">
                  <span class="check-dot" />
                  <span>主推理模型</span>
                  <strong>{{ form.model_id ? modelLabel(form.model_id) : "未选择" }}</strong>
                </li>
                <li :class="{ ready: Boolean(form.prompt_id) }">
                  <span class="check-dot" />
                  <span>系统提示词</span>
                  <strong>{{ form.prompt_id ? promptLabel(form.prompt_id) : "未选择" }}</strong>
                </li>
                <li class="ready">
                  <span class="check-dot" />
                  <span>私有子智能体</span>
                  <strong>{{ form.subagents.length }} 个</strong>
                </li>
              </ul>
            </section>
          </div>
        </div>

        <!-- SUB-AGENT CONFIGURATION -->
        <div v-else-if="activeSubagent" class="studio-grid">
          <div class="studio-col-main">
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>子智能体基础信息</h3>
                  <p>子智能体仅供当前主智能体通过委派工具调用，拥有独立的上下文窗口与安全工具边界。</p>
                </div>
                <div class="subagent-head-actions">
                  <el-switch
                    v-model="activeSubagent.enabled"
                    :disabled="!canEditCurrentAgent"
                    active-text="启用"
                    inactive-text="停用"
                  />
                  <el-button
                    v-if="canEditCurrentAgent"
                    type="danger"
                    plain
                    size="small"
                    :icon="Delete"
                    @click="removeSubagent(selectedMember as number)"
                  >
                    移除子智能体
                  </el-button>
                </div>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-row :gutter="16">
                  <el-col :span="12">
                    <el-form-item label="子智能体名称" required>
                      <el-input v-model="activeSubagent.name" placeholder="例如：SQL 数据分析专家" />
                    </el-form-item>
                  </el-col>
                  <el-col :span="12">
                    <el-form-item label="子智能体 Key" required>
                      <el-input v-model="activeSubagent.agent_key" placeholder="例如：sql_analyst" />
                    </el-form-item>
                  </el-col>
                </el-row>
                <el-form-item label="委派触发说明（供主智能体判断是否委派）">
                  <el-input
                    v-model="activeSubagent.description"
                    type="textarea"
                    :rows="2"
                    placeholder="描述该子智能体最擅长处理的专项任务类型"
                  />
                </el-form-item>
              </el-form>
            </section>

            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>子智能体系统提示词</h3>
                  <p>为子智能体指定专属的系统提示词模板。</p>
                </div>
                <el-button
                  size="small"
                  :icon="View"
                  :disabled="!activeSubagent.prompt_id"
                  @click="openPromptPreview(activeSubagent.prompt_id, activeSubagent.agent_key)"
                >
                  预览提示词
                </el-button>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-form-item label="系统提示词模板" required>
                  <el-select v-model="activeSubagent.prompt_id" filterable style="width: 100%">
                    <el-option
                      v-for="p in pageData?.options.prompts ?? []"
                      :key="p.id"
                      :value="p.id"
                      :label="p.name"
                    />
                  </el-select>
                </el-form-item>
              </el-form>
            </section>

            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>子智能体工具边界</h3>
                  <p>为防止递归失控，子智能体默认禁用“向用户提问”和“再次委派子智能体”。</p>
                </div>
              </header>
              <div class="tool-card-grid">
                <div
                  v-for="tool in subToolGroupItems"
                  :key="tool.key"
                  class="tool-toggle-card"
                  :class="{ enabled: activeSubagent.tool_groups[tool.key] }"
                >
                  <div class="tool-toggle-copy">
                    <strong>{{ tool.title }}</strong>
                    <span>{{ tool.desc }}</span>
                  </div>
                  <el-switch v-model="activeSubagent.tool_groups[tool.key]" :disabled="!canEditCurrentAgent" />
                </div>
              </div>

              <div class="sub-section-label" style="margin-top: 20px">子智能体 MCP 工具接入</div>
              <div class="mcp-config-box">
                <el-radio-group v-model="activeSubagent.mcp_mode" :disabled="!canEditCurrentAgent">
                  <el-radio value="all">允许全部已授权 MCP 工具</el-radio>
                  <el-radio value="selected">仅允许指定 MCP 工具</el-radio>
                </el-radio-group>
                <el-select
                  v-if="activeSubagent.mcp_mode === 'selected'"
                  v-model="activeSubagent.mcp_tool_ids"
                  :disabled="!canEditCurrentAgent"
                  multiple
                  filterable
                  placeholder="选择子智能体可调用的 MCP 工具"
                  style="width: 100%; margin-top: 12px"
                >
                  <el-option
                    v-for="t in pageData?.options.mcp_tools ?? []"
                    :key="t.id"
                    :value="t.id"
                    :label="`${t.name} (${t.model_name})`"
                  />
                </el-select>
              </div>

              <div class="sub-section-label" style="margin-top: 20px">子智能体技能访问范围 (Skill)</div>
              <div class="mcp-config-box">
                <el-radio-group
                  v-model="activeSubagent.skills_mode"
                  :disabled="!canEditCurrentAgent"
                  @change="syncSubStartupSkill"
                >
                  <el-radio value="all">允许加载全部可用技能</el-radio>
                  <el-radio value="selected">仅允许指定技能</el-radio>
                </el-radio-group>
                <el-select
                  v-if="activeSubagent.skills_mode === 'selected'"
                  v-model="activeSubagent.skill_asset_keys"
                  :disabled="!canEditCurrentAgent"
                  multiple
                  filterable
                  placeholder="选择子智能体可加载的技能"
                  style="width: 100%; margin-top: 12px"
                  @change="syncSubStartupSkill"
                >
                  <el-option
                    v-for="s in pageData?.options.skills ?? []"
                    :key="s.asset_key"
                    :value="s.asset_key"
                    :label="`${s.name} (${s.asset_key})`"
                  />
                </el-select>
                <el-select
                  v-model="activeSubagent.startup_skill_asset_key"
                  :disabled="!canEditCurrentAgent"
                  clearable
                  filterable
                  placeholder="启动时预加载技能（可选）"
                  style="width: 100%; margin-top: 12px"
                >
                  <el-option
                    v-for="s in subStartupSkillOptions"
                    :key="s.asset_key"
                    :value="s.asset_key"
                    :label="`${s.name} (${s.asset_key})`"
                  />
                </el-select>
              </div>
            </section>
          </div>

          <div class="studio-col-side">
            <section class="studio-card">
              <header class="studio-card-head">
                <div>
                  <h3>模型与运行上限</h3>
                  <p>可为子智能体指定轻量或专项推理模型。</p>
                </div>
              </header>
              <el-form label-position="top" :disabled="!canEditCurrentAgent">
                <el-form-item label="推理模型" required>
                  <el-select v-model="activeSubagent.model_id" filterable style="width: 100%">
                    <el-option
                      v-for="m in pageData?.options.models ?? []"
                      :key="m.id"
                      :value="m.id"
                      :label="`${m.name || m.model_name} (${m.provider})`"
                    />
                  </el-select>
                </el-form-item>
                <el-form-item label="最大迭代步数">
                  <el-input-number v-model="activeSubagent.max_iterations" :min="1" :max="100" style="width: 100%" />
                </el-form-item>
                <el-form-item label="单次执行超时（秒）">
                  <el-input-number v-model="activeSubagent.timeout_seconds" :min="5" :max="1800" :step="15" style="width: 100%" />
                </el-form-item>
              </el-form>
            </section>
          </div>
        </div>
      </div>
    </template>

    <!-- Default Agent Dialog (Centered Modal) -->
    <el-dialog v-model="defaultDialogOpen" title="默认主智能体设置" width="500px" align-center destroy-on-close>
      <el-form label-position="top">
        <el-form-item v-if="selectedScope?.scope_type === 'organization_unit'" label="生效方式">
          <el-radio-group v-model="defaultMode">
            <el-radio-button value="inherit">继承上级组织默认</el-radio-button>
            <el-radio-button value="configured">本级单独指定</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item
          v-if="selectedScope?.scope_type === 'tenant' || defaultMode === 'configured'"
          label="选择默认主智能体"
        >
          <el-select
            v-model="defaultAgentId"
            clearable
            filterable
            placeholder="选择当前组织默认使用的主智能体"
            style="width: 100%"
          >
            <el-option v-for="a in activeAgents" :key="a.id" :value="a.id" :label="`${a.name} (${a.agent_key})`" />
          </el-select>
        </el-form-item>
        <p class="dialog-hint">用户在对话工作台未手动切换智能体时，将自动使用此处指定的默认主智能体。</p>
      </el-form>
      <template #footer>
        <el-button @click="defaultDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSaveDefault">保存默认设置</el-button>
      </template>
    </el-dialog>

    <!-- Clone Agent Dialog (Centered Modal) -->
    <el-dialog v-model="cloneDialogOpen" title="克隆主智能体" width="480px" align-center destroy-on-close>
      <el-form label-position="top">
        <el-form-item label="新调用标识 (agent_key)" required>
          <el-input v-model="cloneForm.agent_key" />
        </el-form-item>
        <el-form-item label="新智能体名称" required>
          <el-input v-model="cloneForm.name" />
        </el-form-item>
        <el-checkbox v-model="cloneForm.grant_to_owner">自动授权给当前组织</el-checkbox>
        <el-checkbox v-model="cloneForm.include_descendants" :disabled="!cloneForm.grant_to_owner">
          向下共享给所有子组织
        </el-checkbox>
      </el-form>
      <template #footer>
        <el-button @click="cloneDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitClone">确认克隆</el-button>
      </template>
    </el-dialog>

    <!-- Prompt Preview Dialog (Centered Modal) -->
    <el-dialog
      v-model="previewDialogOpen"
      :title="`系统提示词预览 · ${previewPromptTitle}`"
      width="min(920px, 92vw)"
      align-center
      destroy-on-close
    >
      <div v-loading="previewLoading" class="prompt-preview-wrap">
        <div v-if="previewResult?.full" class="prompt-preview-meta">
          <el-tag size="small" type="info" effect="plain">模拟展开结果（示例变量 + 示例工具集）</el-tag>
          <span>共 {{ previewResult.full.length }} 字符</span>
        </div>
        <pre v-if="previewResult?.full" class="prompt-preview-code">{{ previewResult.full }}</pre>
        <el-empty v-else-if="!previewLoading" description="暂无可预览正文" :image-size="64" />
      </div>
      <template #footer>
        <el-button @click="previewDialogOpen = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.agent-studio {
  background: var(--bg-canvas);
}

.agent-scope-select {
  width: 224px;
}

.scope-select-prefix {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--bg-muted);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
}

.scope-option-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

/* Gallery Toolbar */
.gallery-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
}

.gallery-toolbar-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.gallery-count {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.gallery-default-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border: 1px solid var(--border-weak);
  border-radius: 999px;
  background: #ffffff;
  font-size: 12.5px;
  color: var(--text-secondary);
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.gallery-default-pill:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.gallery-default-pill strong {
  color: var(--text-primary);
  font-weight: 640;
}

.pill-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
}

/* Dify-style Agent Card Grid */
.agent-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(328px, 1fr));
  gap: 16px;
}

.agent-card {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 204px;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  overflow: hidden;
  cursor: pointer;
  transition: border-color 150ms ease, box-shadow 150ms ease, transform 150ms ease;
}

.agent-card:hover {
  border-color: #b8c1f2;
  box-shadow: 0 8px 24px rgba(29, 36, 51, 0.06);
  transform: translateY(-1px);
}

.agent-default-ribbon {
  position: absolute;
  top: 0;
  left: 0;
  padding: 2px 10px 3px;
  border-radius: 0 0 8px 0;
  background: var(--accent);
  color: #ffffff;
  font-size: 11px;
  font-weight: 620;
}

.agent-card-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 20px 20px 14px;
}

.agent-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.agent-card-identity {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.agent-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 20px;
}

.agent-title-group {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.agent-title-group h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 680;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.agent-title-group code {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.agent-card-status-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.card-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 560;
}

.card-status-pill i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.card-status-pill.is-active {
  background: var(--success-soft);
  color: var(--success);
}

.card-status-pill.is-active i {
  background: var(--success);
}

.card-status-pill.is-off {
  background: var(--bg-muted);
  color: var(--text-tertiary);
}

.card-status-pill.is-off i {
  background: var(--text-tertiary);
}

.card-more-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
}

.card-more-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.agent-card-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 40px;
}

.agent-card-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.card-meta-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--bg-panel);
  border: 1px solid var(--border-weak);
  font-size: 11.5px;
  color: var(--text-secondary);
}

.card-meta-tag.is-accent {
  background: var(--accent-soft);
  border-color: transparent;
  color: var(--accent);
}

.agent-card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 20px;
  border-top: 1px solid #eef1f7;
  background: #fafbfe;
}

.model-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-secondary);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-enter-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--accent);
  flex-shrink: 0;
}

.agent-create-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 204px;
  padding: 24px;
  border: 1.5px dashed var(--border-strong);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.72);
  color: var(--text-secondary);
  text-align: center;
  cursor: pointer;
  transition: border-color 150ms ease, background-color 150ms ease, color 150ms ease;
}

.agent-create-card:hover {
  border-color: var(--accent);
  background: #ffffff;
  color: var(--accent);
}

.create-card-plus {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 18px;
}

.agent-create-card strong {
  font-size: 14px;
  font-weight: 660;
  color: var(--text-primary);
}

.agent-create-card small {
  font-size: 12px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.empty-search-card {
  padding: 40px 24px;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
}

/* Detail Studio Topbar & Member Switcher */
.studio-topbar {
  position: sticky;
  top: 0;
  z-index: 12;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 64px;
  padding: 10px 28px;
  border-bottom: 1px solid var(--border-weak);
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(8px);
}

.studio-topbar-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.topbar-divider {
  width: 1px;
  height: 20px;
  background: var(--border-weak);
}

.studio-title-block {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}

.studio-title-block h2 {
  margin: 0;
  font-size: 16.5px;
  font-weight: 700;
  color: var(--text-primary);
}

.studio-topbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.member-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 10px 28px;
  border-bottom: 1px solid var(--border-weak);
  background: #ffffff;
}

.member-tabs {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.member-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 13px;
  border: 1px solid var(--border-weak);
  border-radius: 8px;
  background: var(--bg-panel);
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 560;
  cursor: pointer;
  transition: all 140ms ease;
}

.member-pill:hover {
  border-color: var(--border-strong);
  color: var(--text-primary);
}

.member-pill.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 650;
}

.member-pill.off {
  opacity: 0.65;
}

.sub-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--text-tertiary);
}

.sub-dot.active {
  background: var(--success);
}

.member-add-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 34px;
  padding: 0 12px;
  border: 1px dashed var(--border-strong);
  border-radius: 8px;
  background: transparent;
  color: var(--accent);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.member-add-btn:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.member-hint {
  font-size: 12px;
  color: var(--text-tertiary);
}

/* Studio Dual-Column Canvas */
.studio-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(320px, 0.85fr);
  gap: 20px;
  align-items: start;
}

.studio-col-main,
.studio-col-side {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
}

.studio-card {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  padding: 20px 22px;
}

.studio-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.studio-card-head h3,
.summary-card h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 680;
  color: var(--text-primary);
}

.studio-card-head p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.subagent-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.grant-init-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  padding-top: 8px;
  border-top: 1px solid #eef1f7;
}

.sub-section-label {
  font-size: 12.5px;
  font-weight: 640;
  color: var(--text-secondary);
  margin-bottom: 10px;
}

.tool-card-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.tool-toggle-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  background: var(--bg-panel);
  transition: border-color 140ms ease, background-color 140ms ease;
}

.tool-toggle-card.enabled {
  border-color: #c8cff5;
  background: #ffffff;
}

.tool-toggle-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.tool-toggle-copy strong {
  font-size: 13px;
  font-weight: 630;
  color: var(--text-primary);
}

.tool-toggle-copy span {
  font-size: 11.5px;
  color: var(--text-tertiary);
  line-height: 1.45;
}

.mcp-config-box {
  padding: 14px 16px;
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  background: var(--bg-panel);
}

.slash-toggle-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.slash-switch-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  border: 1px solid var(--border-weak);
  border-radius: 9px;
  background: var(--bg-panel);
  font-size: 12.5px;
  color: var(--text-primary);
}

.inline-switch-field {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  background: var(--bg-panel);
}

.inline-switch-field strong {
  display: block;
  font-size: 13px;
  color: var(--text-primary);
}

.inline-switch-field small {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.summary-card h3 {
  margin-bottom: 14px;
}

.checklist {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.checklist li {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.checklist li strong {
  margin-left: auto;
  font-weight: 600;
  color: var(--text-tertiary);
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.checklist li.ready strong {
  color: var(--text-primary);
}

.check-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warning);
  flex-shrink: 0;
}

.checklist li.ready .check-dot {
  background: var(--success);
}

.mono-pill {
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--bg-muted);
  color: var(--accent-strong);
  font-family: var(--font-mono);
  font-size: 12px;
}

.dialog-hint {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.prompt-preview-wrap {
  min-height: 180px;
}

.prompt-preview-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.prompt-preview-code {
  margin: 0;
  max-height: 62vh;
  overflow: auto;
  padding: 16px;
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  background: var(--bg-panel);
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--text-primary);
}

@media (max-width: 1120px) {
  .studio-grid {
    grid-template-columns: 1fr;
  }

  .tool-card-grid,
  .slash-toggle-row {
    grid-template-columns: 1fr;
  }
}
</style>
