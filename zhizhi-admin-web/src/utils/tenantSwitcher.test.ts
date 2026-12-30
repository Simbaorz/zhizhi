import { describe, expect, it } from "vitest";

import type { AdminScopeRef, ScopeCatalogNode } from "@/types/admin";
import {
  buildTenantSwitcherOptions,
  deriveTenantMonogram,
  filterTenantSwitcherOptions,
  splitHighlightSegments,
  tenantOptionMetaText,
} from "./tenantSwitcher";

function tenantScope(id: string): AdminScopeRef {
  return {
    scope_type: "tenant",
    scope_tenant_id: id,
    scope_organization_unit_id: "",
  };
}

describe("deriveTenantMonogram", () => {
  it("uses first CJK character for Chinese tenant names", () => {
    expect(deriveTenantMonogram("致知总部平台")).toBe("致");
    expect(deriveTenantMonogram("政企客户事业部")).toBe("政");
  });

  it("uses first two alphanumeric characters for Latin names", () => {
    expect(deriveTenantMonogram("cBSS")).toBe("cB");
    expect(deriveTenantMonogram("AI-Core")).toBe("AI");
  });

  it("falls back to code or default character when name is blank", () => {
    expect(deriveTenantMonogram("", "cbss-core")).toBe("cb");
    expect(deriveTenantMonogram("   ", "")).toBe("租");
  });
});

describe("buildTenantSwitcherOptions", () => {
  const nodes: ScopeCatalogNode[] = [
    {
      scope: tenantScope("t-cbss"),
      label: "cBSS",
      tenant_name: "cBSS",
      tenant_code: "cbss-core",
    },
    {
      scope: tenantScope("t-zhizhi"),
      label: "致知总部平台",
      tenant_name: "致知总部平台",
      tenant_code: "zhizhi-hq",
    },
    {
      scope: {
        scope_type: "organization_unit",
        scope_tenant_id: "t-org-only",
        scope_organization_unit_id: "ou-1",
      },
      label: "研发部",
      tenant_name: "政企客户",
      tenant_code: "gov-ent",
    },
  ];

  it("builds deduplicated sorted options with name, code, and monogram", () => {
    const options = buildTenantSwitcherOptions(
      [tenantScope("t-zhizhi"), tenantScope("t-cbss"), tenantScope("t-cbss"), tenantScope("t-org-only")],
      nodes,
    );

    expect(options).toHaveLength(3);
    expect(options.find((item) => item.tenantId === "t-cbss")).toMatchObject({
      name: "cBSS",
      code: "cbss-core",
      badge: "cB",
    });
    expect(options.find((item) => item.tenantId === "t-org-only")).toMatchObject({
      name: "政企客户",
      code: "gov-ent",
      badge: "政",
    });
  });

  it("falls back to tenantId when catalog node is absent", () => {
    const options = buildTenantSwitcherOptions([tenantScope("tenant-raw")], []);
    expect(options).toEqual([
      {
        tenantId: "tenant-raw",
        name: "tenant-raw",
        code: "",
        badge: "te",
        searchText: "tenant-raw",
      },
    ]);
  });
});

describe("tenantOptionMetaText", () => {
  it("always displays tenant_code when present (including when same as name) and never falls back to raw tenantId", () => {
    expect(
      tenantOptionMetaText({
        tenantId: "316dcbe7f9914c8684d08fad459690cc",
        name: "cBSS",
        code: "cbss-core",
        badge: "cB",
        searchText: "cbss cbss-core 316dcbe7f9914c8684d08fad459690cc",
      }),
    ).toBe("cbss-core");

    expect(
      tenantOptionMetaText({
        tenantId: "316dcbe7f9914c8684d08fad459690cc",
        name: "cBSS",
        code: "cBSS",
        badge: "cB",
        searchText: "cbss 316dcbe7f9914c8684d08fad459690cc",
      }),
    ).toBe("cBSS");

    expect(
      tenantOptionMetaText({
        tenantId: "316dcbe7f9914c8684d08fad459690cc",
        name: "cBSS",
        code: "",
        badge: "cB",
        searchText: "cbss 316dcbe7f9914c8684d08fad459690cc",
      }),
    ).toBe("");
  });
});

describe("filterTenantSwitcherOptions", () => {
  const options = buildTenantSwitcherOptions(
    [tenantScope("t-1"), tenantScope("t-2"), tenantScope("t-3")],
    [
      {
        scope: tenantScope("t-1"),
        label: "cBSS",
        tenant_name: "cBSS",
        tenant_code: "cbss-core",
      },
      {
        scope: tenantScope("t-2"),
        label: "cBSS 联调沙箱",
        tenant_name: "cBSS 联调沙箱",
        tenant_code: "cbss-uat",
      },
      {
        scope: tenantScope("t-3"),
        label: "致知总部平台",
        tenant_name: "致知总部平台",
        tenant_code: "zhizhi-hq",
      },
    ],
  );

  it("returns all options when query is blank", () => {
    expect(filterTenantSwitcherOptions(options, "   ")).toHaveLength(3);
  });

  it("filters case-insensitively across name, code, and multi-token queries", () => {
    expect(filterTenantSwitcherOptions(options, "CBSS").map((o) => o.tenantId)).toEqual([
      "t-1",
      "t-2",
    ]);
    expect(filterTenantSwitcherOptions(options, "cbss uat").map((o) => o.tenantId)).toEqual([
      "t-2",
    ]);
    expect(filterTenantSwitcherOptions(options, "hq").map((o) => o.tenantId)).toEqual([
      "t-3",
    ]);
    expect(filterTenantSwitcherOptions(options, "不存在")).toEqual([]);
  });
});

describe("splitHighlightSegments", () => {
  it("splits matched substrings case-insensitively without HTML injection", () => {
    expect(splitHighlightSegments("cBSS 联调沙箱", "cbss")).toEqual([
      { text: "cBSS", matched: true },
      { text: " 联调沙箱", matched: false },
    ]);

    expect(splitHighlightSegments("cbss-core", "cb core")).toEqual([
      { text: "cb", matched: true },
      { text: "ss-", matched: false },
      { text: "core", matched: true },
    ]);
  });

  it("merges overlapping highlight ranges cleanly", () => {
    expect(splitHighlightSegments("cbss", "cb bs")).toEqual([
      { text: "cbs", matched: true },
      { text: "s", matched: false },
    ]);
  });

  it("returns full text unmatched when query is empty or has no match", () => {
    expect(splitHighlightSegments("致知总部", "")).toEqual([
      { text: "致知总部", matched: false },
    ]);
    expect(splitHighlightSegments("致知总部", "xyz")).toEqual([
      { text: "致知总部", matched: false },
    ]);
  });
});
