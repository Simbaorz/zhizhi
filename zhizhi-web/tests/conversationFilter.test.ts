import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  defaultCustomDateRange,
  formatLocalDateYmd,
  isDateRangeIncludingToday,
  resolveConversationTimeRange,
} from "../src/utils/conversationFilter.ts";

describe("conversationFilter", () => {
  it("resolves rolling 3d, 7d, 30d and all presets accurately", () => {
    const now = Date.parse("2026-12-30T08:00:00.000Z");
    assert.deepEqual(resolveConversationTimeRange("all", null, now), {});
    assert.deepEqual(resolveConversationTimeRange("3d", null, now), {
      startTime: "2026-12-27T08:00:00.000Z",
    });
    assert.deepEqual(resolveConversationTimeRange("7d", null, now), {
      startTime: "2026-12-23T08:00:00.000Z",
    });
    assert.deepEqual(resolveConversationTimeRange("30d", null, now), {
      startTime: "2026-11-30T08:00:00.000Z",
    });
  });

  it("resolves custom YYYY-MM-DD bounds to full local day span and rejects invalid ranges", () => {
    const bounds = resolveConversationTimeRange("custom", ["2026-12-20", "2026-12-25"]);
    assert.ok(bounds.startTime);
    assert.ok(bounds.endTime);
    const start = new Date(bounds.startTime);
    const end = new Date(bounds.endTime);
    assert.equal(formatLocalDateYmd(start), "2026-12-20");
    assert.equal(start.getHours(), 0);
    assert.equal(start.getMinutes(), 0);
    assert.equal(formatLocalDateYmd(end), "2026-12-25");
    assert.equal(end.getHours(), 23);
    assert.equal(end.getMinutes(), 59);
    assert.equal(end.getSeconds(), 59);

    assert.deepEqual(resolveConversationTimeRange("custom", ["2026-12-25", "2026-12-20"]), {});
    assert.deepEqual(resolveConversationTimeRange("custom", null), {});
  });

  it("builds default custom range spanning 3 calendar days and checks today membership", () => {
    const now = new Date(2026, 11, 30, 15, 0, 0).getTime();
    assert.deepEqual(defaultCustomDateRange(now), ["2026-12-28", "2026-12-30"]);
    assert.equal(isDateRangeIncludingToday(["2026-12-28", "2026-12-30"], now), true);
    assert.equal(isDateRangeIncludingToday(["2026-12-01", "2026-12-10"], now), false);
  });
});
