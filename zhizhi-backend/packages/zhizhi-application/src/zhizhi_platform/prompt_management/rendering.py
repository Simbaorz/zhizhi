"""Pure conditional rendering; no database, credentials or live session discovery."""

import json
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

from zhizhi_platform.prompt import ZHIZHI_ASSISTANT_NAME, ZHIZHI_DYNAMIC_BOUNDARY
from zhizhi_platform.prompt_management.catalog import (
    CONDITIONS_BY_KEY,
    VARIABLES_BY_KEY,
)
from zhizhi_platform.prompt_management.domain import (
    MAX_RENDER_BYTES,
    VARIABLE_TOKEN,
    Fragment,
    PromptRenderContext,
    PromptWrite,
)

READ_TOOLS = frozenset({"list", "read", "glob", "grep"})
WORKSPACE_ROOTS = ("/workspace/tenant",)


def evaluate_conditions(context: PromptRenderContext) -> dict[str, bool]:
    tools = set(context.tool_names)
    default_scene_available = bool(
        context.variables.get("session.default_scene_name", "").strip()
        and context.variables.get("session.default_scene_path", "").strip()
    )
    return {
        "always": True,
        "workspace_available": bool(tools & READ_TOOLS),
        "file_read_available": bool(tools & READ_TOOLS),
        "ask_user_available": "ask_user" in tools,
        "delegate_agent_available": "delegate_agent" in tools,
        "skill_available": "skill" in tools,
        "business_data_available": "query_business_data" in tools,
        "scene_available": "read" in tools and context.scene_read_available is not False,
        "default_scene_available": default_scene_available,
        "default_scene_skill_available": default_scene_available
        and bool(context.variables.get("session.default_scene_skill_name", "").strip()),
        "query_config_changed": context.query_config_changed,
    }


class PreviewItem(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    section: Literal["static", "dynamic"]
    label: str
    included: bool
    condition_key: str
    condition_result: bool
    reason: str
    content: str = ""


class PromptPreview(BaseModel):
    model_config = ConfigDict(frozen=True)
    static_text: str
    dynamic_text: str
    full: str
    items: tuple[PreviewItem, ...]
    conditions: dict[str, bool]
    errors: tuple[str, ...]
    simulated: bool = True


def context_values(
    context: PromptRenderContext,
    custom_variables: Mapping[str, JsonValue] | None = None,
    *,
    workspace_readable_roots: tuple[str, ...] | None = None,
    workspace_relative_root: str | None = None,
) -> dict[str, JsonValue]:
    conditions = evaluate_conditions(context)
    values = dict(context.variables)
    values.setdefault("system.assistant_name", ZHIZHI_ASSISTANT_NAME)
    values.setdefault("system.language", "zh-CN")
    values.setdefault("system.available_subagents_text", "[]")
    values.setdefault("system.max_delegations", "0")
    values.setdefault("session.default_scene_name", "")
    values.setdefault("session.default_scene_path", "")
    values.setdefault("session.default_scene_skill_name", "")
    if not conditions["delegate_agent_available"]:
        values["system.available_subagents_text"] = "[]"
        values["system.max_delegations"] = "0"
    roots = workspace_readable_roots if workspace_readable_roots is not None else WORKSPACE_ROOTS
    rel_root = (
        workspace_relative_root
        if workspace_relative_root is not None
        else (roots[0] if roots else "")
    )
    values.update(
        {
            "system.available_tool_names": ", ".join(context.tool_names) or "none",
            "system.workspace.readable_roots_text": (
                "\n".join(f"- `{root}`" for root in roots)
                if conditions["workspace_available"] and roots
                else "none"
            ),
            "system.workspace.relative_root": (
                rel_root if conditions["workspace_available"] else ""
            ),
        }
    )
    return {**values, **dict(custom_variables or {})}


def render(
    definition: PromptWrite,
    fragments: Mapping[str, Fragment],
    context: PromptRenderContext,
    *,
    custom_variables: Mapping[str, JsonValue] | None = None,
    workspace_readable_roots: tuple[str, ...] | None = None,
    workspace_relative_root: str | None = None,
) -> PromptPreview:
    conditions = evaluate_conditions(context)
    values = context_values(
        context,
        custom_variables,
        workspace_readable_roots=workspace_readable_roots,
        workspace_relative_root=workspace_relative_root,
    )
    output: dict[str, list[str]] = {"static": [], "dynamic": []}
    inspected: list[PreviewItem] = []
    errors: list[str] = []
    total_bytes = 0
    size_exceeded = False

    class _RenderSizeExceeded(Exception):
        pass

    for section, items in (
        ("static", definition.static_items),
        ("dynamic", definition.dynamic_items),
    ):
        for item in items:
            fragment = fragments.get(item.fragment_id) if item.fragment_id else None
            label = fragment.name if fragment else item.label or "临时文本"
            condition = conditions[item.condition_key]
            included = condition != item.negate
            reason = "条件满足" if included else "条件未满足，已跳过"
            content = ""
            problem = ""
            if included:
                if size_exceeded:
                    problem = "展开后的提示词超过 256 KiB，请缩减正文或模拟变量。"
                elif item.fragment_id and (fragment is None or fragment.status != "active"):
                    problem = f"{label}：引用片段不存在或已停用。"
                else:
                    source = fragment.content if fragment else item.content
                    missing = set(VARIABLE_TOKEN.findall(source)) - values.keys()
                    if missing:
                        problem = f"{label}：缺少模拟变量 " + ", ".join(sorted(missing))
                    else:
                        from zhizhi_platform.variables import prompt_text

                        item_bytes = 8
                        parts: list[str] = []
                        cursor = 0
                        try:
                            for match in VARIABLE_TOKEN.finditer(source):
                                literal = source[cursor : match.start()]
                                if literal:
                                    item_bytes += len(literal.encode("utf-8"))
                                    if total_bytes + item_bytes > MAX_RENDER_BYTES:
                                        raise _RenderSizeExceeded
                                    parts.append(literal)
                                key = match.group(1)
                                replacement = (
                                    json.dumps(values[key], ensure_ascii=False)
                                    if key in VARIABLES_BY_KEY and VARIABLES_BY_KEY[key].quoted
                                    else prompt_text(values[key])
                                )
                                if replacement:
                                    item_bytes += len(replacement.encode("utf-8"))
                                    if total_bytes + item_bytes > MAX_RENDER_BYTES:
                                        raise _RenderSizeExceeded
                                    parts.append(replacement)
                                cursor = match.end()
                            tail = source[cursor:]
                            if tail:
                                item_bytes += len(tail.encode("utf-8"))
                                if total_bytes + item_bytes > MAX_RENDER_BYTES:
                                    raise _RenderSizeExceeded
                                parts.append(tail)
                            content = "".join(parts).strip()
                            total_bytes += len(content.encode("utf-8")) + 8
                            if total_bytes > MAX_RENDER_BYTES:
                                raise _RenderSizeExceeded
                        except _RenderSizeExceeded:
                            size_exceeded = True
                            problem = "展开后的提示词超过 256 KiB，请缩减正文或模拟变量。"
                if problem:
                    errors.append(problem)
                    reason, content = problem, ""
                else:
                    output[section].append(content)
            inspected.append(
                PreviewItem(
                    key=item.key,
                    section=section,
                    label=label,
                    included=included,
                    condition_key=item.condition_key,
                    condition_result=condition,
                    reason=reason,
                    content=content,
                )
            )
    static_text = "\n\n".join(output["static"])
    dynamic_text = "\n\n".join(output["dynamic"])
    if ZHIZHI_DYNAMIC_BOUNDARY in static_text or ZHIZHI_DYNAMIC_BOUNDARY in dynamic_text:
        errors.append("展开后的提示词包含保留分隔标记。")
    if not static_text and not dynamic_text and not errors:
        errors.append("所有组合项均被跳过或展开为空，没有可用的提示词内容。")
    full = "\n\n---\n\n".join(filter(None, (static_text, ZHIZHI_DYNAMIC_BOUNDARY, dynamic_text)))
    assert set(conditions) == set(CONDITIONS_BY_KEY)
    return PromptPreview(
        static_text=static_text,
        dynamic_text=dynamic_text,
        full="" if errors else full,
        items=tuple(inspected),
        conditions=conditions,
        errors=tuple(errors),
    )
