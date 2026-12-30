"""Project MCP arguments for the model; inject trusted raw values and enforce omitted paths."""

from collections.abc import Mapping
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

from jsonschema import validators
from jsonschema.exceptions import ValidationError as SchemaError
from jsonschema.exceptions import _WrappedReferencingError
from referencing.exceptions import Unresolvable

from zhizhi_platform.variables import OMIT_ARGUMENT

_SUPPORTED_OBJECT_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "$schema",
    "title",
    "description",
    "$defs",
    "definitions",
}

_UNSUPPORTED_ARRAY_KEYS = {
    "oneOf",
    "anyOf",
    "allOf",
    "not",
    "if",
    "then",
    "else",
    "$ref",
    "$dynamicRef",
    "$recursiveRef",
    "prefixItems",
    "contains",
    "unevaluatedItems",
}


def _check_plain_object(node: Any) -> dict[str, Any]:
    if (
        not isinstance(node, dict)
        or node.get("type") != "object"
        or set(node) - _SUPPORTED_OBJECT_KEYS
    ):
        raise ValueError(
            "参数注入或屏蔽仅支持具有 properties 的普通对象，不支持组合或引用型 Schema。"
        )
    properties = node.get("properties")
    if not isinstance(properties, dict):
        raise ValueError("绑定的参数已不存在，请重新配置参数来源。")
    return properties


def _parse_path(path: str, root_properties: Mapping[str, Any]) -> tuple[tuple[str, bool], ...]:
    if path in root_properties:
        return ((path, False),)
    raw_parts = path.split(".")
    if not path or any(not part for part in raw_parts):
        raise ValueError("参数路径格式无效，请重新配置参数来源。")
    segments: list[tuple[str, bool]] = []
    for index, part in enumerate(raw_parts):
        is_array = part.endswith("[]")
        name = part[:-2] if is_array else part
        if not name or "[" in name or "]" in name or (is_array and index == len(raw_parts) - 1):
            raise ValueError("参数路径格式无效，请重新配置参数来源。")
        segments.append((name, is_array))
    return tuple(segments)


def _ensure_no_ancestor_conflicts(
    injected: Mapping[str, str],
    parsed_omitted: list[tuple[str, tuple[tuple[str, bool], ...]]],
) -> None:
    claimed_paths: set[tuple[str, ...]] = {(name,) for name in injected}
    for _, segments in parsed_omitted:
        claimed_paths.add(tuple(name for name, _ in segments))
    for _, segments in parsed_omitted:
        names = tuple(name for name, _ in segments)
        for prefix_len in range(1, len(names)):
            if names[:prefix_len] in claimed_paths:
                raise ValueError("参数屏蔽存在父子路径冲突，请移除重复的子参数配置。")


MAX_SCHEMA_DEPTH = 64


def _check_schema_depth(value: Any, *, max_depth: int = MAX_SCHEMA_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise ValueError("工具参数 Schema 嵌套过深，不能绑定或校验。")
        if isinstance(node, dict):
            for child in node.values():
                stack.append((child, depth + 1))
        elif isinstance(node, list):
            for child in node:
                stack.append((child, depth + 1))


def model_schema(schema: dict[str, Any], bindings: Mapping[str, str]) -> dict[str, Any]:
    _check_schema_depth(schema)
    try:
        result = deepcopy(schema)
    except RecursionError as exc:
        raise ValueError("工具参数 Schema 嵌套过深，不能绑定或校验。") from exc
    if not bindings:
        return result
    root_properties = _check_plain_object(result)
    original_root_properties = schema.get("properties")
    root_lookup = original_root_properties if isinstance(original_root_properties, Mapping) else {}
    injected = {name: key for name, key in bindings.items() if key != OMIT_ARGUMENT}
    omitted = [path for path, key in bindings.items() if key == OMIT_ARGUMENT]

    if set(injected) - root_properties.keys():
        raise ValueError("绑定的参数已不存在，请重新配置参数来源。")

    parsed_omitted = [(path, _parse_path(path, root_lookup)) for path in omitted]
    _ensure_no_ancestor_conflicts(injected, parsed_omitted)

    removed_pointers: set[tuple[str, ...]] = set()
    removed_anchors: set[str] = set()
    for name in injected:
        _collect_anchors(root_properties[name], removed_anchors)
        del root_properties[name]
        removed_pointers.add(("properties", name))
    if "required" in result and injected:
        result["required"] = [name for name in result["required"] if name not in injected]

    for path, segments in parsed_omitted:
        node: dict[str, Any] = result
        pointer: list[str] = []
        for name, is_array in segments[:-1]:
            properties = _check_plain_object(node)
            if name not in properties:
                raise ValueError("绑定的参数已不存在，请重新配置参数来源。")
            child = properties[name]
            pointer.extend(("properties", name))
            if is_array:
                if (
                    not isinstance(child, dict)
                    or child.get("type") != "array"
                    or not isinstance(child.get("items"), dict)
                ):
                    raise ValueError("绑定的参数已不存在，请重新配置参数来源。")
                if set(child) & _UNSUPPORTED_ARRAY_KEYS:
                    raise ValueError(
                        "参数注入或屏蔽仅支持具有 properties 的普通对象，不支持组合或引用型 Schema。"
                    )
                node = child["items"]
                pointer.append("items")
            else:
                if not isinstance(child, dict):
                    raise ValueError("绑定的参数已不存在，请重新配置参数来源。")
                node = child
        leaf_name, _ = segments[-1]
        leaf_properties = _check_plain_object(node)
        if leaf_name not in leaf_properties:
            raise ValueError("绑定的参数已不存在，请重新配置参数来源。")
        if leaf_name in node.get("required", ()):
            raise ValueError(f"必填参数 {path} 不能屏蔽，请改用变量注入或由模型提供。")
        _collect_anchors(leaf_properties[leaf_name], removed_anchors)
        del leaf_properties[leaf_name]
        removed_pointers.add((*pointer, "properties", leaf_name))

    _check_hidden_references(result, removed_pointers, removed_anchors)
    return result


def _collect_anchors(value: Any, anchors: set[str], *, depth: int = 0) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError("工具参数 Schema 嵌套过深，不能绑定或校验。")
    if isinstance(value, dict):
        for key in ("$anchor", "$dynamicAnchor"):
            anchor = value.get(key)
            if isinstance(anchor, str) and anchor:
                anchors.add(anchor)
        for child in value.values():
            _collect_anchors(child, anchors, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _collect_anchors(child, anchors, depth=depth + 1)


def _check_hidden_references(
    value: Any,
    removed_pointers: set[tuple[str, ...]],
    removed_anchors: set[str],
    *,
    depth: int = 0,
) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError("工具参数 Schema 嵌套过深，不能绑定或校验。")
    if isinstance(value, dict):
        for ref_key in ("$ref", "$dynamicRef", "$recursiveRef"):
            reference = value.get(ref_key)
            if not isinstance(reference, str):
                continue
            if reference == "#":
                if removed_pointers:
                    raise ValueError(
                        "参数屏蔽会破坏 Schema 内部引用或暴露已屏蔽字段，不能绑定该参数。"
                    )
                continue
            if reference.startswith("#") and not reference.startswith("#/"):
                anchor = unquote(reference[1:])
                if anchor in removed_anchors:
                    raise ValueError("参数屏蔽会破坏 Schema 内部锚点引用，不能绑定该参数。")
                continue
            parts = unquote(reference).split("/")
            if parts[0] == "#":
                decoded = tuple(part.replace("~1", "/").replace("~0", "~") for part in parts[1:])
                if any(
                    decoded == removed
                    or (len(decoded) > len(removed) and decoded[: len(removed)] == removed)
                    or (len(decoded) < len(removed) and removed[: len(decoded)] == decoded)
                    for removed in removed_pointers
                ):
                    raise ValueError("参数屏蔽会破坏 Schema 内部引用或暴露已屏蔽字段，不能绑定该参数。")
        for child in value.values():
            _check_hidden_references(child, removed_pointers, removed_anchors, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_hidden_references(child, removed_pointers, removed_anchors, depth=depth + 1)


def _contains_omitted_path(value: Any, segments: tuple[tuple[str, bool], ...]) -> bool:
    if not isinstance(value, dict):
        return False
    name, is_array = segments[0]
    if name not in value:
        return False
    if len(segments) == 1:
        return True
    child = value[name]
    if is_array:
        return isinstance(child, list) and any(
            _contains_omitted_path(item, segments[1:]) for item in child
        )
    return _contains_omitted_path(child, segments[1:])


def inject_arguments(
    schema: dict[str, Any],
    bindings: Mapping[str, str],
    arguments: dict[str, Any],
    values: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        injected = {name: key for name, key in bindings.items() if key != OMIT_ARGUMENT}
        omitted = [path for path, key in bindings.items() if key == OMIT_ARGUMENT]
        if set(arguments) & injected.keys():
            raise ValueError("模型不能提供由服务端注入的参数。")
        projected = model_schema(schema, bindings)
        root_properties = schema.get("properties")
        root_lookup = root_properties if isinstance(root_properties, Mapping) else {}
        for path in omitted:
            if _contains_omitted_path(arguments, _parse_path(path, root_lookup)):
                raise ValueError("模型不能提供已屏蔽的参数。")
        validators.validator_for(projected)(projected).validate(arguments)
        result = deepcopy(arguments)
        for name, key in injected.items():
            if key not in values or (name in schema.get("required", ()) and values[key] == ""):
                raise ValueError(f"参数 {name} 的变量未配置或当前会话没有对应值。")
            result[name] = deepcopy(values[key])
        validators.validator_for(schema)(schema).validate(result)
        return result
    except (SchemaError, Unresolvable, _WrappedReferencingError, RecursionError) as exc:
        raise ValueError("工具参数或注入变量的类型不符合服务定义。") from exc
