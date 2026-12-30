import type { PromptFragment, PromptFragmentGroup } from "@/api/platform";

export interface FragmentGroupTreeNode {
  group: PromptFragmentGroup;
  children: FragmentGroupTreeNode[];
  directCount: number;
  totalCount: number;
}

export function buildFragmentGroupTree(
  groups: PromptFragmentGroup[],
  fragments: PromptFragment[],
): FragmentGroupTreeNode[] {
  const countByGroup = new Map<string, number>();
  for (const fragment of fragments) {
    if (fragment.group_id) {
      countByGroup.set(fragment.group_id, (countByGroup.get(fragment.group_id) ?? 0) + 1);
    }
  }
  const sorted = [...groups].sort(
    (a, b) => a.sort_order - b.sort_order || a.name.localeCompare(b.name, "zh-CN"),
  );
  const childrenMap = new Map<string, PromptFragmentGroup[]>();
  const roots: PromptFragmentGroup[] = [];
  for (const group of sorted) {
    if (group.parent_id) {
      const list = childrenMap.get(group.parent_id) ?? [];
      list.push(group);
      childrenMap.set(group.parent_id, list);
    } else {
      roots.push(group);
    }
  }
  return roots.map((root) => {
    const childGroups = childrenMap.get(root.id) ?? [];
    const childNodes: FragmentGroupTreeNode[] = childGroups.map((child) => {
      const direct = countByGroup.get(child.id) ?? 0;
      return {
        group: child,
        children: [],
        directCount: direct,
        totalCount: direct,
      };
    });
    const direct = countByGroup.get(root.id) ?? 0;
    const total = direct + childNodes.reduce((sum, node) => sum + node.totalCount, 0);
    return {
      group: root,
      children: childNodes,
      directCount: direct,
      totalCount: total,
    };
  });
}

export function collectGroupFilterIds(
  groupId: string,
  groups: PromptFragmentGroup[],
): Set<string> {
  const result = new Set<string>([groupId]);
  for (const group of groups) {
    if (group.parent_id === groupId) {
      result.add(group.id);
    }
  }
  return result;
}
