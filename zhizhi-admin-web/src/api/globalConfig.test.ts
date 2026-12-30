import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getMicroCompactTools,
  getPlatformGlobalConfig,
  savePlatformGlobalConfigSection,
} from "@/api/platform";

describe("platform global config api", () => {
  beforeEach(() => {
    vi.stubGlobal("window", { location: { origin: "https://admin.local" } });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("loads sectioned global config snapshot", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          context_compaction: {
            section: "context_compaction",
            config: { full_compaction_enabled: true },
            version: 1,
            update_time: null,
          },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await getPlatformGlobalConfig();
    expect(res.context_compaction.version).toBe(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "https://admin.local/api/admin/global-config",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("loads micro compact tool catalog", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          default_excluded_tool_names: ["ask_user", "delegate_agent", "skill"],
          builtin_groups: [],
          mcp_servers: [],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const catalog = await getMicroCompactTools();
    expect(catalog.default_excluded_tool_names).toContain("ask_user");
    expect(fetchMock).toHaveBeenCalledWith(
      "https://admin.local/api/admin/global-config/micro-compact-tools",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("saves one config section with optimistic lock version", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          section: "security",
          config: {
            login_throttle_enabled: true,
            login_throttle_max_failures: 6,
            login_throttle_window_seconds: 300,
            login_throttle_lockout_seconds: 900,
          },
          version: 2,
          update_time: "2026-12-30T00:00:00Z",
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const saved = await savePlatformGlobalConfigSection("security", {
      config: {
        login_throttle_enabled: true,
        login_throttle_max_failures: 6,
        login_throttle_window_seconds: 300,
        login_throttle_lockout_seconds: 900,
      },
      version: 1,
    });
    expect(saved.version).toBe(2);
    expect(fetchMock).toHaveBeenCalledWith(
      "https://admin.local/api/admin/global-config/security",
      expect.objectContaining({ method: "PUT" }),
    );
  });
});

import {
  applyDisplayUnitUpdate,
  isSectionConfigDirty,
  normalizeToolNameList,
  serializeCanonicalSection,
  validateCompactionThresholds,
} from "@/utils/globalConfig";

describe("global config view helpers", () => {
  it("normalizes tool lists regardless of insertion order to avoid false dirty state", () => {
    const base = {
      full_compaction_enabled: true,
      full_compaction_wall_time_seconds: 180,
      full_compaction_summary_max_chars: 2000,
      full_compaction_trigger_percent: 75,
      full_compaction_target_percent: 50,
      full_compaction_hard_limit_percent: 90,
      full_compaction_max_output_tokens: 4096,
      micro_compact_keep_recent_tool_results: 5,
      micro_compact_tool_mode: "all" as const,
      micro_compact_tool_names: [],
      micro_compact_excluded_tool_names: ["skill", "ask_user", "delegate_agent"],
    };
    const baseline = serializeCanonicalSection("context_compaction", base);
    const reordered = {
      ...base,
      micro_compact_excluded_tool_names: ["ask_user", "delegate_agent", "skill"],
    };
    expect(isSectionConfigDirty("context_compaction", reordered, baseline)).toBe(false);
    expect(normalizeToolNameList([" grep ", "read", "grep", ""])).toEqual(["grep", "read"]);
  });

  it("preserves non-integer byte values when display unit does not change", () => {
    const MB = 1024 * 1024;
    // 1.4 MB rounds to 1 MB display; emitting unchanged 1 must not clobber 1.4 MB
    expect(applyDisplayUnitUpdate(Math.round(1.4 * MB), 1, MB, 1)).toBe(Math.round(1.4 * MB));
    // Emitting a new unit value (3 MB) updates to 3 * MB
    expect(applyDisplayUnitUpdate(Math.round(1.4 * MB), 3, MB, 1)).toBe(3 * MB);
    // Empty/undefined input preserves current value
    expect(applyDisplayUnitUpdate(5 * MB, undefined, MB, 1)).toBe(5 * MB);
  });

  it("validates compaction threshold ordering", () => {
    const valid = {
      full_compaction_enabled: true,
      full_compaction_wall_time_seconds: 180,
      full_compaction_summary_max_chars: 2000,
      full_compaction_trigger_percent: 75,
      full_compaction_target_percent: 50,
      full_compaction_hard_limit_percent: 90,
      full_compaction_max_output_tokens: 4096,
      micro_compact_keep_recent_tool_results: 5,
      micro_compact_tool_mode: "all" as const,
      micro_compact_tool_names: [],
      micro_compact_excluded_tool_names: [],
    };
    expect(validateCompactionThresholds(valid)).toBeNull();
    expect(
      validateCompactionThresholds({ ...valid, full_compaction_target_percent: 75 }),
    ).toBeTruthy();
    expect(
      validateCompactionThresholds({ ...valid, full_compaction_trigger_percent: 95 }),
    ).toBeTruthy();
  });
});
