import type {
  ContextCompactionConfig,
  PlatformConfigSection,
  SectionConfigMap,
} from "@/api/platform";

export function normalizeToolNameList(names: readonly string[]): string[] {
  return Array.from(new Set(names.map((item) => item.trim()).filter(Boolean))).sort((a, b) =>
    a.localeCompare(b),
  );
}

export function normalizeSectionConfig<K extends PlatformConfigSection>(
  section: K,
  config: SectionConfigMap[K],
): SectionConfigMap[K] {
  const cloned = JSON.parse(JSON.stringify(config)) as SectionConfigMap[K];
  if (section === "context_compaction") {
    const compaction = cloned as ContextCompactionConfig;
    compaction.micro_compact_tool_names = normalizeToolNameList(
      compaction.micro_compact_tool_names ?? [],
    );
    compaction.micro_compact_excluded_tool_names = normalizeToolNameList(
      compaction.micro_compact_excluded_tool_names ?? [],
    );
  }
  return cloned;
}

export function serializeCanonicalSection<K extends PlatformConfigSection>(
  section: K,
  config: SectionConfigMap[K],
): string {
  return JSON.stringify(normalizeSectionConfig(section, config));
}

export function isSectionConfigDirty<K extends PlatformConfigSection>(
  section: K,
  draft: SectionConfigMap[K],
  baseline: string,
): boolean {
  if (!baseline) return false;
  return serializeCanonicalSection(section, draft) !== baseline;
}

export function validateCompactionThresholds(cfg: ContextCompactionConfig): string | null {
  if (cfg.full_compaction_target_percent >= cfg.full_compaction_trigger_percent) {
    return "压缩目标占比必须小于触发压缩阈值";
  }
  if (cfg.full_compaction_trigger_percent > cfg.full_compaction_hard_limit_percent) {
    return "触发压缩阈值不能大于上下文硬上限占比";
  }
  return null;
}

export function bytesToDisplayUnit(bytes: number, unitBytes: number, minUnit: number): number {
  if (!Number.isFinite(bytes)) return minUnit;
  return Math.max(minUnit, Math.round(bytes / unitBytes));
}

export function applyDisplayUnitUpdate(
  currentBytes: number,
  nextUnitValue: number | undefined,
  unitBytes: number,
  minUnit: number,
): number {
  if (typeof nextUnitValue !== "number" || !Number.isFinite(nextUnitValue)) {
    return currentBytes;
  }
  const rounded = Math.max(minUnit, Math.round(nextUnitValue));
  if (rounded === bytesToDisplayUnit(currentBytes, unitBytes, minUnit)) {
    return currentBytes;
  }
  return rounded * unitBytes;
}
