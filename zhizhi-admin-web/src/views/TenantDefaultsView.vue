<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import zhCn from "element-plus/es/locale/lang/zh-cn";

import { useAuthStore } from "@/stores/auth";
import DataSourcesView from "@/views/DataSourcesView.vue";
import ModelManagementView from "@/views/ModelManagementView.vue";

type DefaultsTab = "model" | "data-source";

const authStore = useAuthStore();
const route = useRoute();
const router = useRouter();

const canViewModel = computed(
  () => authStore.isSuper || authStore.permissionCodes.includes("llm.view"),
);
const canViewDataSource = computed(
  () => authStore.isSuper || authStore.permissionCodes.includes("data_sources.view"),
);

const activeTab = computed<DefaultsTab>({
  get: () => {
    if (route.query.tab === "data-source" && canViewDataSource.value) return "data-source";
    if (canViewModel.value) return "model";
    return "data-source";
  },
  set: (value) => {
    void router.replace({ path: "/tenant-defaults", query: { ...route.query, tab: value } });
  },
});
</script>

<template>
  <div class="global-management-page tenant-defaults-page">
    <header class="zz-sheet-header">
      <div class="zz-sheet-heading">
        <h2>默认模型与数据源</h2>
        <p>为当前租户或组织指定默认推理模型与运行数据源；资源授权请前往「组织与授权 → 统一资源授权」。</p>
      </div>
      <div class="zz-segments" role="tablist" aria-label="默认运行绑定切换">
        <button
          v-if="canViewModel"
          type="button"
          role="tab"
          :aria-selected="activeTab === 'model'"
          :class="{ selected: activeTab === 'model' }"
          @click="activeTab = 'model'"
        >
          默认模型绑定
        </button>
        <button
          v-if="canViewDataSource"
          type="button"
          role="tab"
          :aria-selected="activeTab === 'data-source'"
          :class="{ selected: activeTab === 'data-source' }"
          @click="activeTab = 'data-source'"
        >
          默认数据源绑定
        </button>
      </div>
    </header>

    <el-config-provider :locale="zhCn">
      <section class="global-management-body admin-management-page" aria-label="默认模型与数据源绑定">
        <ModelManagementView v-if="activeTab === 'model' && canViewModel" mode="tenant" bindings-only />
        <DataSourcesView v-else-if="canViewDataSource" mode="tenant" bindings-only />
      </section>
    </el-config-provider>
  </div>
</template>

<style scoped>
.tenant-defaults-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--bg-canvas);
}
</style>
