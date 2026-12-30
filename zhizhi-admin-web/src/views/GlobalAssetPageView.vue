<script setup lang="ts">
import { computed } from "vue";
import zhCn from "element-plus/es/locale/lang/zh-cn";

import DataSourcesView from "@/views/DataSourcesView.vue";
import GitRepositoryManagementView from "@/views/GitRepositoryManagementView.vue";
import McpManagementView from "@/views/McpManagementView.vue";
import ModelManagementView from "@/views/ModelManagementView.vue";
import OrganizationView from "@/views/OrganizationView.vue";
import PromptManagementView from "@/views/PromptManagementView.vue";
import RolesView from "@/views/RolesView.vue";
import VariableManagementView from "@/views/VariableManagementView.vue";

export type GlobalAssetPageKind =
  | "tenants"
  | "roles"
  | "models"
  | "data-sources"
  | "mcp"
  | "prompts"
  | "variables"
  | "git";

const props = defineProps<{ asset: GlobalAssetPageKind }>();

const metaMap: Record<GlobalAssetPageKind, { title: string; subtitle: string }> = {
  tenants: {
    title: "租户管理",
    subtitle: "创建并维护平台企业租户空间与生命周期，仅超级管理员可操作。",
  },
  roles: {
    title: "角色权限",
    subtitle: "统一维护管理员角色定义、权限边界与向下委派能力。",
  },
  models: {
    title: "模型库",
    subtitle: "登记平台级大语言模型与视觉模型，支持连通性检测与安全凭据管理。",
  },
  "data-sources": {
    title: "数据源库",
    subtitle: "登记平台级只读业务数据库与逻辑标签，供授权给租户后安全查询。",
  },
  mcp: {
    title: "MCP 工具中心",
    subtitle: "接入远端 Streamable HTTP MCP 服务，统一管理工具发现、重命名与参数注入/屏蔽。",
  },
  prompts: {
    title: "系统提示词",
    subtitle: "维护可复用提示词片段分组、系统提示词模板编排与模拟渲染预览。",
  },
  variables: {
    title: "变量目录",
    subtitle: "管理平台自定义全局变量（custom.*）并查阅内置系统与会话变量。",
  },
  git: {
    title: "场景 Git 仓库",
    subtitle: "登记用于业务场景 Wiki 同步的远端 Git 仓库与访问凭据。",
  },
};

const pageMeta = computed(() => metaMap[props.asset]);
</script>

<template>
  <div class="global-management-page direct-asset-page">
    <header class="zz-sheet-header">
      <div class="zz-sheet-heading">
        <h2>{{ pageMeta.title }}</h2>
        <p>{{ pageMeta.subtitle }}</p>
      </div>
    </header>

    <el-config-provider :locale="zhCn">
      <section class="global-management-body admin-management-page" :aria-label="pageMeta.title">
        <OrganizationView v-if="asset === 'tenants'" mode="global" />
        <RolesView v-else-if="asset === 'roles'" />
        <ModelManagementView v-else-if="asset === 'models'" mode="global" />
        <DataSourcesView v-else-if="asset === 'data-sources'" mode="global" />
        <McpManagementView v-else-if="asset === 'mcp'" />
        <PromptManagementView v-else-if="asset === 'prompts'" />
        <VariableManagementView v-else-if="asset === 'variables'" />
        <GitRepositoryManagementView v-else mode="global" />
      </section>
    </el-config-provider>
  </div>
</template>

<style scoped>
.direct-asset-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  gap: 0;
  background: var(--bg-canvas);
}
</style>
