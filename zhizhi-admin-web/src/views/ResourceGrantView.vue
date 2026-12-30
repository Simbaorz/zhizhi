<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Refresh } from "@element-plus/icons-vue";
import { storeToRefs } from "pinia";

import {
  getResourceGrantTree,
  listResourceGrants,
  saveResourceGrantTree,
  type GrantTreeNode,
  type ResourceEntry,
  type ResourceType,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { useScopeStore } from "@/stores/scope";
import { useUiStore } from "@/stores/ui";

const authStore = useAuthStore();
const scopeStore = useScopeStore();
const ui = useUiStore();
const { currentTenantScope } = storeToRefs(scopeStore);

const GLOBAL_RESOURCE_TYPES = new Set<ResourceType>([
  "model",
  "mcp_tool",
  "system_prompt",
  "data_source",
  "git",
]);

function isNodeEditable(row: GrantTreeNode): boolean {
  if (!treeCanEdit.value) return false;
  if (!authStore.isSuper && GLOBAL_RESOURCE_TYPES.has(activeType.value) && row.scope_type === "tenant") {
    return false;
  }
  return true;
}

const resourceTabs: Array<{ value: ResourceType; label: string }> = [
  { value: "model", label: "模型" },
  { value: "mcp_tool", label: "MCP 工具" },
  { value: "system_prompt", label: "系统提示词" },
  { value: "agent", label: "主智能体" },
  { value: "data_source", label: "数据源" },
  { value: "git", label: "场景 Git" },
  { value: "skill", label: "技能" },
  { value: "scene", label: "业务场景" },
];

const activeType = ref<ResourceType>("model");
const loadingList = ref(false);
const loadingTree = ref(false);
const saving = ref(false);

const resources = ref<ResourceEntry[]>([]);
const selectedResourceId = ref("");
const treeCanEdit = ref(false);
const supportsDescendants = ref(true);
const treeNodes = ref<Array<GrantTreeNode & { depth: number }>>([]);
let resourceRequestSeq = 0;
let treeRequestSeq = 0;

const selectedResource = computed(
  () => resources.value.find((r) => r.id === selectedResourceId.value) ?? null,
);

function flattenWithDepth(nodes: GrantTreeNode[]): Array<GrantTreeNode & { depth: number }> {
  const byParent = new Map<string, GrantTreeNode[]>();
  let tenantNode: GrantTreeNode | null = null;
  for (const node of nodes) {
    if (node.scope_type === "tenant") {
      tenantNode = node;
    } else {
      const parentKey = node.parent_id ?? "__root__";
      const list = byParent.get(parentKey) ?? [];
      list.push(node);
      byParent.set(parentKey, list);
    }
  }
  const result: Array<GrantTreeNode & { depth: number }> = [];
  if (tenantNode) {
    result.push({ ...tenantNode, depth: 0 });
  }
  function walk(parentKey: string, depth: number): void {
    for (const child of byParent.get(parentKey) ?? []) {
      result.push({ ...child, depth });
      walk(child.organization_unit_id, depth + 1);
    }
  }
  walk("__root__", 1);
  return result;
}

async function loadResources(): Promise<void> {
  const reqId = ++resourceRequestSeq;
  if (!currentTenantScope.value) {
    resources.value = [];
    selectedResourceId.value = "";
    treeNodes.value = [];
    return;
  }
  loadingList.value = true;
  try {
    const data = await listResourceGrants(currentTenantScope.value, activeType.value);
    if (reqId !== resourceRequestSeq) return;
    resources.value = data.resources;
    if (!resources.value.some((r) => r.id === selectedResourceId.value)) {
      selectedResourceId.value = resources.value[0]?.id ?? "";
    }
    if (selectedResourceId.value) {
      await loadTree();
    } else {
      treeNodes.value = [];
    }
  } catch (err) {
    if (reqId !== resourceRequestSeq) return;
    resources.value = [];
    selectedResourceId.value = "";
    treeNodes.value = [];
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载资源列表失败",
    });
  } finally {
    if (reqId === resourceRequestSeq) {
      loadingList.value = false;
    }
  }
}

async function loadTree(): Promise<void> {
  const reqId = ++treeRequestSeq;
  if (!currentTenantScope.value || !selectedResourceId.value) {
    treeNodes.value = [];
    return;
  }
  loadingTree.value = true;
  try {
    const data = await getResourceGrantTree(
      currentTenantScope.value.scope_tenant_id,
      activeType.value,
      selectedResourceId.value,
    );
    if (reqId !== treeRequestSeq) return;
    treeCanEdit.value = Boolean(data.can_edit);
    supportsDescendants.value = data.supports_descendants !== false;
    treeNodes.value = flattenWithDepth(data.nodes);
  } catch (err) {
    if (reqId !== treeRequestSeq) return;
    treeNodes.value = [];
    treeCanEdit.value = false;
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载组织授权树失败",
    });
  } finally {
    if (reqId === treeRequestSeq) {
      loadingTree.value = false;
    }
  }
}

function selectResource(id: string): void {
  if (selectedResourceId.value === id) return;
  selectedResourceId.value = id;
  void loadTree();
}

function handleGrantedChange(row: GrantTreeNode & { depth: number }, granted: unknown): void {
  if (!granted) {
    row.include_descendants = false;
  }
}

async function saveTree(): Promise<void> {
  if (!currentTenantScope.value || !selectedResourceId.value) return;
  const reqId = ++treeRequestSeq;
  const savingTenantId = currentTenantScope.value.scope_tenant_id;
  const savingType = activeType.value;
  const savingResourceId = selectedResourceId.value;
  saving.value = true;
  try {
    const updated = await saveResourceGrantTree({
      tenant_id: savingTenantId,
      resource_type: savingType,
      resource_id: savingResourceId,
      nodes: treeNodes.value.map((n) => ({
        scope_type: n.scope_type,
        organization_unit_id: n.organization_unit_id,
        granted: n.granted,
        include_descendants: n.granted ? n.include_descendants : false,
        version: n.version,
      })),
    });
    if (
      reqId === treeRequestSeq
      && currentTenantScope.value?.scope_tenant_id === savingTenantId
      && activeType.value === savingType
      && selectedResourceId.value === savingResourceId
    ) {
      treeCanEdit.value = Boolean(updated.can_edit);
      supportsDescendants.value = updated.supports_descendants !== false;
      treeNodes.value = flattenWithDepth(updated.nodes);
    }
    ui.pushNotice({ tone: "success", title: "组织资源授权已保存" });
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存组织资源授权失败",
    });
  } finally {
    saving.value = false;
  }
}

watch([() => currentTenantScope.value?.scope_tenant_id, activeType], () => {
  selectedResourceId.value = "";
  void loadResources();
}, { immediate: true });
</script>

<template>
  <div class="zz-sheet-page grants-page">
    <header class="grants-sheet-header">
      <div class="zz-sheet-heading">
        <h2>统一资源授权</h2>
        <p>面向任意深度组织树授权模型、MCP 工具、提示词、智能体与业务资产，支持向下继承共享。</p>
      </div>
      <div class="grants-header-right">
        <el-tabs v-model="activeType" class="grants-tabs" aria-label="可授权资源类型">
          <el-tab-pane v-for="tab in resourceTabs" :key="tab.value" :label="tab.label" :name="tab.value" />
        </el-tabs>
        <el-button :icon="Refresh" :loading="loadingList || loadingTree" @click="loadResources">
          刷新
        </el-button>
      </div>
    </header>

    <div class="zz-sheet-body">
      <div class="zz-split-card grants-split">
        <aside class="resource-pane" v-loading="loadingList">
        <div class="resource-pane-head">
          <strong>资源清单</strong>
          <span class="resource-count">{{ resources.length }}</span>
        </div>
        <div v-if="resources.length === 0" class="empty-tip">当前分类下暂无可授权资源。</div>
        <div v-else class="resource-list app-scrollbar">
          <button
            v-for="item in resources"
            :key="item.id"
            type="button"
            class="resource-item"
            :class="{ active: selectedResourceId === item.id }"
            @click="selectResource(item.id)"
          >
            <div class="resource-item-top">
              <strong>{{ item.name }}</strong>
              <el-tag :type="item.status === 'active' ? 'success' : 'info'" size="small" effect="light">
                {{ item.status === "active" ? "可用" : "停用" }}
              </el-tag>
            </div>
            <small v-if="item.group_name" class="group-tag">{{ item.group_name }}</small>
            <small class="muted">{{ item.subtitle || item.id }}</small>
          </button>
        </div>
      </aside>

      <section class="tree-pane" v-loading="loadingTree">
        <div class="tree-pane-header">
          <div>
            <strong>{{ selectedResource ? `授权范围：${selectedResource.name}` : "请选择左侧资源" }}</strong>
            <small class="muted">勾选“直接授权”后，可按需开启“向下共享（含子组织）”自动向子组织传递。</small>
          </div>
          <el-button
            v-if="selectedResource && treeCanEdit"
            type="primary"
            :loading="saving"
            @click="saveTree"
          >
            保存授权树
          </el-button>
        </div>

        <div class="zz-table-region">
          <el-table :data="treeNodes" height="100%" class="grants-table">
            <el-table-column label="组织节点" min-width="240">
              <template #default="{ row }">
                <div class="org-cell" :style="{ paddingLeft: `${row.depth * 20}px` }">
                  <el-tag size="small" :type="row.scope_type === 'tenant' ? 'primary' : 'info'" effect="plain">
                    {{ row.scope_type === "tenant" ? "租户" : "组织" }}
                  </el-tag>
                  <strong>{{ row.name }}</strong>
                  <small v-if="row.code" class="muted">{{ row.code }}</small>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="直接授权" width="110">
              <template #default="{ row }">
                <el-checkbox
                  v-model="row.granted"
                  :disabled="!isNodeEditable(row)"
                  @change="(val: unknown) => handleGrantedChange(row, val)"
                />
              </template>
            </el-table-column>
            <el-table-column label="向下共享（含子组织）" width="170">
              <template #default="{ row }">
                <el-checkbox
                  v-model="row.include_descendants"
                  :disabled="!isNodeEditable(row) || !row.granted || !supportsDescendants"
                />
              </template>
            </el-table-column>
            <el-table-column label="生效状态" width="130">
              <template #default="{ row }">
                <el-tag v-if="row.granted" type="success" effect="light" size="small">直接生效</el-tag>
                <el-tag v-else-if="row.inherited" type="primary" effect="light" size="small">继承生效</el-tag>
                <el-tag v-else type="info" effect="plain" size="small">未授权</el-tag>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty description="请先在顶部选择租户并在左侧选择一项资源" :image-size="72" />
            </template>
            </el-table>
          </div>

          <footer class="zz-table-footer">
            <span>共 {{ treeNodes.length }} 个组织节点</span>
            <span>勾选“直接授权”后可按需开启向下共享</span>
          </footer>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.grants-sheet-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  min-height: 74px;
  flex: 0 0 auto;
  padding: 0 28px;
  border-bottom: 1px solid var(--border-weak);
  background: #ffffff;
}

.grants-header-right {
  display: flex;
  align-items: center;
  gap: 16px;
  min-width: 0;
  align-self: stretch;
}

.grants-tabs {
  align-self: stretch;
  min-width: 0;
}

.grants-tabs :deep(.el-tabs__header),
.grants-tabs :deep(.el-tabs__nav-wrap),
.grants-tabs :deep(.el-tabs__nav-scroll),
.grants-tabs :deep(.el-tabs__nav) {
  height: 100%;
}

.grants-tabs :deep(.el-tabs__header) {
  margin: 0;
}

.grants-tabs :deep(.el-tabs__nav-wrap::after) {
  display: none;
}

.grants-tabs :deep(.el-tabs__item) {
  height: 100%;
  padding: 0 12px;
  font-size: 13px;
}

.grants-tabs :deep(.el-tabs__content) {
  display: none;
}

.grants-split {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  flex: 1 1 0;
  min-height: 0;
  background: #ffffff;
}

.resource-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border-weak);
  background: #f8fafd;
}

.resource-pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border-weak);
  font-size: 13px;
  color: var(--text-primary);
}

.resource-count {
  padding: 1px 7px;
  border-radius: 6px;
  background: var(--bg-muted);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.resource-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  overflow-y: auto;
  flex: 1 1 auto;
}

.resource-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease;
}

.resource-item:hover {
  background: #eef1fa;
}

.resource-item.active {
  border-color: #cfd5fa;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(29, 36, 51, 0.05);
}

.resource-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.resource-item-top strong {
  font-size: 13.5px;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-tag {
  font-size: 11px;
  color: var(--accent);
}

.muted {
  color: var(--text-tertiary);
  font-size: 12px;
}

.empty-tip {
  padding: 32px 16px;
  text-align: center;
  color: var(--text-tertiary);
  font-size: 13px;
}

.tree-pane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 0;
  background: #ffffff;
}

.tree-pane-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 56px;
  padding: 11px 20px;
  border-bottom: 1px solid #eef1f7;
  margin-bottom: 0;
  flex: 0 0 auto;
}

.tree-pane-header > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.tree-pane-header strong {
  font-size: 14px;
  color: var(--text-primary);
}

.grants-table {
  width: 100%;
}

.org-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 1180px) {
  .grants-sheet-header {
    flex-direction: column;
    align-items: flex-start;
    padding: 16px 20px 0;
    gap: 10px;
  }

  .grants-header-right {
    width: 100%;
    justify-content: space-between;
  }

  .grants-split {
    grid-template-columns: 1fr;
  }

  .resource-pane {
    border-right: 0;
    border-bottom: 1px solid var(--border-weak);
    max-height: 260px;
  }
}
</style>
