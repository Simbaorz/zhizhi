import { describe, expect, it } from "vitest";

import type { PromptFragment, PromptFragmentGroup } from "@/api/platform";
import { buildFragmentGroupTree, collectGroupFilterIds } from "@/utils/promptGroups";

const groups: PromptFragmentGroup[] = [
  { id: "g-main", name: "主智能体", parent_id: null, sort_order: 1, version: 1, update_time: null },
  { id: "g-common", name: "通用规范", parent_id: "g-main", sort_order: 1, version: 1, update_time: null },
  { id: "g-tools", name: "工具引导", parent_id: "g-main", sort_order: 2, version: 1, update_time: null },
  { id: "g-sub", name: "子智能体", parent_id: null, sort_order: 2, version: 1, update_time: null },
];

const fragments: PromptFragment[] = [
  {
    id: "f-1",
    name: "身份",
    description: "",
    group_id: "g-common",
    tags: [],
    content: "你是致知。",
    status: "active",
    version: 1,
    references: [],
    update_time: null,
  },
  {
    id: "f-2",
    name: "工具",
    description: "",
    group_id: "g-tools",
    tags: [],
    content: "只读工具",
    status: "active",
    version: 1,
    references: [],
    update_time: null,
  },
  {
    id: "f-3",
    name: "直属片段",
    description: "",
    group_id: "g-main",
    tags: [],
    content: "顶层",
    status: "active",
    version: 1,
    references: [],
    update_time: null,
  },
];

describe("promptGroups", () => {
  it("builds a two-level group tree with rolled-up counts", () => {
    const tree = buildFragmentGroupTree(groups, fragments);
    expect(tree).toHaveLength(2);
    expect(tree[0]?.group.id).toBe("g-main");
    expect(tree[0]?.directCount).toBe(1);
    expect(tree[0]?.totalCount).toBe(3);
    expect(tree[0]?.children.map((c) => c.group.id)).toEqual(["g-common", "g-tools"]);
    expect(tree[1]?.totalCount).toBe(0);
  });

  it("collects parent and child group IDs for filtering", () => {
    const ids = collectGroupFilterIds("g-main", groups);
    expect(Array.from(ids).sort()).toEqual(["g-common", "g-main", "g-tools"]);
    expect(Array.from(collectGroupFilterIds("g-common", groups))).toEqual(["g-common"]);
  });
});
