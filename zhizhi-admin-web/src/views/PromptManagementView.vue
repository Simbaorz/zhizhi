<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Check,
  Delete,
  Document,
  Edit,
  Folder,
  FolderAdd,
  FolderOpened,
  Plus,
  Refresh,
  Search,
  View,
} from "@element-plus/icons-vue";
import { ElMessageBox } from "element-plus";

import {
  createPromptFragment,
  createPromptGroup,
  createPromptTemplate,
  deletePromptFragment,
  deletePromptGroup,
  deletePromptTemplate,
  getPromptCatalog,
  getPromptLibrary,
  previewPromptTemplate,
  updatePromptFragment,
  updatePromptGroup,
  updatePromptTemplate,
  type ConditionDefinition,
  type PromptCompositionItem,
  type PromptFragment,
  type PromptFragmentGroup,
  type PromptPreviewResponse,
  type SystemPromptDefinition,
  type VariableDefinition,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useUiStore } from "@/stores/ui";
import { buildFragmentGroupTree, collectGroupFilterIds } from "@/utils/promptGroups";

const ui = useUiStore();
const loading = ref(false);
const saving = ref(false);
const activeTab = ref<"prompts" | "fragments" | "catalog">("prompts");
const editorMode = ref<"list" | "prompt">("list");

const groups = ref<PromptFragmentGroup[]>([]);
const fragments = ref<PromptFragment[]>([]);
const prompts = ref<SystemPromptDefinition[]>([]);
const conditions = ref<ConditionDefinition[]>([]);
const variables = ref<VariableDefinition[]>([]);
const exampleTools = ref<string[]>([]);

// Fragment 2-level group tree filter state
const selectedGroupFilter = ref<string>("__all__");
const expandedGroups = ref<Set<string>>(new Set());
const fragmentKeyword = ref("");

const groupTree = computed(() => buildFragmentGroupTree(groups.value, fragments.value));
const ungroupedCount = computed(() => fragments.value.filter((f) => !f.group_id).length);

const filteredFragments = computed(() => {
  const q = fragmentKeyword.value.trim().toLowerCase();
  let list = fragments.value;
  if (selectedGroupFilter.value === "__ungrouped__") {
    list = list.filter((f) => !f.group_id);
  } else if (selectedGroupFilter.value !== "__all__") {
    const ids = collectGroupFilterIds(selectedGroupFilter.value, groups.value);
    list = list.filter((f) => f.group_id !== null && ids.has(f.group_id));
  }
  if (!q) return list;
  return list.filter(
    (f) =>
      f.name.toLowerCase().includes(q)
      || f.description.toLowerCase().includes(q)
      || f.content.toLowerCase().includes(q),
  );
});

const groupNameById = computed(() => {
  const map = new Map<string, string>();
  const rawById = new Map(groups.value.map((g) => [g.id, g]));
  for (const g of groups.value) {
    if (g.parent_id && rawById.has(g.parent_id)) {
      map.set(g.id, `${rawById.get(g.parent_id)?.name} / ${g.name}`);
    } else {
      map.set(g.id, g.name);
    }
  }
  return map;
});

const fragmentById = computed(() => new Map(fragments.value.map((f) => [f.id, f])));
const conditionByKey = computed(() => new Map(conditions.value.map((c) => [c.key, c])));
const topLevelGroups = computed(() => groups.value.filter((g) => !g.parent_id));

// Group modal
const groupDialogOpen = ref(false);
const editingGroup = ref<PromptFragmentGroup | null>(null);
const editingGroupHasChildren = computed(() =>
  Boolean(editingGroup.value && groups.value.some((g) => g.parent_id === editingGroup.value?.id)),
);
const groupForm = reactive({
  name: "",
  parent_id: "" as string,
  sort_order: 0,
});

// Fragment modal
const fragmentDialogOpen = ref(false);
const editingFragment = ref<PromptFragment | null>(null);
const fragmentForm = reactive({
  name: "",
  description: "",
  group_id: "" as string,
  tagsText: "",
  content: "",
  status: "active" as "active" | "inactive",
});

// Full-page Prompt Composer state
const editingPrompt = ref<SystemPromptDefinition | null>(null);
const promptForm = reactive({
  name: "",
  description: "",
  status: "active" as "active" | "inactive",
  static_items: [] as PromptCompositionItem[],
  dynamic_items: [] as PromptCompositionItem[],
});
const insertKind = ref<"fragments" | "variables">("fragments");
const insertSearch = ref("");
const targetSection = ref<"static" | "dynamic">("static");
const openCompItems = ref<Record<string, boolean>>({});

const filteredInsertFragments = computed(() => {
  const q = insertSearch.value.trim().toLowerCase();
  return fragments.value.filter((f) => {
    if (f.status !== "active") return false;
    if (!q) return true;
    const gName = f.group_id ? groupNameById.value.get(f.group_id) ?? "" : "";
    return `${f.name} ${gName} ${f.tags.join(" ")}`.toLowerCase().includes(q);
  });
});

const filteredInsertVariables = computed(() => {
  const q = insertSearch.value.trim().toLowerCase();
  return variables.value.filter((v) => !q || `${v.key} ${v.name} ${v.description}`.toLowerCase().includes(q));
});

// Simulation Preview Centered Modal
const previewDialogOpen = ref(false);
const previewResult = ref<PromptPreviewResponse | null>(null);
const previewTools = ref<string[]>([]);
const previewing = ref(false);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [lib, cat] = await Promise.all([getPromptLibrary(), getPromptCatalog()]);
    groups.value = lib.groups;
    fragments.value = lib.fragments;
    prompts.value = lib.prompts;
    conditions.value = cat.conditions;
    variables.value = cat.variables;
    exampleTools.value = cat.example_tools;
    if (previewTools.value.length === 0) {
      previewTools.value = [...cat.example_tools];
    }
    if (expandedGroups.value.size === 0) {
      expandedGroups.value = new Set(lib.groups.filter((g) => !g.parent_id).map((g) => g.id));
    }
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载提示词库失败",
    });
  } finally {
    loading.value = false;
  }
}

function toggleGroupExpand(id: string): void {
  const next = new Set(expandedGroups.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  expandedGroups.value = next;
}

function openCreateGroup(parentId = ""): void {
  editingGroup.value = null;
  groupForm.name = "";
  groupForm.parent_id = parentId;
  groupForm.sort_order = 0;
  groupDialogOpen.value = true;
}

function openEditGroup(group: PromptFragmentGroup): void {
  editingGroup.value = group;
  groupForm.name = group.name;
  groupForm.parent_id = group.parent_id ?? "";
  groupForm.sort_order = group.sort_order;
  groupDialogOpen.value = true;
}

async function submitGroup(): Promise<void> {
  if (!groupForm.name.trim()) {
    ui.pushNotice({ tone: "danger", title: "请填写分组名称" });
    return;
  }
  saving.value = true;
  try {
    const parentId = groupForm.parent_id || null;
    if (editingGroup.value) {
      await updatePromptGroup(editingGroup.value.id, {
        name: groupForm.name.trim(),
        parent_id: parentId,
        sort_order: groupForm.sort_order,
        version: editingGroup.value.version,
      });
      ui.pushNotice({ tone: "success", title: "分组已更新" });
    } else {
      await createPromptGroup({
        name: groupForm.name.trim(),
        parent_id: parentId,
        sort_order: groupForm.sort_order,
      });
      ui.pushNotice({ tone: "success", title: "分组已创建" });
    }
    groupDialogOpen.value = false;
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存分组失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleDeleteGroup(group: PromptFragmentGroup): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除分组「${group.name}」吗？（若分组下仍有子分组或片段，系统将阻止删除。）`,
      "删除片段分组",
      { type: "warning", confirmButtonText: "确认删除", cancelButtonText: "取消" },
    );
  } catch {
    return;
  }
  try {
    await deletePromptGroup(group.id, group.version);
    if (selectedGroupFilter.value === group.id) selectedGroupFilter.value = "__all__";
    ui.pushNotice({ tone: "success", title: "分组已删除" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除分组失败",
    });
  }
}

function openCreateFragment(): void {
  editingFragment.value = null;
  fragmentForm.name = "";
  fragmentForm.description = "";
  fragmentForm.group_id =
    selectedGroupFilter.value !== "__all__" && selectedGroupFilter.value !== "__ungrouped__"
      ? selectedGroupFilter.value
      : "";
  fragmentForm.tagsText = "";
  fragmentForm.content = "";
  fragmentForm.status = "active";
  fragmentDialogOpen.value = true;
}

function openEditFragment(fragment: PromptFragment): void {
  editingFragment.value = fragment;
  fragmentForm.name = fragment.name;
  fragmentForm.description = fragment.description;
  fragmentForm.group_id = fragment.group_id ?? "";
  fragmentForm.tagsText = fragment.tags.join(", ");
  fragmentForm.content = fragment.content;
  fragmentForm.status = fragment.status;
  fragmentDialogOpen.value = true;
}

async function submitFragment(): Promise<void> {
  if (!fragmentForm.name.trim() || !fragmentForm.content.trim()) {
    ui.pushNotice({ tone: "danger", title: "请填写片段名称和正文" });
    return;
  }
  saving.value = true;
  try {
    const tags = fragmentForm.tagsText
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    const payload = {
      name: fragmentForm.name.trim(),
      description: fragmentForm.description.trim(),
      group_id: fragmentForm.group_id || null,
      tags,
      content: fragmentForm.content,
      status: fragmentForm.status,
    };
    if (editingFragment.value) {
      await updatePromptFragment(editingFragment.value.id, {
        ...payload,
        version: editingFragment.value.version,
      });
      ui.pushNotice({ tone: "success", title: "提示词片段已更新" });
    } else {
      await createPromptFragment(payload);
      ui.pushNotice({ tone: "success", title: "提示词片段已创建" });
    }
    fragmentDialogOpen.value = false;
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存片段失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleDeleteFragment(fragment: PromptFragment): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除提示词片段「${fragment.name}」吗？`, "删除片段", {
      type: "warning",
      confirmButtonText: "确认删除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  try {
    await deletePromptFragment(fragment.id, fragment.version);
    ui.pushNotice({ tone: "success", title: "片段已删除" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除片段失败",
    });
  }
}

function openCreatePrompt(): void {
  editingPrompt.value = null;
  promptForm.name = "";
  promptForm.description = "";
  promptForm.status = "active";
  promptForm.static_items = [];
  promptForm.dynamic_items = [];
  previewResult.value = null;
  openCompItems.value = {};
  editorMode.value = "prompt";
}

function openEditPrompt(prompt: SystemPromptDefinition): void {
  editingPrompt.value = prompt;
  promptForm.name = prompt.name;
  promptForm.description = prompt.description;
  promptForm.status = prompt.status;
  promptForm.static_items = prompt.static_items.map((item) => ({ ...item }));
  promptForm.dynamic_items = prompt.dynamic_items.map((item) => ({ ...item }));
  previewResult.value = null;
  openCompItems.value = {};
  editorMode.value = "prompt";
}

function backToPromptList(): void {
  editorMode.value = "list";
  editingPrompt.value = null;
}

function sectionItems(section: "static" | "dynamic"): PromptCompositionItem[] {
  return section === "static" ? promptForm.static_items : promptForm.dynamic_items;
}

function addPromptItem(section: "static" | "dynamic", fragmentId?: string): void {
  const list = sectionItems(section);
  const suffix = globalThis.crypto?.randomUUID?.()
    ?? `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  const key = `${section}-${suffix}`;
  if (fragmentId) {
    list.push({
      key,
      label: "",
      fragment_id: fragmentId,
      content: "",
      condition_key: "always",
      negate: false,
    });
  } else {
    list.push({
      key,
      label: "临时文本",
      fragment_id: null,
      content: "",
      condition_key: "always",
      negate: false,
    });
    openCompItems.value[key] = true;
  }
}

function switchItemSource(item: PromptCompositionItem, source: "fragment" | "inline"): void {
  if (source === "inline") {
    const existing = item.fragment_id ? fragmentById.value.get(item.fragment_id) : null;
    item.fragment_id = null;
    item.label = existing?.name || item.label || "临时文本";
    item.content = existing?.content || item.content || "";
  } else {
    const first = fragments.value.find((f) => f.status === "active") ?? fragments.value[0];
    if (!first) {
      ui.pushNotice({ tone: "info", title: "请先创建可用的提示词片段" });
      return;
    }
    item.fragment_id = first.id;
    item.content = "";
  }
}

function movePromptItem(section: "static" | "dynamic", index: number, delta: number): void {
  const list = sectionItems(section);
  const nextIndex = index + delta;
  if (nextIndex < 0 || nextIndex >= list.length) return;
  const [moved] = list.splice(index, 1);
  if (moved) list.splice(nextIndex, 0, moved);
}

function removePromptItem(section: "static" | "dynamic", index: number): void {
  sectionItems(section).splice(index, 1);
}

function itemDisplayTitle(item: PromptCompositionItem): string {
  if (item.fragment_id) {
    return fragmentById.value.get(item.fragment_id)?.name ?? "引用片段（已删除）";
  }
  return item.label || "临时文本";
}

async function copyVariablePlaceholder(key: string): Promise<void> {
  const token = `{{${key}}}`;
  try {
    await navigator.clipboard.writeText(token);
    ui.pushNotice({ tone: "success", title: `已复制变量占位符 ${token}` });
  } catch {
    ui.pushNotice({ tone: "info", title: `变量占位符：${token}` });
  }
}

async function openSimulationPreview(): Promise<void> {
  previewDialogOpen.value = true;
  await runPreview();
}

async function runPreview(): Promise<void> {
  if (promptForm.static_items.length === 0 && promptForm.dynamic_items.length === 0) {
    previewResult.value = null;
    return;
  }
  previewing.value = true;
  try {
    const sampleVars: Record<string, string> = {};
    for (const v of variables.value) {
      if (v.category === "custom" || v.generated || !v.prompt_allowed) {
        continue;
      }
      sampleVars[v.key] = v.example || v.name;
    }
    previewResult.value = await previewPromptTemplate({
      prompt: {
        name: promptForm.name.trim() || "未命名预览",
        description: promptForm.description.trim(),
        status: promptForm.status,
        static_items: promptForm.static_items,
        dynamic_items: promptForm.dynamic_items,
        version: editingPrompt.value?.version ?? 0,
      },
      context: {
        tool_names: previewTools.value,
        variables: sampleVars,
      },
    });
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "预览渲染失败",
    });
  } finally {
    previewing.value = false;
  }
}

async function submitPrompt(): Promise<void> {
  if (!promptForm.name.trim()) {
    ui.pushNotice({ tone: "danger", title: "请填写系统提示词名称" });
    return;
  }
  saving.value = true;
  try {
    const payload = {
      name: promptForm.name.trim(),
      description: promptForm.description.trim(),
      status: promptForm.status,
      static_items: promptForm.static_items,
      dynamic_items: promptForm.dynamic_items,
    };
    if (editingPrompt.value) {
      await updatePromptTemplate(editingPrompt.value.id, {
        ...payload,
        version: editingPrompt.value.version,
      });
      ui.pushNotice({ tone: "success", title: "系统提示词已更新" });
    } else {
      await createPromptTemplate(payload);
      ui.pushNotice({ tone: "success", title: "系统提示词已创建" });
    }
    editorMode.value = "list";
    editingPrompt.value = null;
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存系统提示词失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleDeletePrompt(prompt: SystemPromptDefinition): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除系统提示词「${prompt.name}」吗？`, "删除系统提示词", {
      type: "warning",
      confirmButtonText: "确认删除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  try {
    await deletePromptTemplate(prompt.id, prompt.version);
    ui.pushNotice({ tone: "success", title: "系统提示词已删除" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除系统提示词失败",
    });
  }
}

onMounted(() => {
  void load();
});
</script>

<template>
  <!-- FULL-PAGE PROMPT COMPOSER MODE (Naturally Scrollable, ZERO Drawers) -->
  <div v-if="editorMode === 'prompt'" class="zz-flow-page prompt-composer-page" v-loading="loading">
    <header class="composer-topbar">
      <div class="composer-topbar-left">
        <el-button text :icon="ArrowLeft" :disabled="saving" @click="backToPromptList">
          返回系统提示词
        </el-button>
        <span class="topbar-divider" />
        <div class="composer-title">
          <h3>{{ editingPrompt ? `编排提示词 · ${promptForm.name || editingPrompt.name}` : "新建系统提示词" }}</h3>
          <el-tag :type="promptForm.status === 'active' ? 'success' : 'info'" effect="light" size="small">
            {{ promptForm.status === "active" ? "启用" : "停用" }}
          </el-tag>
        </div>
      </div>
      <div class="composer-topbar-actions">
        <el-button :icon="View" :loading="previewing" @click="openSimulationPreview">模拟预览</el-button>
        <el-button :disabled="saving" @click="backToPromptList">取消</el-button>
        <el-button type="primary" :icon="Check" :loading="saving" @click="submitPrompt">
          保存提示词模板
        </el-button>
      </div>
    </header>

    <div class="zz-flow-body">
      <div class="composer-layout">
        <!-- Left Sticky Quick Insert Sidebar -->
        <aside class="composer-insert-pane">
          <div class="insert-head">
            <h4>快捷插入</h4>
            <div class="zz-segments">
              <button
                type="button"
                :class="{ selected: insertKind === 'fragments' }"
                @click="insertKind = 'fragments'"
              >
                片段
              </button>
              <button
                type="button"
                :class="{ selected: insertKind === 'variables' }"
                @click="insertKind = 'variables'"
              >
                变量
              </button>
            </div>
          </div>

          <el-input
            v-model="insertSearch"
            :prefix-icon="Search"
            size="small"
            clearable
            :placeholder="insertKind === 'fragments' ? '搜索片段或分组...' : '搜索变量名或 Key...'"
          />

          <div v-if="insertKind === 'fragments'" class="insert-target-bar">
            <span>添加到</span>
            <el-radio-group v-model="targetSection" size="small">
              <el-radio-button value="static">静态区</el-radio-button>
              <el-radio-button value="dynamic">动态区</el-radio-button>
            </el-radio-group>
          </div>
          <p v-else class="muted" style="margin: 0">点击变量自动复制占位符，可直接粘贴到临时文本正文。</p>

          <div class="insert-list app-scrollbar">
            <template v-if="insertKind === 'fragments'">
              <button
                v-for="frag in filteredInsertFragments"
                :key="frag.id"
                type="button"
                class="insert-item-btn"
                @click="addPromptItem(targetSection, frag.id)"
              >
                <div class="insert-item-copy">
                  <strong>{{ frag.name }}</strong>
                  <small>{{ frag.group_id ? groupNameById.get(frag.group_id) : "未分组" }}</small>
                </div>
                <el-icon class="insert-plus"><Plus /></el-icon>
              </button>
              <div v-if="filteredInsertFragments.length === 0" class="muted" style="padding: 12px 4px">
                暂无匹配的可用片段
              </div>
            </template>

            <template v-else>
              <button
                v-for="v in filteredInsertVariables"
                :key="v.key"
                type="button"
                class="insert-item-btn"
                @click="copyVariablePlaceholder(v.key)"
              >
                <div class="insert-item-copy">
                  <strong>{{ v.name }}</strong>
                  <code>{{ v.key }}</code>
                </div>
                <span class="copy-hint">复制</span>
              </button>
            </template>
          </div>
        </aside>

        <!-- Right Naturally Scrollable Composition Workspace -->
        <div class="composer-main">
          <section class="composer-card">
            <el-form label-position="top">
              <el-row :gutter="16">
                <el-col :span="14">
                  <el-form-item label="系统提示词名称" required>
                    <el-input v-model="promptForm.name" placeholder="例如：企业研发助手系统提示词" />
                  </el-form-item>
                </el-col>
                <el-col :span="10">
                  <el-form-item label="状态">
                    <el-segmented
                      v-model="promptForm.status"
                      :options="[
                        { label: '启用', value: 'active' },
                        { label: '停用', value: 'inactive' },
                      ]"
                    />
                  </el-form-item>
                </el-col>
              </el-row>
              <el-form-item label="模板说明" style="margin-bottom: 0">
                <el-input v-model="promptForm.description" placeholder="描述该系统提示词的适用智能体与风格定位" />
              </el-form-item>
            </el-form>
          </section>

          <!-- Static Section -->
          <section class="composer-card">
            <header class="composer-section-head">
              <div>
                <h4>
                  静态区（Static）
                  <el-tag size="small" type="info" effect="light">{{ promptForm.static_items.length }} 项</el-tag>
                </h4>
                <p>放置稳定的身份、原则与回答规范，利于命中模型前缀 Prompt Cache。</p>
              </div>
              <div class="composer-section-btns">
                <el-button size="small" @click="insertKind = 'fragments'; targetSection = 'static'">
                  从左侧添加片段
                </el-button>
                <el-button size="small" :icon="Plus" @click="addPromptItem('static')">临时文本</el-button>
              </div>
            </header>

            <div v-if="promptForm.static_items.length === 0" class="composer-empty-hint">
              静态区暂无内容，可点击左侧片段一键加入或添加临时文本。
            </div>

            <div v-else class="comp-item-list">
              <div v-for="(item, idx) in promptForm.static_items" :key="item.key" class="comp-item-card">
                <div class="comp-item-head" @click="openCompItems[item.key] = !openCompItems[item.key]">
                  <span class="comp-index">{{ idx + 1 }}</span>
                  <strong class="comp-title">{{ itemDisplayTitle(item) }}</strong>
                  <el-tag size="small" type="info" effect="plain">
                    {{ item.fragment_id ? "引用片段" : "临时文本" }}
                  </el-tag>
                  <el-tag
                    v-if="item.condition_key !== 'always' || item.negate"
                    size="small"
                    type="primary"
                    effect="light"
                  >
                    {{ conditionByKey.get(item.condition_key)?.name ?? item.condition_key }}{{ item.negate ? " · 取反" : "" }}
                  </el-tag>
                  <div class="comp-item-ops" @click.stop>
                    <el-button
                      text
                      circle
                      size="small"
                      :icon="ArrowUp"
                      :disabled="idx === 0"
                      @click="movePromptItem('static', idx, -1)"
                    />
                    <el-button
                      text
                      circle
                      size="small"
                      :icon="ArrowDown"
                      :disabled="idx === promptForm.static_items.length - 1"
                      @click="movePromptItem('static', idx, 1)"
                    />
                    <el-button
                      text
                      circle
                      size="small"
                      type="danger"
                      :icon="Delete"
                      @click="removePromptItem('static', idx)"
                    />
                  </div>
                </div>

                <div v-if="openCompItems[item.key]" class="comp-item-body">
                  <div class="comp-item-controls">
                    <el-radio-group
                      :model-value="item.fragment_id ? 'fragment' : 'inline'"
                      size="small"
                      @change="(val: string | number | boolean | undefined) => switchItemSource(item, val === 'inline' ? 'inline' : 'fragment')"
                    >
                      <el-radio-button value="fragment">引用片段</el-radio-button>
                      <el-radio-button value="inline">临时文本</el-radio-button>
                    </el-radio-group>

                    <div class="comp-cond-group">
                      <el-select v-model="item.condition_key" size="small" style="width: 210px">
                        <el-option v-for="c in conditions" :key="c.key" :value="c.key" :label="c.name" />
                      </el-select>
                      <el-checkbox v-model="item.negate">条件不成立时生效</el-checkbox>
                    </div>
                  </div>

                  <template v-if="item.fragment_id">
                    <el-select v-model="item.fragment_id" filterable style="width: 100%; margin-top: 10px">
                      <el-option v-for="f in fragments" :key="f.id" :value="f.id" :label="f.name" />
                    </el-select>
                    <pre class="fragment-readonly-box">{{ fragmentById.get(item.fragment_id)?.content || "（片段正文为空）" }}</pre>
                  </template>
                  <template v-else>
                    <el-input
                      v-model="item.label"
                      placeholder="临时文本标题（可选）"
                      style="margin-top: 10px"
                    />
                    <el-input
                      v-model="item.content"
                      type="textarea"
                      :rows="5"
                      placeholder="输入提示词正文，支持 {{变量名}}"
                      style="margin-top: 8px"
                    />
                  </template>
                </div>
              </div>
            </div>
          </section>

          <div class="boundary-strip">
            系统将在静态区与动态区之间自动插入边界标记 <code>__PROMPT_DYNAMIC_BOUNDARY__</code>
          </div>

          <!-- Dynamic Section -->
          <section class="composer-card">
            <header class="composer-section-head">
              <div>
                <h4>
                  动态区（Dynamic）
                  <el-tag size="small" type="info" effect="light">{{ promptForm.dynamic_items.length }} 项</el-tag>
                </h4>
                <p>放置随会话用户、工具集、工作区上下文动态变化的指引片段。</p>
              </div>
              <div class="composer-section-btns">
                <el-button size="small" @click="insertKind = 'fragments'; targetSection = 'dynamic'">
                  从左侧添加片段
                </el-button>
                <el-button size="small" :icon="Plus" @click="addPromptItem('dynamic')">临时文本</el-button>
              </div>
            </header>

            <div v-if="promptForm.dynamic_items.length === 0" class="composer-empty-hint">
              动态区暂无内容，可按需从左侧片段或临时文本添加。
            </div>

            <div v-else class="comp-item-list">
              <div v-for="(item, idx) in promptForm.dynamic_items" :key="item.key" class="comp-item-card">
                <div class="comp-item-head" @click="openCompItems[item.key] = !openCompItems[item.key]">
                  <span class="comp-index">{{ idx + 1 }}</span>
                  <strong class="comp-title">{{ itemDisplayTitle(item) }}</strong>
                  <el-tag size="small" type="info" effect="plain">
                    {{ item.fragment_id ? "引用片段" : "临时文本" }}
                  </el-tag>
                  <el-tag
                    v-if="item.condition_key !== 'always' || item.negate"
                    size="small"
                    type="primary"
                    effect="light"
                  >
                    {{ conditionByKey.get(item.condition_key)?.name ?? item.condition_key }}{{ item.negate ? " · 取反" : "" }}
                  </el-tag>
                  <div class="comp-item-ops" @click.stop>
                    <el-button
                      text
                      circle
                      size="small"
                      :icon="ArrowUp"
                      :disabled="idx === 0"
                      @click="movePromptItem('dynamic', idx, -1)"
                    />
                    <el-button
                      text
                      circle
                      size="small"
                      :icon="ArrowDown"
                      :disabled="idx === promptForm.dynamic_items.length - 1"
                      @click="movePromptItem('dynamic', idx, 1)"
                    />
                    <el-button
                      text
                      circle
                      size="small"
                      type="danger"
                      :icon="Delete"
                      @click="removePromptItem('dynamic', idx)"
                    />
                  </div>
                </div>

                <div v-if="openCompItems[item.key]" class="comp-item-body">
                  <div class="comp-item-controls">
                    <el-radio-group
                      :model-value="item.fragment_id ? 'fragment' : 'inline'"
                      size="small"
                      @change="(val: string | number | boolean | undefined) => switchItemSource(item, val === 'inline' ? 'inline' : 'fragment')"
                    >
                      <el-radio-button value="fragment">引用片段</el-radio-button>
                      <el-radio-button value="inline">临时文本</el-radio-button>
                    </el-radio-group>

                    <div class="comp-cond-group">
                      <el-select v-model="item.condition_key" size="small" style="width: 210px">
                        <el-option v-for="c in conditions" :key="c.key" :value="c.key" :label="c.name" />
                      </el-select>
                      <el-checkbox v-model="item.negate">条件不成立时生效</el-checkbox>
                    </div>
                  </div>

                  <template v-if="item.fragment_id">
                    <el-select v-model="item.fragment_id" filterable style="width: 100%; margin-top: 10px">
                      <el-option v-for="f in fragments" :key="f.id" :value="f.id" :label="f.name" />
                    </el-select>
                    <pre class="fragment-readonly-box">{{ fragmentById.get(item.fragment_id)?.content || "（片段正文为空）" }}</pre>
                  </template>
                  <template v-else>
                    <el-input
                      v-model="item.label"
                      placeholder="临时文本标题（可选）"
                      style="margin-top: 10px"
                    />
                    <el-input
                      v-model="item.content"
                      type="textarea"
                      :rows="5"
                      placeholder="输入提示词正文，支持 {{变量名}}"
                      style="margin-top: 8px"
                    />
                  </template>
                </div>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  </div>

  <!-- LIST MODE -->
  <div
    v-else
    class="prompt-page"
    :class="{ 'zz-flow-page': activeTab === 'catalog' }"
  >
    <div :class="activeTab === 'catalog' ? 'catalog-wrapper' : 'zz-table-card'">
      <div class="zz-table-card-toolbar" :class="{ 'catalog-top-toolbar': activeTab === 'catalog' }">
        <div class="zz-segments" role="tablist" aria-label="提示词管理分类">
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'prompts'"
            :class="{ selected: activeTab === 'prompts' }"
            @click="activeTab = 'prompts'"
          >
            系统提示词模板 ({{ prompts.length }})
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'fragments'"
            :class="{ selected: activeTab === 'fragments' }"
            @click="activeTab = 'fragments'"
          >
            提示词片段 ({{ fragments.length }})
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'catalog'"
            :class="{ selected: activeTab === 'catalog' }"
            @click="activeTab = 'catalog'"
          >
            条件与变量目录
          </button>
        </div>

        <div class="toolbar-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button v-if="activeTab === 'prompts'" type="primary" :icon="Plus" @click="openCreatePrompt">
            新建系统提示词
          </el-button>
          <el-button v-if="activeTab === 'fragments'" type="primary" :icon="Plus" @click="openCreateFragment">
            新建片段
          </el-button>
        </div>
      </div>

      <!-- Tab 1: System Prompts Table -->
      <template v-if="activeTab === 'prompts'">
        <div class="zz-table-region">
          <el-table v-loading="loading" :data="prompts" height="100%" class="prompt-table">
        <el-table-column label="系统提示词" min-width="240">
          <template #default="{ row }">
            <strong>{{ row.name }}</strong>
            <div class="muted">{{ row.description || "无说明" }}</div>
          </template>
        </el-table-column>
        <el-table-column label="静态区片段" width="120">
          <template #default="{ row }">{{ row.static_items.length }} 项</template>
        </el-table-column>
        <el-table-column label="动态区片段" width="120">
          <template #default="{ row }">{{ row.dynamic_items.length }} 项</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.status === 'active' ? 'success' : 'info'" effect="light" size="small">
              {{ row.status === "active" ? "启用" : "停用" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="180" align="right">
          <template #default="{ row }">
            <el-button link type="primary" :icon="Edit" @click="openEditPrompt(row)">编排</el-button>
            <el-button link type="danger" :icon="Delete" @click="handleDeletePrompt(row)">删除</el-button>
          </template>
        </el-table-column>
            <template #empty>
              <el-empty description="暂无系统提示词模板，点击右上角「新建系统提示词」开始编排" :image-size="68" />
            </template>
          </el-table>
        </div>
        <footer class="zz-table-footer">
          <span>共 {{ prompts.length }} 套系统提示词模板</span>
          <span>点击「编排」进入全页双栏提示词编排器</span>
        </footer>
      </template>

      <!-- Tab 2: Fragments with 2-Level Group Sidebar (Unified inside same 12px Card) -->
      <div v-else-if="activeTab === 'fragments'" class="fragment-layout">
      <aside class="group-sidebar">
        <div class="group-sidebar-head">
          <strong>片段分组</strong>
          <el-button link type="primary" size="small" :icon="FolderAdd" @click="openCreateGroup('')">
            新建分组
          </el-button>
        </div>

        <button
          type="button"
          class="group-row"
          :class="{ active: selectedGroupFilter === '__all__' }"
          @click="selectedGroupFilter = '__all__'"
        >
          <span class="group-row-main">
            <el-icon><Document /></el-icon>
            <span>全部片段</span>
          </span>
          <span class="group-count">{{ fragments.length }}</span>
        </button>

        <button
          type="button"
          class="group-row"
          :class="{ active: selectedGroupFilter === '__ungrouped__' }"
          @click="selectedGroupFilter = '__ungrouped__'"
        >
          <span class="group-row-main">
            <el-icon><Folder /></el-icon>
            <span>未分组</span>
          </span>
          <span class="group-count">{{ ungroupedCount }}</span>
        </button>

        <div class="group-divider" />

        <div v-for="node in groupTree" :key="node.group.id" class="group-tree-branch">
          <div
            class="group-row level-1"
            :class="{ active: selectedGroupFilter === node.group.id }"
            @click="selectedGroupFilter = node.group.id"
          >
            <button
              type="button"
              class="expand-btn"
              :style="{ visibility: node.children.length ? 'visible' : 'hidden' }"
              @click.stop="toggleGroupExpand(node.group.id)"
            >
              <el-icon>
                <ArrowDown v-if="expandedGroups.has(node.group.id)" />
                <ArrowRight v-else />
              </el-icon>
            </button>
            <span class="group-row-main">
              <el-icon class="level-1-icon"><FolderOpened /></el-icon>
              <span>{{ node.group.name }}</span>
            </span>
            <span class="group-count">{{ node.totalCount }}</span>
            <span class="group-hover-actions" @click.stop>
              <el-button link size="small" :icon="Plus" title="新建子分组" @click="openCreateGroup(node.group.id)" />
              <el-button link size="small" :icon="Edit" title="编辑分组" @click="openEditGroup(node.group)" />
              <el-button link size="small" type="danger" :icon="Delete" title="删除分组" @click="handleDeleteGroup(node.group)" />
            </span>
          </div>

          <div v-if="node.children.length && expandedGroups.has(node.group.id)" class="group-children">
            <div
              v-for="child in node.children"
              :key="child.group.id"
              class="group-row level-2"
              :class="{ active: selectedGroupFilter === child.group.id }"
              @click="selectedGroupFilter = child.group.id"
            >
              <span class="level-2-dot" />
              <span class="group-row-main">
                <span>{{ child.group.name }}</span>
              </span>
              <span class="group-count">{{ child.directCount }}</span>
              <span class="group-hover-actions" @click.stop>
                <el-button link size="small" :icon="Edit" title="编辑子分组" @click="openEditGroup(child.group)" />
                <el-button link size="small" type="danger" :icon="Delete" title="删除子分组" @click="handleDeleteGroup(child.group)" />
              </span>
            </div>
          </div>
        </div>
      </aside>

      <section class="fragment-main">
        <div class="fragment-search-bar">
          <el-input
            v-model="fragmentKeyword"
            clearable
            placeholder="搜索片段名称、说明或正文"
            style="max-width: 340px"
          />
          <span class="muted">共 {{ filteredFragments.length }} 个片段 · 分组仅用于归类管理</span>
        </div>

        <div class="zz-table-region">
          <el-table v-loading="loading" :data="filteredFragments" height="100%">
            <el-table-column label="片段名称" min-width="240">
              <template #default="{ row }">
                <div class="frag-title">
                  <strong>{{ row.name }}</strong>
                  <small class="muted">{{ row.description || "—" }}</small>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="所属分组" width="180">
              <template #default="{ row }">
                <el-tag v-if="row.group_id" size="small" type="info" effect="plain">
                  {{ groupNameById.get(row.group_id) ?? "已分组" }}
                </el-tag>
                <span v-else class="muted">未分组</span>
              </template>
            </el-table-column>
            <el-table-column label="标签" min-width="150">
              <template #default="{ row }">
                <el-space wrap :size="4">
                  <el-tag v-for="t in row.tags" :key="t" size="small" effect="light">{{ t }}</el-tag>
                  <span v-if="!row.tags.length" class="muted">—</span>
                </el-space>
              </template>
            </el-table-column>
            <el-table-column label="被引用" width="100">
              <template #default="{ row }">{{ row.references.length }} 处</template>
            </el-table-column>
            <el-table-column label="操作" width="140" align="right">
              <template #default="{ row }">
                <el-button link type="primary" :icon="Edit" @click="openEditFragment(row)">编辑</el-button>
                <el-button link type="danger" :icon="Delete" @click="handleDeleteFragment(row)">删除</el-button>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty description="当前分组下暂无提示词片段" :image-size="68" />
            </template>
          </el-table>
        </div>

        <footer class="zz-table-footer">
          <span>共 {{ filteredFragments.length }} 个片段</span>
          <span>分组仅用于归类管理，不影响系统提示词引用</span>
        </footer>
      </section>
    </div>

      <!-- Tab 3: Conditions & Variables Catalog (Naturally Scrollable Flow Panel) -->
      <div v-else class="catalog-grid">
        <div class="catalog-card">
          <div class="catalog-card-head">
            <h4>可用条件目录 ({{ conditions.length }})</h4>
          </div>
          <el-table :data="conditions">
            <el-table-column label="条件 Key" width="220">
              <template #default="{ row }"><code class="mono-pill">{{ row.key }}</code></template>
            </el-table-column>
            <el-table-column prop="name" label="名称" width="180" />
            <el-table-column prop="description" label="生效时机" />
          </el-table>
        </div>

        <div class="catalog-card">
          <div class="catalog-card-head">
            <h4>提示词可用变量 ({{ variables.length }})</h4>
          </div>
          <el-table :data="variables">
            <el-table-column label="模板写法" width="240">
              <template #default="{ row }"><code class="mono-pill">{{ `\{\{${row.key}\}\}` }}</code></template>
            </el-table-column>
            <el-table-column prop="name" label="名称" width="160" />
            <el-table-column prop="description" label="说明" />
          </el-table>
        </div>
      </div>
    </div>
  </div>

  <!-- Group Centered Dialog -->
  <el-dialog v-model="groupDialogOpen" :title="editingGroup ? '编辑片段分组' : '新建片段分组'" width="440px" align-center destroy-on-close>
    <el-form label-position="top">
      <el-form-item label="分组名称" required>
        <el-input v-model="groupForm.name" placeholder="例如：主智能体 / 通用规范" />
      </el-form-item>
      <el-form-item label="上级分组（留空为一级分组，最多两级）">
        <el-select
          v-model="groupForm.parent_id"
          :disabled="editingGroupHasChildren"
          clearable
          placeholder="无（作为一级分组）"
          style="width: 100%"
        >
          <el-option
            v-for="g in topLevelGroups"
            :key="g.id"
            :value="g.id"
            :label="g.name"
            :disabled="g.id === editingGroup?.id"
          />
        </el-select>
        <small v-if="editingGroupHasChildren" class="muted" style="display: block; margin-top: 4px">
          该分组下已包含子分组，不支持变更为二级分组。
        </small>
      </el-form-item>
      <el-form-item label="排序权重（越小越靠前）">
        <el-input-number v-model="groupForm.sort_order" :min="0" :max="10000" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="groupDialogOpen = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submitGroup">保存</el-button>
    </template>
  </el-dialog>

  <!-- Fragment Centered Dialog -->
  <el-dialog v-model="fragmentDialogOpen" :title="editingFragment ? '编辑提示词片段' : '新建提示词片段'" width="720px" align-center destroy-on-close>
    <el-form label-position="top">
      <el-row :gutter="12">
        <el-col :span="14">
          <el-form-item label="片段名称" required>
            <el-input v-model="fragmentForm.name" placeholder="例如：主智能体-角色设定" />
          </el-form-item>
        </el-col>
        <el-col :span="10">
          <el-form-item label="所属分组">
            <el-select v-model="fragmentForm.group_id" clearable placeholder="未分组" style="width: 100%">
              <el-option v-for="g in groups" :key="g.id" :value="g.id" :label="groupNameById.get(g.id) ?? g.name" />
            </el-select>
          </el-form-item>
        </el-col>
      </el-row>
      <el-form-item label="说明">
        <el-input v-model="fragmentForm.description" />
      </el-form-item>
      <el-form-item label="标签（逗号分隔）">
        <el-input v-model="fragmentForm.tagsText" placeholder="例如：主智能体, 核心" />
      </el-form-item>
      <el-form-item label="片段正文（支持 {{变量名}}）" required>
        <el-input v-model="fragmentForm.content" type="textarea" :rows="10" />
      </el-form-item>
      <el-form-item label="状态">
        <el-radio-group v-model="fragmentForm.status">
          <el-radio value="active">启用</el-radio>
          <el-radio value="inactive">停用</el-radio>
        </el-radio-group>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="fragmentDialogOpen = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submitFragment">保存</el-button>
    </template>
  </el-dialog>

  <!-- Simulation Preview Centered Dialog -->
  <el-dialog
    v-model="previewDialogOpen"
    title="系统提示词模拟渲染预览"
    width="min(960px, 92vw)"
    align-center
    destroy-on-close
  >
    <div v-loading="previewing" class="preview-dialog-body">
      <div class="preview-dialog-bar">
        <el-select
          v-model="previewTools"
          multiple
          collapse-tags
          collapse-tags-tooltip
          placeholder="选择模拟启用工具"
          style="flex: 1"
        >
          <el-option v-for="tool in exampleTools" :key="tool" :value="tool" :label="tool" />
        </el-select>
        <el-button type="primary" plain :icon="View" :loading="previewing" @click="runPreview">
          重新渲染
        </el-button>
      </div>
      <el-alert
        v-if="previewResult?.errors?.length"
        type="error"
        :title="previewResult.errors.join('；')"
        :closable="false"
        style="margin-bottom: 12px"
      />
      <pre v-if="previewResult?.full" class="preview-code">{{ previewResult.full }}</pre>
      <p v-else-if="!previewing" class="muted">暂无可渲染正文，请先在静态区或动态区添加提示词片段。</p>
    </div>
    <template #footer>
      <el-button @click="previewDialogOpen = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.prompt-page {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  padding: 0;
  background: transparent;
}

.prompt-page.zz-flow-page {
  height: auto;
  min-height: 100%;
  padding: 20px 24px 36px;
  background: var(--bg-canvas);
}

.catalog-wrapper {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.catalog-top-toolbar {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
}

.toolbar-actions {
  display: flex;
  gap: 8px;
}

.fragment-layout {
  display: grid;
  grid-template-columns: 272px minmax(0, 1fr);
  gap: 0;
  flex: 1 1 0;
  min-height: 0;
  align-items: stretch;
}

.group-sidebar {
  border-right: 1px solid var(--border-weak);
  background: #f8fafd;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
  max-height: 100%;
}

.group-sidebar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 6px 10px;
  border-bottom: 1px solid var(--border-weak);
  margin-bottom: 4px;
  font-size: 13px;
  color: var(--text-primary);
}

.group-divider {
  height: 1px;
  background: var(--border-weak);
  margin: 6px 4px;
}

.group-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: none;
  background: transparent;
  border-radius: 8px;
  padding: 7px 8px;
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;
  text-align: left;
  transition: background 0.14s, color 0.14s;
}

.group-row:hover {
  background: var(--bg-muted);
}

.group-row.active {
  background: var(--accent-soft);
  color: var(--accent);
}

.group-row.level-1 {
  font-weight: 600;
  color: var(--text-primary);
}

.group-row.level-1.active {
  color: var(--accent);
}

.level-1-icon {
  color: var(--accent);
}

.group-children {
  margin-left: 16px;
  padding-left: 10px;
  border-left: 1.5px solid var(--border-weak);
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 2px;
  margin-bottom: 4px;
}

.group-row.level-2 {
  font-size: 12.5px;
  font-weight: 450;
  padding: 5px 8px;
  color: var(--text-secondary);
}

.level-2-dot {
  width: 5px;
  height: 5px;
  border-radius: 999px;
  background: var(--border-strong);
  flex-shrink: 0;
}

.group-row.level-2.active .level-2-dot {
  background: var(--accent);
}

.expand-btn {
  border: none;
  background: transparent;
  padding: 0;
  width: 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--text-tertiary);
}

.group-row-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-count {
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.group-hover-actions {
  display: none;
  align-items: center;
  gap: 2px;
}

.group-row:hover .group-hover-actions {
  display: inline-flex;
}

.group-row:hover .group-count {
  display: none;
}

.fragment-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: #ffffff;
}

.fragment-search-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 11px 20px;
  border-bottom: 1px solid #eef1f7;
  flex: 0 0 auto;
}

.frag-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.catalog-grid {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.catalog-card {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
  overflow: hidden;
}

.catalog-card-head {
  padding: 14px 20px;
  border-bottom: 1px solid #eef1f7;
}

.catalog-card h4 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 660;
  color: var(--text-primary);
}

/* Full-Page Dual-Column Prompt Composer */
.composer-topbar {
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

.composer-topbar-left {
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

.composer-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.composer-title h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.composer-topbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.composer-layout {
  display: grid;
  grid-template-columns: 290px minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}

.composer-insert-pane {
  position: sticky;
  top: 76px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: calc(100vh - 180px);
  padding: 16px;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
}

.insert-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.insert-head h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 660;
  color: var(--text-primary);
}

.insert-target-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--text-secondary);
}

.insert-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow-y: auto;
  min-height: 0;
  padding-right: 2px;
}

.insert-item-btn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--border-weak);
  border-radius: 8px;
  background: var(--bg-panel);
  text-align: left;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.insert-item-btn:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.insert-item-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.insert-item-copy strong {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insert-item-copy small,
.insert-item-copy code {
  font-size: 11px;
  color: var(--text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insert-plus,
.copy-hint {
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
  flex-shrink: 0;
}

.composer-main {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.composer-card {
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  padding: 18px 22px;
}

.composer-section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.composer-section-head h4 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: 14.5px;
  font-weight: 680;
  color: var(--text-primary);
}

.composer-section-head p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.composer-section-btns {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.composer-empty-hint {
  padding: 20px;
  border: 1px dashed var(--border-strong);
  border-radius: 10px;
  text-align: center;
  font-size: 12.5px;
  color: var(--text-tertiary);
  background: var(--bg-panel);
}

.boundary-strip {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 8px 14px;
  border: 1px dashed #c8cff5;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent-strong);
  font-size: 12px;
}

.boundary-strip code {
  font-family: var(--font-mono);
  font-weight: 650;
}

.comp-item-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.comp-item-card {
  border: 1px solid var(--border-weak);
  border-radius: 10px;
  background: #ffffff;
  overflow: hidden;
}

.comp-item-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  cursor: pointer;
}

.comp-item-head:hover {
  background: #fafbfe;
}

.comp-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  background: var(--bg-muted);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 650;
  flex-shrink: 0;
}

.comp-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  font-weight: 620;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.comp-item-ops {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.comp-item-body {
  padding: 14px 16px;
  border-top: 1px solid var(--border-weak);
  background: #fcfdff;
}

.comp-item-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.comp-cond-group {
  display: flex;
  align-items: center;
  gap: 12px;
}

.fragment-readonly-box {
  margin: 10px 0 0;
  max-height: 220px;
  overflow: auto;
  padding: 12px 14px;
  border: 1px solid var(--border-weak);
  border-radius: 8px;
  background: var(--bg-panel);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--text-secondary);
}

.preview-dialog-body {
  min-height: 200px;
}

.preview-dialog-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.preview-code {
  margin: 0;
  max-height: 60vh;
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

.mono-pill {
  padding: 2px 6px;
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

@media (max-width: 1020px) {
  .composer-layout {
    grid-template-columns: 1fr;
  }

  .composer-insert-pane {
    position: static;
    max-height: 320px;
  }
}
</style>
