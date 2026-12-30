import { createRouter, createWebHistory } from "vue-router";

import { useAuthStore } from "@/stores/auth";
import { useBootstrapStore } from "@/stores/bootstrap";
import { useNavigationStore } from "@/stores/navigation";
import AccountsView from "@/views/AccountsView.vue";
import AgentManagementView from "@/views/AgentManagementView.vue";
import DashboardView from "@/views/DashboardView.vue";
import GlobalAssetPageView from "@/views/GlobalAssetPageView.vue";
import GlobalConfigView from "@/views/GlobalConfigView.vue";
import LoginView from "@/views/LoginView.vue";
import OrganizationView from "@/views/OrganizationView.vue";
import RecoveryView from "@/views/RecoveryView.vue";
import ResourceGrantView from "@/views/ResourceGrantView.vue";
import RuntimeMonitorView from "@/views/RuntimeMonitorView.vue";
import ScenesView from "@/views/ScenesView.vue";
import SetupView from "@/views/SetupView.vue";
import SkillsView from "@/views/SkillsView.vue";
import TenantDefaultsView from "@/views/TenantDefaultsView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/setup",
      component: SetupView,
      meta: { title: "系统初始化", auth: false },
    },
    {
      path: "/recovery",
      component: RecoveryView,
      meta: { title: "安装状态恢复", auth: false },
    },
    {
      path: "/login",
      component: LoginView,
      meta: { title: "后台登录", auth: false },
    },
    {
      path: "/",
      component: DashboardView,
      meta: { title: "工作台首页", auth: true },
    },
    {
      path: "/dashboard",
      redirect: "/",
      meta: { auth: true },
    },

    // 1. 平台管理（仅超级管理员 · 系统底座与运维）
    {
      path: "/platform/tenants",
      component: GlobalAssetPageView,
      props: { asset: "tenants" },
      meta: { title: "租户管理", auth: true, superOnly: true },
    },
    {
      path: "/platform/roles",
      component: GlobalAssetPageView,
      props: { asset: "roles" },
      meta: { title: "角色权限", auth: true, superOnly: true },
    },
    {
      path: "/global-config",
      component: GlobalConfigView,
      meta: { title: "全局运行配置", auth: true, superOnly: true },
    },
    {
      path: "/runtime-monitor",
      component: RuntimeMonitorView,
      meta: { title: "运行状态监控", auth: true, superOnly: true },
    },

    // 2. 全局资源库（仅超级管理员 · 直达无套娃 Tab）
    {
      path: "/global/models",
      component: GlobalAssetPageView,
      props: { asset: "models" },
      meta: { title: "模型库", auth: true, superOnly: true },
    },
    {
      path: "/global/data-sources",
      component: GlobalAssetPageView,
      props: { asset: "data-sources" },
      meta: { title: "数据源库", auth: true, superOnly: true },
    },
    {
      path: "/global/mcp",
      component: GlobalAssetPageView,
      props: { asset: "mcp" },
      meta: { title: "MCP 工具中心", auth: true, superOnly: true },
    },
    {
      path: "/global/prompts",
      component: GlobalAssetPageView,
      props: { asset: "prompts" },
      meta: { title: "系统提示词", auth: true, superOnly: true },
    },
    {
      path: "/global/variables",
      component: GlobalAssetPageView,
      props: { asset: "variables" },
      meta: { title: "变量目录", auth: true, superOnly: true },
    },
    {
      path: "/global/git",
      component: GlobalAssetPageView,
      props: { asset: "git" },
      meta: { title: "场景 Git 仓库", auth: true, superOnly: true },
    },

    // 3. 租户与智能体（按顶部当前租户生效）
    {
      path: "/agents",
      component: AgentManagementView,
      meta: { title: "智能体管理", auth: true },
    },
    {
      path: "/scenes",
      component: ScenesView,
      meta: { title: "业务场景管理", auth: true },
    },
    {
      path: "/skills",
      component: SkillsView,
      meta: { title: "技能管理", auth: true },
    },
    {
      path: "/tenant-defaults",
      component: TenantDefaultsView,
      meta: { title: "默认模型与数据源", auth: true },
    },

    // 4. 组织与授权（按顶部当前租户生效）
    {
      path: "/org",
      component: OrganizationView,
      meta: { title: "组织架构", auth: true },
    },
    {
      path: "/accounts",
      component: AccountsView,
      meta: { title: "管理员账号", auth: true },
    },
    {
      path: "/resource-grants",
      component: ResourceGrantView,
      meta: { title: "统一资源授权", auth: true },
    },
    {
      path: "/:pathMatch(.*)*",
      redirect: "/",
    },
  ],
});

router.beforeEach(async (to) => {
  const bootstrapStore = useBootstrapStore();
  const authStore = useAuthStore();
  const navigationStore = useNavigationStore();
  if (!bootstrapStore.checked && !bootstrapStore.loading) {
    try {
      await bootstrapStore.refresh();
    } catch {
      return to.path === "/setup" ? true : "/setup";
    }
  }

  if (bootstrapStore.state === "setup_required") {
    return to.path === "/setup" ? true : "/setup";
  }
  if (bootstrapStore.state === "recovery_required") {
    return to.path === "/recovery" ? true : "/recovery";
  }
  if (bootstrapStore.state === null) {
    return to.path === "/setup" ? true : "/setup";
  }
  if (["/setup", "/recovery"].includes(to.path)) {
    return "/login";
  }

  const requiresAuth = to.meta.auth !== false;

  if (!authStore.sessionChecked && !authStore.loading) {
    await authStore.restoreSession();
  }

  if (!requiresAuth) {
    if (authStore.isAuthenticated && to.path === "/login") {
      return navigationStore.defaultPath;
    }
    return true;
  }

  if (!authStore.isAuthenticated) {
    return "/login";
  }

  if (to.meta.superOnly && !authStore.isSuper) {
    return navigationStore.defaultPath;
  }

  return true;
});
