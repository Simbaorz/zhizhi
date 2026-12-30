<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { Delete, Edit, Plus, Refresh } from "@element-plus/icons-vue";
import { ElMessageBox } from "element-plus";

import {
  createVariable,
  deleteVariable,
  listVariables,
  updateVariable,
  type CustomVariableRecord,
  type VariableDefinition,
} from "@/api/platform";
import { ApiError } from "@/api/http";
import { useUiStore } from "@/stores/ui";

const ui = useUiStore();
const loading = ref(false);
const saving = ref(false);
const builtin = ref<VariableDefinition[]>([]);
const custom = ref<CustomVariableRecord[]>([]);
const keyword = ref("");
const activeTab = ref<"custom" | "builtin">("custom");

const dialogOpen = ref(false);
const editingKey = ref<string | null>(null);
const form = reactive({
  key: "custom.",
  name: "",
  description: "",
  valueType: "string" as "string" | "json",
  valueText: "",
  version: 0,
});

const filteredCustom = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  if (!q) return custom.value;
  return custom.value.filter(
    (item) =>
      item.key.toLowerCase().includes(q)
      || item.name.toLowerCase().includes(q)
      || item.description.toLowerCase().includes(q),
  );
});

const filteredBuiltin = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  if (!q) return builtin.value;
  return builtin.value.filter(
    (item) =>
      item.key.toLowerCase().includes(q)
      || item.name.toLowerCase().includes(q)
      || item.description.toLowerCase().includes(q),
  );
});

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await listVariables();
    builtin.value = data.builtin;
    custom.value = data.custom;
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载变量目录失败",
    });
  } finally {
    loading.value = false;
  }
}

function formatValue(val: unknown): string {
  return typeof val === "string" ? val : JSON.stringify(val, null, 2);
}

function openCreate(): void {
  editingKey.value = null;
  form.key = "custom.";
  form.name = "";
  form.description = "";
  form.valueType = "string";
  form.valueText = "";
  form.version = 0;
  dialogOpen.value = true;
}

function openEdit(row: CustomVariableRecord): void {
  editingKey.value = row.key;
  form.key = row.key;
  form.name = row.name;
  form.description = row.description;
  form.valueType = typeof row.value === "string" ? "string" : "json";
  form.valueText = typeof row.value === "string" ? row.value : JSON.stringify(row.value, null, 2);
  form.version = row.version;
  dialogOpen.value = true;
}

function parseValueInput(raw: string, mode: "string" | "json"): unknown {
  if (mode === "string") {
    return raw;
  }
  return JSON.parse(raw);
}

async function submit(): Promise<void> {
  if (!form.key.trim()) {
    ui.pushNotice({ tone: "danger", title: "请填写变量 Key（如 custom.company_name）" });
    return;
  }
  let parsedValue: unknown;
  try {
    parsedValue = parseValueInput(form.valueText, form.valueType);
  } catch {
    ui.pushNotice({ tone: "danger", title: "JSON 格式无效，请检查变量值或切换为字符串类型" });
    return;
  }
  saving.value = true;
  try {
    const payload = {
      key: form.key.trim(),
      name: form.name.trim() || form.key.trim(),
      description: form.description.trim(),
      value: parsedValue,
      version: form.version,
    };
    if (editingKey.value) {
      await updateVariable(editingKey.value, payload);
      ui.pushNotice({ tone: "success", title: "全局变量已更新" });
    } else {
      await createVariable(payload);
      ui.pushNotice({ tone: "success", title: "全局变量已创建" });
    }
    dialogOpen.value = false;
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存变量失败",
    });
  } finally {
    saving.value = false;
  }
}

async function handleDelete(row: CustomVariableRecord): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除全局变量「${row.key}」吗？若仍被提示词或 MCP 配置引用将阻止删除。`,
      "删除全局变量",
      { type: "warning", confirmButtonText: "确认删除", cancelButtonText: "取消" },
    );
  } catch {
    return;
  }
  try {
    await deleteVariable(row.key, row.version);
    ui.pushNotice({ tone: "success", title: "全局变量已删除" });
    await load();
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "删除变量失败",
    });
  }
}

onMounted(() => {
  void load();
});
</script>

<template>
  <div class="platform-subpage">
    <div class="zz-table-card">
      <div class="zz-table-card-toolbar">
        <div class="platform-toolbar-left">
          <div class="zz-segments" role="tablist" aria-label="变量类型">
            <button
              type="button"
              role="tab"
              :aria-selected="activeTab === 'custom'"
              :class="{ selected: activeTab === 'custom' }"
              @click="activeTab = 'custom'"
            >
              自定义全局变量 ({{ custom.length }})
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="activeTab === 'builtin'"
              :class="{ selected: activeTab === 'builtin' }"
              @click="activeTab = 'builtin'"
            >
              内置系统与会话变量 ({{ builtin.length }})
            </button>
          </div>
          <el-input
            v-model="keyword"
            placeholder="搜索变量 Key、名称或说明"
            clearable
            style="width: 260px"
          />
        </div>
        <div class="platform-toolbar-right">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button v-if="activeTab === 'custom'" type="primary" :icon="Plus" @click="openCreate">
            新建全局变量
          </el-button>
        </div>
      </div>

      <div class="zz-table-region">
      <el-table
        v-if="activeTab === 'custom'"
        v-loading="loading"
        :data="filteredCustom"
        height="100%"
        class="platform-table"
      >
        <el-table-column label="变量 Key" min-width="200">
          <template #default="{ row }">
            <code class="mono-pill">{{ row.key }}</code>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="160" />
        <el-table-column label="当前值" min-width="240">
          <template #default="{ row }">
            <pre class="value-preview">{{ formatValue(row.value) }}</pre>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="用途说明" min-width="220" show-overflow-tooltip />
        <el-table-column label="操作" width="140" align="right">
          <template #default="{ row }">
            <el-button link type="primary" :icon="Edit" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" :icon="Delete" @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty
            description="暂无自定义全局变量，点击右上角「新建全局变量」可在提示词模板或 MCP 请求头/参数中复用"
            :image-size="68"
          />
        </template>
      </el-table>

      <el-table
        v-else
        v-loading="loading"
        :data="filteredBuiltin"
        height="100%"
        class="platform-table"
      >
        <el-table-column label="变量 Key" min-width="220">
          <template #default="{ row }">
            <code class="mono-pill">{{ row.key }}</code>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="150" />
        <el-table-column label="作用域" width="110">
          <template #default="{ row }">
            <el-tag :type="row.category === 'system' ? 'primary' : 'info'" effect="light" size="small">
              {{ row.category === "system" ? "系统变量" : "会话变量" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="提示词可用" width="120">
          <template #default="{ row }">
            <el-tag :type="row.prompt_allowed ? 'success' : 'warning'" effect="light" size="small">
              {{ row.prompt_allowed ? "允许引用" : "仅 MCP 注入" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="说明" min-width="280" />
        <el-table-column prop="example" label="示例" min-width="180" show-overflow-tooltip />
        <template #empty>
          <el-empty description="没有匹配的内置变量" :image-size="68" />
        </template>
      </el-table>
      </div>

      <footer class="zz-table-footer">
        <span>共 {{ activeTab === "custom" ? filteredCustom.length : filteredBuiltin.length }} 条记录</span>
        <span>自定义变量前缀统一为 custom.*，可在提示词与 MCP 规则中复用</span>
      </footer>
    </div>

    <el-dialog
      v-model="dialogOpen"
      :title="editingKey ? '编辑全局变量' : '新建全局变量'"
      width="540px"
      align-center
      destroy-on-close
    >
      <el-form label-position="top">
        <el-form-item label="变量 Key" required>
          <el-input
            v-model="form.key"
            :disabled="Boolean(editingKey)"
            placeholder="例如：custom.company_brand"
          />
          <small class="field-hint">格式：custom.小写字母开头的字母/数字/下划线</small>
        </el-form-item>
        <el-form-item label="显示名称">
          <el-input v-model="form.name" placeholder="例如：企业品牌名称" />
        </el-form-item>
        <el-form-item label="值类型">
          <el-radio-group v-model="form.valueType" size="small">
            <el-radio-button value="string">字符串（原样保存）</el-radio-button>
            <el-radio-button value="json">JSON（数字/布尔/对象/数组）</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="form.valueType === 'string' ? '变量值（字符串）' : '变量值（合法 JSON）'" required>
          <el-input
            v-model="form.valueText"
            type="textarea"
            :rows="4"
            :placeholder="form.valueType === 'string' ? '原样按字符串保存' : '例如：123 / true / {&quot;k&quot;: &quot;v&quot;}'"
          />
        </el-form-item>
        <el-form-item label="用途说明">
          <el-input v-model="form.description" type="textarea" :rows="2" placeholder="可选说明" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.platform-subpage {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  padding: 0;
  background: transparent;
}

.platform-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.platform-toolbar-left,
.platform-toolbar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.mono-pill {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--bg-muted);
  color: var(--accent-strong);
  font-family: var(--font-mono);
  font-size: 12px;
}

.value-preview {
  margin: 0;
  max-height: 76px;
  overflow: auto;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-all;
}

.field-hint {
  color: var(--text-tertiary);
  font-size: 12px;
}
</style>
