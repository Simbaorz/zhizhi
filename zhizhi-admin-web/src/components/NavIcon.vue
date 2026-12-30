<script setup lang="ts">
defineProps<{
  name: string;
}>();
</script>

<template>
  <svg
    class="zhizhi-nav-svg"
    viewBox="0 0 20 20"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
  >
    <!-- Dashboard / Home -->
    <template v-if="name === 'dashboard'">
      <rect x="2.75" y="2.75" width="6" height="6" rx="1.5" stroke="currentColor" stroke-width="1.55" />
      <rect x="11.25" y="2.75" width="6" height="4.25" rx="1.4" stroke="currentColor" stroke-width="1.55" />
      <rect x="11.25" y="9.5" width="6" height="7.75" rx="1.5" stroke="currentColor" stroke-width="1.55" />
      <rect x="2.75" y="11.25" width="6" height="6" rx="1.5" stroke="currentColor" stroke-width="1.55" />
    </template>

    <!-- Group 1: Platform Management (平台管理) -->
    <template v-else-if="name === 'platform-management' || name === 'platform'">
      <rect x="2.5" y="3.25" width="15" height="10.5" rx="2" stroke="currentColor" stroke-width="1.55" />
      <path d="M7 16.75h6M10 13.75v3" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <path d="M6 7.5h8M6 10.25h4.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" opacity="0.7" />
    </template>

    <!-- Tenants (租户管理) -->
    <template v-else-if="name === 'tenants'">
      <path d="M3.5 16.75V4.75A1.5 1.5 0 0 1 5 3.25h6a1.5 1.5 0 0 1 1.5 1.5v12" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
      <path d="M12.5 8.25H15a1.5 1.5 0 0 1 1.5 1.5v7M2.25 16.75h15.5" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <path d="M6.5 6.75h3M6.5 10h3M6.5 13.25h3" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" />
    </template>

    <!-- Group 2: Global Assets (全局资源库) -->
    <template v-else-if="name === 'global-assets' || name === 'global-resources' || name === 'global'">
      <path d="M10 2.75 16.75 6.3 10 9.85 3.25 6.3 10 2.75Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
      <path d="M3.25 10.1 10 13.65l6.75-3.55" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M3.25 13.7 10 17.25l6.75-3.55" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
    </template>

    <!-- Group 3: Tenant & Agents (租户与智能体) -->
    <template v-else-if="name === 'tenant-agents' || name === 'workspace-management'">
      <rect x="3" y="3" width="14" height="14" rx="2.2" stroke="currentColor" stroke-width="1.55" />
      <path d="M3 7.5h14M8 7.5V17" stroke="currentColor" stroke-width="1.5" />
    </template>

    <!-- Tenant Defaults (默认模型与数据源) -->
    <template v-else-if="name === 'tenant-defaults'">
      <path d="M4 5.5h12M4 10h12M4 14.5h12" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
      <circle cx="7" cy="5.5" r="1.75" fill="var(--bg-panel, #fff)" stroke="currentColor" stroke-width="1.5" />
      <circle cx="13" cy="10" r="1.75" fill="var(--bg-panel, #fff)" stroke="currentColor" stroke-width="1.5" />
      <circle cx="9" cy="14.5" r="1.75" fill="var(--bg-panel, #fff)" stroke="currentColor" stroke-width="1.5" />
    </template>

    <!-- Group 4: Org & Governance (组织与授权) -->
    <template v-else-if="name === 'org-governance' || name === 'resource-distribution' || name === 'resource-grants'">
      <path d="M10 2.5 16.25 5.6v4.6c0 3.85-2.65 6.7-6.25 7.65-3.6-.95-6.25-3.8-6.25-7.65V5.6L10 2.5Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
      <path d="M7.5 10.1 9.25 11.85 12.75 8.35" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
    </template>

    <!-- Global Config (全局配置管理) -->
    <template v-else-if="name === 'global-config'">
      <path d="M3.5 6h13M3.5 14h13" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <circle cx="7.5" cy="6" r="2" fill="var(--bg-panel, #fff)" stroke="currentColor" stroke-width="1.55" />
      <circle cx="12.5" cy="14" r="2" fill="var(--bg-panel, #fff)" stroke="currentColor" stroke-width="1.55" />
    </template>

    <!-- Runtime Monitor (运行状态监控) -->
    <template v-else-if="name === 'runtime-monitor'">
      <rect x="2.5" y="3.5" width="15" height="13" rx="2.2" stroke="currentColor" stroke-width="1.55" />
      <path d="M5.25 10.5h2.25l1.4-3.1 2.2 5.2 1.4-2.1h2.25" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
    </template>

    <!-- Organization (组织管理) -->
    <template v-else-if="name === 'org'">
      <rect x="7" y="2.75" width="6" height="4.25" rx="1.2" stroke="currentColor" stroke-width="1.55" />
      <rect x="2.75" y="13" width="5.5" height="4.25" rx="1.2" stroke="currentColor" stroke-width="1.55" />
      <rect x="11.75" y="13" width="5.5" height="4.25" rx="1.2" stroke="currentColor" stroke-width="1.55" />
      <path d="M10 7v3M10 10H5.5v3M10 10h4.5v3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
    </template>

    <!-- Admin Accounts (管理员账号) -->
    <template v-else-if="name === 'accounts'">
      <circle cx="8.5" cy="6.5" r="3" stroke="currentColor" stroke-width="1.55" />
      <path d="M3.25 16.5c.45-2.75 2.55-4.5 5.25-4.5s4.8 1.75 5.25 4.5" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <path d="M14.5 8.25h3M16 6.75v3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
    </template>

    <!-- Roles (角色权限) -->
    <template v-else-if="name === 'roles'">
      <circle cx="7.75" cy="10" r="3.25" stroke="currentColor" stroke-width="1.55" />
      <path d="M11 10h6.25M14.75 10v2.5M17.25 10v1.75" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
    </template>

    <!-- Agents (智能体管理) -->
    <template v-else-if="name === 'agents'">
      <rect x="3.25" y="5" width="13.5" height="10.75" rx="2.8" stroke="currentColor" stroke-width="1.55" />
      <path d="M10 2.5V5" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <circle cx="7.75" cy="10.25" r="1.1" fill="currentColor" />
      <circle cx="12.25" cy="10.25" r="1.1" fill="currentColor" />
      <path d="M7.75 13h4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
    </template>

    <!-- Prompts (系统提示词) -->
    <template v-else-if="name === 'prompts' || name === 'global-prompts'">
      <path d="M5 3h7.5L16 6.5V16a1.25 1.25 0 0 1-1.25 1.25H5A1.25 1.25 0 0 1 3.75 16V4.25A1.25 1.25 0 0 1 5 3Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
      <path d="M6.75 9.25h6.5M6.75 12.5h4.25" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
    </template>

    <!-- MCP Tools (MCP 服务) -->
    <template v-else-if="name === 'mcp' || name === 'global-mcp'">
      <path d="M8 6.5 10.25 4.25a2.85 2.85 0 0 1 4.03 4.03L12.03 10.5" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <path d="M12 13.5 9.75 15.75a2.85 2.85 0 0 1-4.03-4.03L7.97 9.5" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
      <path d="M8.25 11.75 11.75 8.25" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
    </template>

    <!-- Variables (变量管理) -->
    <template v-else-if="name === 'variables' || name === 'global-variables'">
      <path d="M7 4.25c-1.5 0-2 .75-2 2v2c0 1-.5 1.75-1.5 1.75 1 0 1.5.75 1.5 1.75v2c0 1.25.5 2 2 2" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M13 4.25c1.5 0 2 .75 2 2v2c0 1 .5 1.75 1.5 1.75-1 0-1.5.75-1.5 1.75v2c0 1.25-.5 2-2 2" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" />
    </template>

    <!-- Scenes (业务场景管理) -->
    <template v-else-if="name === 'scenes'">
      <path d="M3.25 5.25A2 2 0 0 1 5.25 3.25H9a1.5 1.5 0 0 1 1.5 1.5v11.5l-1.25-.9a2 2 0 0 0-1.2-.4H5.25a2 2 0 0 1-2-2v-7.7Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
      <path d="M16.75 5.25a2 2 0 0 0-2-2H11a1.5 1.5 0 0 0-1.5 1.5v11.5l1.25-.9a2 2 0 0 1 1.2-.4h2.8a2 2 0 0 0 2-2v-7.7Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
    </template>

    <!-- Skills (技能管理) -->
    <template v-else-if="name === 'skills'">
      <path d="M11 2.75 4.75 10.75H10L9 17.25l6.25-8H10l1-6.5Z" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" />
    </template>

    <!-- Models (模型管理 / 分配) -->
    <template v-else-if="name === 'models' || name === 'global-models'">
      <rect x="5.5" y="5.5" width="9" height="9" rx="1.8" stroke="currentColor" stroke-width="1.55" />
      <path d="M8 2.75v2.75M12 2.75v2.75M8 14.5v2.75M12 14.5v2.75M2.75 8h2.75M2.75 12h2.75M14.5 8h2.75M14.5 12h2.75" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
    </template>

    <!-- Data Sources (数据源管理 / 分配) -->
    <template v-else-if="name === 'data-sources' || name === 'global-data-sources'">
      <ellipse cx="10" cy="5.25" rx="6.25" ry="2.25" stroke="currentColor" stroke-width="1.55" />
      <path d="M3.75 5.25v9.5c0 1.24 2.8 2.25 6.25 2.25s6.25-1.01 6.25-2.25v-9.5" stroke="currentColor" stroke-width="1.55" />
      <path d="M3.75 10c0 1.24 2.8 2.25 6.25 2.25s6.25-1.01 6.25-2.25" stroke="currentColor" stroke-width="1.55" />
    </template>

    <!-- Scene Git (场景 Git 授权) -->
    <template v-else-if="name === 'scene-git' || name === 'global-git'">
      <circle cx="5.75" cy="5.25" r="2" stroke="currentColor" stroke-width="1.55" />
      <circle cx="14.25" cy="6.25" r="2" stroke="currentColor" stroke-width="1.55" />
      <circle cx="5.75" cy="14.75" r="2" stroke="currentColor" stroke-width="1.55" />
      <path d="M5.75 7.25v5.5M14.25 8.25c0 2.75-2 3.75-8.5 3.75" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" />
    </template>

    <!-- Default fallback -->
    <template v-else>
      <circle cx="10" cy="10" r="6.5" stroke="currentColor" stroke-width="1.55" />
      <circle cx="10" cy="10" r="2" fill="currentColor" />
    </template>
  </svg>
</template>

<style scoped>
.zhizhi-nav-svg {
  width: 1em;
  height: 1em;
  display: block;
  flex-shrink: 0;
}
</style>
