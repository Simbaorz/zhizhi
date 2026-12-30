import type { AdminScopeRef, ScopeCatalogNode } from "@/types/admin";

export interface TenantSwitcherOption {
  tenantId: string;
  name: string;
  code: string;
  badge: string;
  searchText: string;
}

export interface HighlightSegment {
  text: string;
  matched: boolean;
}

export function deriveTenantMonogram(name: string, code = ""): string {
  const source = name.trim() || code.trim();
  if (!source) return "租";

  const firstChar = Array.from(source)[0] ?? "";
  if (/[\u4e00-\u9fff\u3400-\u4dbf]/.test(firstChar)) {
    return firstChar;
  }

  const asciiChars = source.replace(/[^a-zA-Z0-9]/g, "");
  if (asciiChars.length >= 2) {
    return asciiChars.slice(0, 2);
  }
  if (asciiChars.length === 1) {
    return asciiChars.toUpperCase();
  }
  return Array.from(source).slice(0, 2).join("");
}

export function buildTenantSwitcherOptions(
  scopes: AdminScopeRef[],
  nodes: ScopeCatalogNode[],
): TenantSwitcherOption[] {
  const tenantNodeById = new Map<string, ScopeCatalogNode>();
  const fallbackNodeById = new Map<string, ScopeCatalogNode>();

  for (const node of nodes) {
    const tenantId = node.scope.scope_tenant_id;
    if (!tenantId) continue;
    if (node.scope.scope_type === "tenant") {
      tenantNodeById.set(tenantId, node);
    } else if (!fallbackNodeById.has(tenantId)) {
      fallbackNodeById.set(tenantId, node);
    }
  }

  const options: TenantSwitcherOption[] = [];
  const seen = new Set<string>();

  for (const scope of scopes) {
    const tenantId = scope.scope_tenant_id;
    if (!tenantId || seen.has(tenantId)) continue;
    seen.add(tenantId);

    const node = tenantNodeById.get(tenantId) ?? fallbackNodeById.get(tenantId);
    const tenantName = node?.tenant_name?.trim() || "";
    const label = node?.scope.scope_type === "tenant" ? node.label?.trim() || "" : "";
    const tenantCode = node?.tenant_code?.trim() || "";

    const name = tenantName || label || tenantCode || tenantId;
    const code = tenantCode || (tenantId !== name ? tenantId : "");
    const badge = deriveTenantMonogram(name, code);
    const searchText = Array.from(new Set([name, code, tenantId].filter(Boolean)))
      .join(" ")
      .toLowerCase();

    options.push({
      tenantId,
      name,
      code,
      badge,
      searchText,
    });
  }

  return options.sort((left, right) => left.name.localeCompare(right.name, "zh-CN"));
}

export function tenantOptionMetaText(option: TenantSwitcherOption): string {
  if (option.code && option.code !== option.name) {
    return option.code;
  }
  if (option.tenantId && option.tenantId !== option.name) {
    return option.tenantId;
  }
  return "";
}

export function filterTenantSwitcherOptions(
  options: TenantSwitcherOption[],
  query: string,
): TenantSwitcherOption[] {
  const tokens = query
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);
  if (tokens.length === 0) return options;

  return options.filter((option) =>
    tokens.every((token) => option.searchText.includes(token)),
  );
}

export function splitHighlightSegments(
  text: string,
  query: string,
): HighlightSegment[] {
  if (!text) return [];
  const tokens = Array.from(
    new Set(
      query
        .trim()
        .toLowerCase()
        .split(/\s+/)
        .filter(Boolean),
    ),
  );
  if (tokens.length === 0) {
    return [{ text, matched: false }];
  }

  const lower = text.toLowerCase();
  const ranges: Array<[number, number]> = [];
  for (const token of tokens) {
    let startIndex = 0;
    while (startIndex < lower.length) {
      const found = lower.indexOf(token, startIndex);
      if (found === -1) break;
      ranges.push([found, found + token.length]);
      startIndex = found + token.length;
    }
  }

  if (ranges.length === 0) {
    return [{ text, matched: false }];
  }

  ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const merged: Array<[number, number]> = [];
  for (const [start, end] of ranges) {
    const prev = merged.at(-1);
    if (prev && start <= prev[1]) {
      prev[1] = Math.max(prev[1], end);
    } else {
      merged.push([start, end]);
    }
  }

  const segments: HighlightSegment[] = [];
  let cursor = 0;
  for (const [start, end] of merged) {
    if (start > cursor) {
      segments.push({ text: text.slice(cursor, start), matched: false });
    }
    segments.push({ text: text.slice(start, end), matched: true });
    cursor = end;
  }
  if (cursor < text.length) {
    segments.push({ text: text.slice(cursor), matched: false });
  }
  return segments;
}
