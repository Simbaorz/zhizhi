export type ConversationTimePreset = "3d" | "7d" | "30d" | "all" | "custom";

export interface ConversationTimePresetOption {
  value: ConversationTimePreset;
  label: string;
}

export const CONVERSATION_TIME_PRESETS: readonly ConversationTimePresetOption[] = [
  { value: "3d", label: "最近 3 天" },
  { value: "7d", label: "最近 7 天" },
  { value: "30d", label: "最近 30 天" },
  { value: "all", label: "全部时间" },
  { value: "custom", label: "自定义范围" },
];

export interface ConversationTimeBounds {
  startTime?: string;
  endTime?: string;
}

const DAY_MS = 24 * 60 * 60 * 1000;

export function formatLocalDateYmd(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function defaultCustomDateRange(nowMs = Date.now()): [string, string] {
  const end = new Date(nowMs);
  const start = new Date(nowMs - 2 * DAY_MS);
  return [formatLocalDateYmd(start), formatLocalDateYmd(end)];
}

function parseLocalDateBoundary(ymd: string, endOfDay: boolean): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ymd.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]) - 1;
  const day = Number(match[3]);
  const date = endOfDay
    ? new Date(year, month, day, 23, 59, 59, 999)
    : new Date(year, month, day, 0, 0, 0, 0);
  if (
    date.getFullYear() !== year
    || date.getMonth() !== month
    || date.getDate() !== day
  ) {
    return null;
  }
  return date;
}

export function resolveConversationTimeRange(
  preset: ConversationTimePreset,
  customRange: [string, string] | null | undefined,
  nowMs = Date.now(),
): ConversationTimeBounds {
  if (preset === "all") {
    return {};
  }
  if (preset === "3d") {
    return { startTime: new Date(nowMs - 3 * DAY_MS).toISOString() };
  }
  if (preset === "7d") {
    return { startTime: new Date(nowMs - 7 * DAY_MS).toISOString() };
  }
  if (preset === "30d") {
    return { startTime: new Date(nowMs - 30 * DAY_MS).toISOString() };
  }
  if (!customRange || customRange.length !== 2) {
    return {};
  }
  const start = parseLocalDateBoundary(customRange[0], false);
  const end = parseLocalDateBoundary(customRange[1], true);
  if (!start || !end || start.getTime() > end.getTime()) {
    return {};
  }
  return {
    startTime: start.toISOString(),
    endTime: end.toISOString(),
  };
}

export function isDateRangeIncludingToday(
  customRange: [string, string] | null | undefined,
  nowMs = Date.now(),
): boolean {
  if (!customRange || customRange.length !== 2) return true;
  const today = formatLocalDateYmd(new Date(nowMs));
  return customRange[0] <= today && today <= customRange[1];
}
