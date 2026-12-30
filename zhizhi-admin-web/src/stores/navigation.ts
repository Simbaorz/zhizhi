import { computed } from "vue";
import { defineStore } from "pinia";

import { useAuthStore } from "@/stores/auth";
import type { NavigationItem } from "@/types/rbac";

export interface NavigationGroup {
  key: string;
  label: string;
  items: NavigationItem[];
}

const CANONICAL_GROUP_ORDER = [
  "platform-management",
  "global-assets",
  "tenant-agents",
  "org-governance",
] as const;

const GROUP_LABELS: Record<string, string> = {
  "platform-management": "平台管理",
  "global-assets": "全局资源库",
  "tenant-agents": "租户与智能体",
  "org-governance": "组织与授权",
};

export function normalizeNavigationLabel(item: Pick<NavigationItem, "key" | "label">): string {
  if (item.key === "skills") return "技能管理";
  if (item.key === "scenes") return "业务场景管理";
  if (item.key === "org") return "组织架构";
  return item.label;
}

function canonicalizeNavigationItems(items: NavigationItem[]): NavigationItem[] {
  const result: NavigationItem[] = [];
  const seenPaths = new Set<string>();

  for (const raw of items) {
    if (raw.key === "dashboard" || raw.key === "users") continue;
    if (seenPaths.has(raw.path)) continue;
    seenPaths.add(raw.path);
    result.push({
      ...raw,
      label: normalizeNavigationLabel(raw),
    });
  }

  return result;
}

export function groupNavigationItems(items: NavigationItem[]): NavigationGroup[] {
  const normalized = canonicalizeNavigationItems(items);
  const groupOrder: string[] = [];
  const groupMap = new Map<string, NavigationGroup>();

  for (const item of normalized) {
    const key = item.group_key?.trim() || "tenant-agents";
    const label = GROUP_LABELS[key] || item.group_label?.trim() || "租户与智能体";
    let group = groupMap.get(key);
    if (!group) {
      group = { key, label, items: [] };
      groupMap.set(key, group);
      groupOrder.push(key);
    }
    group.items.push(item);
  }

  groupOrder.sort((a, b) => {
    const ia = CANONICAL_GROUP_ORDER.indexOf(a as (typeof CANONICAL_GROUP_ORDER)[number]);
    const ib = CANONICAL_GROUP_ORDER.indexOf(b as (typeof CANONICAL_GROUP_ORDER)[number]);
    const oa = ia === -1 ? 99 : ia;
    const ob = ib === -1 ? 99 : ib;
    return oa - ob;
  });

  return groupOrder
    .map((key) => groupMap.get(key)!)
    .filter((group) => group.items.length > 0);
}

export function findNavigationContext(
  groups: NavigationGroup[],
  path: string,
): { group: NavigationGroup; item: NavigationItem } | null {
  for (const group of groups) {
    const matched = group.items.find((item) => item.path === path);
    if (matched) {
      return { group, item: matched };
    }
  }
  return null;
}

export const useNavigationStore = defineStore("navigation", () => {
  const authStore = useAuthStore();

  const items = computed(() => canonicalizeNavigationItems(authStore.navigation));
  const groups = computed(() => groupNavigationItems(authStore.navigation));
  const defaultPath = computed(() => "/");

  function findByPath(path: string): { group: NavigationGroup; item: NavigationItem } | null {
    return findNavigationContext(groups.value, path);
  }

  return {
    items,
    groups,
    defaultPath,
    findByPath,
  };
});
