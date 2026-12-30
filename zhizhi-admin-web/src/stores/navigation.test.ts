import { describe, expect, it } from "vitest";

import {
  findNavigationContext,
  groupNavigationItems,
} from "@/stores/navigation";
import type { NavigationItem } from "@/types/rbac";

const SAMPLE_DIRECT_ITEMS: NavigationItem[] = [
  {
    key: "tenants",
    label: "租户管理",
    path: "/platform/tenants",
    permission_code: "",
    super_only: true,
    group_key: "platform-management",
    group_label: "平台管理",
  },
  {
    key: "roles",
    label: "角色权限",
    path: "/platform/roles",
    permission_code: "",
    super_only: true,
    group_key: "platform-management",
    group_label: "平台管理",
  },
  {
    key: "global-models",
    label: "模型库",
    path: "/global/models",
    permission_code: "",
    super_only: true,
    group_key: "global-assets",
    group_label: "全局资源库",
  },
  {
    key: "global-prompts",
    label: "系统提示词",
    path: "/global/prompts",
    permission_code: "",
    super_only: true,
    group_key: "global-assets",
    group_label: "全局资源库",
  },
  {
    key: "agents",
    label: "智能体管理",
    path: "/agents",
    permission_code: "llm.view",
    group_key: "tenant-agents",
    group_label: "租户与智能体",
  },
  {
    key: "scenes",
    label: "Scene 管理",
    path: "/scenes",
    permission_code: "scenes.view",
    group_key: "tenant-agents",
    group_label: "租户与智能体",
  },
  {
    key: "skills",
    label: "Skill 管理",
    path: "/skills",
    permission_code: "skills.view",
    group_key: "tenant-agents",
    group_label: "租户与智能体",
  },
  {
    key: "org",
    label: "组织管理",
    path: "/org",
    permission_code: "org.view",
    group_key: "org-governance",
    group_label: "组织与授权",
  },
  {
    key: "resource-grants",
    label: "统一资源授权",
    path: "/resource-grants",
    permission_code: "org.view",
    group_key: "org-governance",
    group_label: "组织与授权",
  },
  {
    key: "dashboard",
    label: "首页",
    path: "/",
    permission_code: "",
    group_key: "home",
    group_label: "首页",
  },
];

describe("four-pillar zero-overlap admin navigation", () => {
  it("groups items with super-admin global pillars on top and normalizes labels", () => {
    const groups = groupNavigationItems(SAMPLE_DIRECT_ITEMS);

    expect(groups.map((g) => g.key)).toEqual([
      "platform-management",
      "global-assets",
      "tenant-agents",
      "org-governance",
    ]);
    expect(groups.map((g) => g.label)).toEqual([
      "平台管理",
      "全局资源库",
      "租户与智能体",
      "组织与授权",
    ]);
    expect(groups[0].items.map((item) => item.path)).toEqual([
      "/platform/tenants",
      "/platform/roles",
    ]);
    expect(groups[1].items.map((item) => item.path)).toEqual([
      "/global/models",
      "/global/prompts",
    ]);
    expect(groups[2].items.map((item) => item.label)).toEqual([
      "智能体管理",
      "业务场景管理",
      "技能管理",
    ]);
    expect(groups[3].items.map((item) => item.label)).toEqual([
      "组织架构",
      "统一资源授权",
    ]);
  });

  it("deduplicates paths and excludes home/users entries from sidebar groups", () => {
    const groups = groupNavigationItems([
      ...SAMPLE_DIRECT_ITEMS,
      {
        key: "users",
        label: "用户管理",
        path: "/users",
        permission_code: "",
        group_key: "org-governance",
        group_label: "组织与授权",
      },
      {
        key: "agents-dup",
        label: "重复入口",
        path: "/agents",
        permission_code: "llm.view",
        group_key: "tenant-agents",
        group_label: "租户与智能体",
      },
    ]);

    const paths = groups.flatMap((g) => g.items.map((item) => item.path));
    expect(paths).not.toContain("/");
    expect(paths).not.toContain("/users");
    expect(paths.filter((p) => p === "/agents")).toHaveLength(1);
  });

  it("finds active group and item context by route path", () => {
    const groups = groupNavigationItems(SAMPLE_DIRECT_ITEMS);
    const match = findNavigationContext(groups, "/global/prompts");

    expect(match?.group.key).toBe("global-assets");
    expect(match?.group.label).toBe("全局资源库");
    expect(match?.item.label).toBe("系统提示词");
    expect(findNavigationContext(groups, "/")).toBeNull();
  });
});
