"""Model-visible tag selection backed exclusively by the authorized MCP client."""

from __future__ import annotations

import json
from typing import Any

from gewu_agent_runtime.tools import PersistencePolicy, Tool, ToolContext, ToolResult
from zhizhi_platform.data_source.domain import SourceSelection
from zhizhi_platform.data_source.mcp_client import DataMcpClient
from zhizhi_platform.data_source.resolution import DataSourceResolver
from zhizhi_platform.iam import AccessScope


def _encoded_json_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _bounded_truncation_fallback(
    result: dict[str, Any],
    max_result_bytes: int,
    *,
    original_row_count: int | None = None,
) -> dict[str, Any]:
    reason = f"Result exceeded max_result_bytes={max_result_bytes}."
    payload: dict[str, Any] = {
        "truncated": True,
        "row_count": 0,
        "rows": [],
        "truncation_reason": reason,
    }
    if original_row_count is not None:
        payload["original_row_count"] = original_row_count
    tag = result.get("data_source_tag")
    if isinstance(tag, str) and tag:
        payload["data_source_tag"] = tag[:64]
    columns = result.get("columns")
    if isinstance(columns, list):
        with_columns = {**payload, "columns": columns}
        if _encoded_json_size(with_columns) <= max_result_bytes:
            return with_columns
    if _encoded_json_size(payload) <= max_result_bytes:
        return payload
    for key in ("data_source_tag", "original_row_count", "rows", "row_count"):
        payload.pop(key, None)
        if _encoded_json_size(payload) <= max_result_bytes:
            return payload
    if _encoded_json_size({"truncated": True}) <= max_result_bytes:
        budget = max_result_bytes - _encoded_json_size({"truncated": True, "truncation_reason": ""})
        if budget > 0:
            payload = {
                "truncated": True,
                "truncation_reason": reason.encode("utf-8")[:budget].decode("utf-8", errors="ignore"),
            }
            if _encoded_json_size(payload) <= max_result_bytes:
                return payload
        return {"truncated": True}
    return {"truncated": True}


def _truncate_result_to_bytes(result: dict[str, Any], max_result_bytes: int) -> dict[str, Any]:
    if max_result_bytes <= 0:
        return {"truncated": True}
    if _encoded_json_size(result) <= max_result_bytes:
        return result
    rows = result.get("rows")
    if not isinstance(rows, list):
        return _bounded_truncation_fallback(result, max_result_bytes)
    trimmed = dict(result)
    trimmed["truncated"] = True
    low, high = 0, len(rows)
    best = -1
    while low <= high:
        mid = (low + high) // 2
        candidate = {**trimmed, "rows": rows[:mid], "row_count": mid}
        if _encoded_json_size(candidate) <= max_result_bytes:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    if best < 0:
        return _bounded_truncation_fallback(
            result,
            max_result_bytes,
            original_row_count=len(rows),
        )
    trimmed["rows"] = rows[:best]
    trimmed["row_count"] = best
    return trimmed


def build_business_data_tool(
    selection: SourceSelection,
    resolver: DataSourceResolver,
    client: DataMcpClient,
    scope: AccessScope,
    *,
    max_result_bytes: int | None = None,
) -> Tool:
    tags = [source.tag for source in selection.sources]
    dialects = ", ".join(f"{source.tag}={source.driver}" for source in selection.sources)

    async def execute(arguments: dict[str, Any], _context: ToolContext) -> ToolResult:
        try:
            current = await resolver.resolve(scope)
            if current is None:
                return ToolResult(
                    output={"error": "No data sources are currently bound."}, is_error=True
                )
            tag = str(arguments.get("data_source_tag") or current.default_tag).strip().upper()
            source = next((item for item in current.sources if item.tag == tag), None)
            if source is None:
                return ToolResult(
                    output={
                        "error": "Requested tag is unavailable; do not query another source.",
                        "available_data_source_tags": [item.tag for item in current.sources],
                    },
                    is_error=True,
                )
            result = await client.query(
                source,
                scope,
                str(arguments["sql"]),
                dict(arguments.get("parameters") or {}),
                str(arguments["purpose"]),
            )
            if max_result_bytes is not None and isinstance(result, dict):
                result = _truncate_result_to_bytes(result, max_result_bytes)
            return ToolResult(output=result, model_payload=result)
        except Exception:
            return ToolResult(
                output={
                    "error": "Data query failed. Check the selected tag, SQL and service availability; do not substitute another data source."
                },
                is_error=True,
            )

    return Tool(
        name="query_business_data",
        category="data",
        description=(
            "Query business records when needed to answer a user question or verify a business condition. "
            "Use Wiki/file tools to find documents and table dictionaries. Before querying, read the current Wiki's "
            "table dictionary to identify the tables, columns, relationships and data_source_tag; do not guess them. "
            "Each call executes one read-only SELECT/WITH query against one data source. "
            "Select only necessary columns and include relevant filters; use aggregates when totals are needed. "
            "If the selected tag is unavailable or its query fails, do not substitute another data source. "
            "Returns columns, rows, row count, the data source tag and a truncation flag."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "maxLength": 65536,
                    "description": (
                        "One complete read-only SELECT/WITH statement using the Wiki's table and column definitions. "
                        "Include necessary filters, such as record IDs, date ranges or status. "
                        "Use named :parameter placeholders for filter values and supply them in parameters. "
                        f"Use the selected source's SQL dialect: {dialects}."
                    ),
                },
                "parameters": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": (
                        "Values bound to the SQL's named placeholders, with keys excluding the colon. "
                        'For example, sql="SELECT id FROM orders WHERE id = :order_id" uses parameters={"order_id": 123}. '
                        "Keys must exactly match the placeholder names. Omit or pass {} when there are no placeholders."
                    ),
                },
                "purpose": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 512,
                    "description": (
                        "Short explanation of the business question or condition this query will verify, "
                        "such as checking whether an order has been paid."
                    ),
                },
                "data_source_tag": {
                    "type": "string",
                    "enum": tags,
                    "description": (
                        "Data source tag specified by the user or the current Wiki's table dictionary. "
                        f"Available tags: {', '.join(tags)}. Default tag: {selection.default_tag}. "
                        "Omit only when neither the user nor the Wiki specifies a tag; omission uses the default source."
                    ),
                },
            },
            "required": ["sql", "purpose"],
            "additionalProperties": False,
        },
        function=execute,
        persistence_policy=PersistencePolicy.PROTECTED,
        trace_result=False,
    )
