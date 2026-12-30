<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { Refresh } from "@element-plus/icons-vue";

import { getPlatformGlobalConfig, savePlatformGlobalConfig } from "@/api/platform";
import { ApiError } from "@/api/http";
import { useUiStore } from "@/stores/ui";
import { formatDate } from "@/utils/format";

const ui = useUiStore();
const loading = ref(false);
const saving = ref(false);
const updatedAt = ref<string | null>(null);

const form = reactive({
  mcp_scan_interval_seconds: 60,
  mcp_max_concurrency: 4,
  agent_snapshot_refresh_interval_seconds: 300,
  version: 0,
});

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await getPlatformGlobalConfig();
    form.mcp_scan_interval_seconds = data.mcp_scan_interval_seconds;
    form.mcp_max_concurrency = data.mcp_max_concurrency;
    form.agent_snapshot_refresh_interval_seconds = data.agent_snapshot_refresh_interval_seconds;
    form.version = data.version;
    updatedAt.value = data.update_time;
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "加载全局配置失败",
    });
  } finally {
    loading.value = false;
  }
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    const saved = await savePlatformGlobalConfig({
      mcp_scan_interval_seconds: form.mcp_scan_interval_seconds,
      mcp_max_concurrency: form.mcp_max_concurrency,
      agent_snapshot_refresh_interval_seconds: form.agent_snapshot_refresh_interval_seconds,
      version: form.version,
    });
    form.version = saved.version;
    updatedAt.value = saved.update_time;
    ui.pushNotice({ tone: "success", title: "全局运行配置已保存" });
  } catch (err) {
    ui.pushNotice({
      tone: "danger",
      title: err instanceof ApiError ? err.message : "保存全局配置失败",
    });
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  void load();
});
</script>

<template>
  <div class="zz-flow-page global-config-page" v-loading="loading">
    <header class="zz-sheet-header">
      <div class="zz-sheet-heading">
        <h2>全局配置管理</h2>
        <p>维护平台运行参数，控制智能体快照热更新与 MCP 工具目录巡检频率，保存后自动生效。</p>
      </div>
      <div class="zz-sheet-actions">
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      </div>
    </header>

    <div class="zz-flow-body config-body">
      <section class="config-card">
        <div class="config-card-heading">
          <div>
            <h3>运行时热更新与工具同步</h3>
            <p>以下参数对所有租户与在线工作台实例统一生效，无需重启服务。</p>
          </div>
          <el-tag type="info" effect="plain" size="small">自动生效</el-tag>
        </div>

        <div class="config-settings-list">
          <div class="config-setting-row">
            <div class="config-setting-copy">
              <label for="snapshot-interval">智能体快照刷新周期</label>
              <p>提示词、智能体或全局变量变更后，各 Web API 实例在下一次周期内自动热更新。</p>
            </div>
            <div class="config-setting-value">
              <div class="config-setting-control">
                <el-input-number
                  id="snapshot-interval"
                  v-model="form.agent_snapshot_refresh_interval_seconds"
                  :min="10"
                  :max="3600"
                  :step="30"
                  controls-position="right"
                />
                <span>秒</span>
              </div>
              <small>10～3600 秒 · 默认 300 秒</small>
            </div>
          </div>

          <div class="config-setting-row">
            <div class="config-setting-copy">
              <label for="mcp-scan-interval">MCP 服务扫描间隔</label>
              <p>定期巡检已启用的远端 MCP 服务，自动同步到期的工具目录定义。</p>
            </div>
            <div class="config-setting-value">
              <div class="config-setting-control">
                <el-input-number
                  id="mcp-scan-interval"
                  v-model="form.mcp_scan_interval_seconds"
                  :min="5"
                  :max="3600"
                  :step="5"
                  controls-position="right"
                />
                <span>秒</span>
              </div>
              <small>5～3600 秒 · 默认 60 秒</small>
            </div>
          </div>

          <div class="config-setting-row">
            <div class="config-setting-copy">
              <label for="mcp-concurrency">MCP 同步最大并发数</label>
              <p>同时刷新远端 MCP 服务工具定义的最大并发连接数，超出部分排队等待。</p>
            </div>
            <div class="config-setting-value">
              <div class="config-setting-control">
                <el-input-number
                  id="mcp-concurrency"
                  v-model="form.mcp_max_concurrency"
                  :min="1"
                  :max="16"
                  controls-position="right"
                />
                <span>个</span>
              </div>
              <small>1～16 个 · 默认 4 个</small>
            </div>
          </div>
        </div>

        <footer class="config-footer">
          <span class="config-meta">
            <i />
            {{ updatedAt ? `最近保存：${formatDate(updatedAt)}（版本 v${form.version}）` : "当前使用系统默认参数" }}
          </span>
          <el-button type="primary" :loading="saving" @click="save">保存全局配置</el-button>
        </footer>
      </section>
    </div>
  </div>
</template>

<style scoped>
.config-body {
  width: 100%;
}

.config-card {
  width: 100%;
  border: 1px solid var(--border-weak);
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
  overflow: hidden;
}

.config-card-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 24px;
  border-bottom: 1px solid #eef1f7;
  background: #ffffff;
}

.config-card-heading h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 680;
  color: var(--text-primary);
}

.config-card-heading p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.config-settings-list {
  background: #ffffff;
}

.config-setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 32px;
  padding: 20px 24px;
}

.config-setting-row + .config-setting-row {
  border-top: 1px solid var(--border-weak);
}

.config-setting-copy {
  min-width: 0;
}

.config-setting-copy label {
  font-size: 14px;
  font-weight: 640;
  color: var(--text-primary);
}

.config-setting-copy p {
  margin: 5px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary);
  line-height: 1.6;
}

.config-setting-value {
  flex: 0 0 200px;
}

.config-setting-control {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: var(--text-secondary);
}

.config-setting-control .el-input-number {
  width: 156px;
}

.config-setting-value small {
  display: block;
  margin-top: 6px;
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.config-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 24px;
  border-top: 1px solid #eef1f7;
  background: #fcfdfe;
}

.config-meta {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.config-meta i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
}

@media (max-width: 720px) {
  .config-setting-row {
    flex-direction: column;
    align-items: flex-start;
    gap: 14px;
  }
}
</style>
