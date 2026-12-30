import DOMPurify from "dompurify";
import type { Config } from "dompurify";

const SAFE_URI_PATTERN = /^(?:(?:https?|mailto|tel):|[^a-z]|[a-z+.-]+(?:[^a-z+.-:]|$))/i;
const URL_ATTRIBUTES = new Set(["href", "poster", "src", "srcset", "xlink:href"]);
const UNSAFE_URI_SCHEME = /^(?:data|javascript|vbscript):/i;
const HOOK_INSTALLED = Symbol.for("zhizhi.markdownSanitizer.uponSanitizeAttribute");

type PurifyWithFlag = typeof DOMPurify & { [HOOK_INSTALLED]?: boolean };

export function isSafeAttributeUri(attrName: string, attrValue: string): boolean {
  const candidates =
    attrName === "srcset"
      ? attrValue.split(",").map((entry) => entry.trim().split(/[\t\n\f\r ]+/)[0] ?? "")
      : [attrValue];
  return candidates.every((candidate) => {
    const normalized = candidate.replace(/[\u0000-\u0020\u007f-\u009f]/g, "");
    if (!normalized) return true;
    return !UNSAFE_URI_SCHEME.test(normalized) && SAFE_URI_PATTERN.test(normalized);
  });
}

function ensureSanitizerHook(): void {
  const purify = DOMPurify as PurifyWithFlag;
  if (purify[HOOK_INSTALLED] || typeof purify.addHook !== "function") return;
  purify.addHook("uponSanitizeAttribute", (_node, attribute) => {
    const attrName = attribute.attrName.toLowerCase();
    if (!URL_ATTRIBUTES.has(attrName)) return;
    if (!isSafeAttributeUri(attrName, attribute.attrValue)) {
      attribute.keepAttr = false;
    }
  });
  purify[HOOK_INSTALLED] = true;
}

ensureSanitizerHook();

export const MARKDOWN_HTML_CONFIG: Config = {
  USE_PROFILES: { html: true },
  ALLOW_UNKNOWN_PROTOCOLS: false,
  ALLOWED_URI_REGEXP: SAFE_URI_PATTERN,
  FORBID_TAGS: [
    "base",
    "button",
    "embed",
    "form",
    "iframe",
    "input",
    "link",
    "meta",
    "object",
    "script",
    "style",
    "textarea",
  ],
  FORBID_ATTR: ["form", "formaction", "srcdoc", "srcset", "style"],
  RETURN_TRUSTED_TYPE: false,
};

export const MERMAID_SVG_CONFIG: Config = {
  USE_PROFILES: { svg: true, svgFilters: true },
  ALLOW_UNKNOWN_PROTOCOLS: false,
  ALLOWED_URI_REGEXP: SAFE_URI_PATTERN,
  FORBID_TAGS: ["foreignObject", "iframe", "object", "script", "style"],
  FORBID_ATTR: ["form", "formaction", "srcdoc", "srcset", "style"],
  RETURN_TRUSTED_TYPE: false,
};

export function sanitizeMarkdownHtml(html: string): string {
  ensureSanitizerHook();
  return DOMPurify.sanitize(html, MARKDOWN_HTML_CONFIG);
}

export async function sanitizeMermaidSvg(svg: string): Promise<string> {
  ensureSanitizerHook();
  return DOMPurify.sanitize(svg, MERMAID_SVG_CONFIG);
}
