"""Authorized generic MCP model tools with server-side argument and header injection."""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol
from uuid import uuid4

import httpx2
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from pydantic import BaseModel, ConfigDict

from gewu_agent_runtime.llm import ContentPart
from gewu_agent_runtime.tools import PersistencePolicy, Tool, ToolContext, ToolResult
from zhizhi_platform.iam.identity import AccessScope
from zhizhi_platform.mcp.arguments import inject_arguments
from zhizhi_platform.mcp.client import McpRemoteClient
from zhizhi_platform.mcp.domain import McpServerRecord, McpToolRecord
from zhizhi_platform.mcp.images import McpImageStore, McpToolError
from zhizhi_platform.mcp.repository import McpRepository
from zhizhi_platform.resource_access.repository import ResourceAccessRepository

logger = logging.getLogger(__name__)


_SAFE_REMOTE_VALUE_ERRORS = frozenset(
    {
        "The current model cannot analyze images.",
        "Invalid MCP credential.",
        "MCP tool failed.",
        "MCP response exceeds its size limit.",
        "MCP requires an asynchronous response stream.",
        "MCP result exceeds its limit.",
    }
)


def _safe_error_detail(stage: str, exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, SchemaError):
        path = "/".join(str(part) for part in exc.absolute_path) or "<root>"
        return f"schema mismatch at {path}"
    if isinstance(exc, httpx2.HTTPStatusError):
        return f"http status {exc.response.status_code}"
    if isinstance(exc, McpToolError):
        return str(exc)
    if isinstance(exc, ValueError):
        message = str(exc)
        if (
            stage in {"permission_check", "argument_validation"}
            or message in _SAFE_REMOTE_VALUE_ERRORS
        ):
            return message
    return type(exc).__name__


def _resolve_header_bindings(
    bindings: Mapping[str, str], values: Mapping[str, Any]
) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for header_name, var_key in bindings.items():
        raw = values.get(var_key)
        if raw is None:
            resolved[header_name] = ""
            continue
        if isinstance(raw, str):
            text = raw.strip(" \t")
        elif isinstance(raw, bool):
            text = "true" if raw else "false"
        elif isinstance(raw, (int, float)):
            text = str(raw)
        else:
            raise ValueError("Invalid MCP credential.")
        if any(ord(char) < 0x20 or ord(char) > 0x7E for char in text):
            raise ValueError("Invalid MCP credential.")
        resolved[header_name] = text
    return resolved


def _call_variables(
    values: Mapping[str, Any],
    record: McpToolRecord,
    server: McpServerRecord,
) -> Mapping[str, Any]:
    references = set(record.argument_bindings.values()) | set(
        server.variable_header_bindings.values()
    )
    if "session.uuid" not in references:
        return values
    resolved = dict(values)
    resolved["session.uuid"] = str(uuid4())
    return resolved


class ToolImageAnalyzer(Protocol):
    async def analyze_tool_images(
        self,
        image_parts: Sequence[ContentPart],
        metadata_list: Sequence[Mapping[str, Any]],
        *,
        tool_name: str,
        tool_arguments: Mapping[str, Any] = ...,
    ) -> dict[str, Any]: ...


class ManagedMcpTool(BaseModel):
    model_config = ConfigDict(frozen=True)
    server: McpServerRecord
    tool: McpToolRecord


class ManagedMcpRuntime:
    def __init__(
        self,
        repository: McpRepository,
        remote: McpRemoteClient,
        grants: ResourceAccessRepository,
        *,
        validate_output_schema: bool = False,
        validate_output_schema_provider: Callable[[], bool] | None = None,
    ) -> None:
        self.repository, self.remote, self.grants = repository, remote, grants
        self._validate_output_schema = validate_output_schema
        self._validate_output_schema_provider = validate_output_schema_provider

    @property
    def validate_output_schema(self) -> bool:
        if self._validate_output_schema_provider is not None:
            return bool(self._validate_output_schema_provider())
        return self._validate_output_schema

    @validate_output_schema.setter
    def validate_output_schema(self, value: bool) -> None:
        self._validate_output_schema = value

    async def resolve(self, scope: AccessScope) -> tuple[ManagedMcpTool, ...]:
        if not await self.grants.is_scope_active(scope):
            return ()
        allowed = await self.grants.allowed_ids("mcp_tool", scope)
        if not allowed:
            return ()
        servers = {row.id: row for row in await self.repository.servers() if row.status == "active"}
        return tuple(
            ManagedMcpTool(server=servers[tool.server_id], tool=tool)
            for tool in await self.repository.tools()
            if tool.id in allowed
            and tool.enabled
            and tool.available
            and tool.server_id in servers
            and not tool.configuration_error(servers[tool.server_id].profile)
        )

    async def check(self, expected: ManagedMcpTool, scope: AccessScope) -> None:
        from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
        from zhizhi_platform.mcp.repository import server_record, tool_record

        async with self.repository.sessions() as session:
            if not await self.grants.is_scope_active(scope, session=session):
                raise ValueError("MCP configuration or authorization changed.")
            allowed = await self.grants.allowed_ids("mcp_tool", scope, session=session)
            if expected.tool.id not in allowed:
                raise ValueError("MCP configuration or authorization changed.")
            tool_row = await session.get(McpToolModel, expected.tool.id)
            if tool_row is None:
                raise ValueError("MCP configuration or authorization changed.")
            server_row = await session.get(McpServerModel, tool_row.server_id)
            if server_row is None or server_row.status != "active":
                raise ValueError("MCP configuration or authorization changed.")
            current_tool = tool_record(tool_row)
            current_server = server_record(server_row)
            if (
                not current_tool.enabled
                or not current_tool.available
                or current_tool.configuration_error(current_server.profile)
                or current_tool != expected.tool
                or current_server.model_copy(update={"discovery_error": ""})
                != expected.server.model_copy(update={"discovery_error": ""})
            ):
                raise ValueError("MCP configuration or authorization changed.")

    def bind(
        self,
        entry: ManagedMcpTool,
        scope: AccessScope,
        images: McpImageStore,
        *,
        support_vision: bool,
        vision_analyzer: ToolImageAnalyzer | None = None,
        variables: Mapping[str, Any] | None = None,
    ) -> Tool:
        record = entry.tool
        if entry.server.profile == "business_data":
            raise ValueError("Data MCP is controlled by the current data-source binding.")
        schema = record.effective_input_schema(entry.server.profile)
        values = dict(variables or {})
        values.update(entry.server.variables)

        async def execute(arguments: dict[str, Any], _context: ToolContext) -> ToolResult:
            image_references: tuple[str, ...] = ()
            stage = "permission_check"
            try:
                await self.check(entry, scope)
                stage = "argument_validation"
                model_arguments = dict(arguments)
                call_values = _call_variables(values, record, entry.server)
                arguments = inject_arguments(
                    record.base_input_schema(entry.server.profile),
                    record.argument_bindings,
                    arguments,
                    call_values,
                )
                variable_headers = entry.server.variable_header_bindings
                extra_headers = (
                    _resolve_header_bindings(variable_headers, call_values)
                    if variable_headers
                    else None
                )

                def _call_remote() -> Any:
                    if variable_headers:
                        return self.remote.call(
                            entry.server,
                            record.remote_name,
                            arguments,
                            extra_headers=extra_headers,
                        )
                    return self.remote.call(entry.server, record.remote_name, arguments)

                stage = "remote_call"
                async with self.remote.response_budget.open():
                    result, image_references = await images.read_result(
                        _call_remote,
                        support_vision=support_vision or vision_analyzer is not None,
                    )
                if self.validate_output_schema and record.output_schema is not None:
                    stage = "output_schema_validation"
                    Draft202012Validator(record.output_schema).validate(result.structured)
                if result.structured is not None:
                    output = {
                        key: value
                        for key, value in result.structured.items()
                        if key
                        not in {
                            "mcp_image_reference",
                            "mcp_image_references",
                            "image_state",
                            "image_notice",
                        }
                    }
                else:
                    output = {
                        "content": [part for part in result.content if part.get("type") == "text"]
                    }
                if image_references and vision_analyzer is not None:
                    stage = "vision_analysis"
                    items = images.get_parts(image_references)
                    analysis = await vision_analyzer.analyze_tool_images(
                        [part for part, _ in items],
                        [meta for _, meta in items],
                        tool_name=record.model_name,
                        tool_arguments=model_arguments,
                    )
                    await images.release(image_references, viewed=True)
                    image_references = ()
                    output = {**output, "image_analysis": analysis}
                output_bytes = len(json.dumps(output).encode())
                if output_bytes > 256 * 1024:
                    logger.warning(
                        "MCP tool output exceeded size limit: server_id=%s tool_id=%s "
                        "remote_name=%s profile=%s bytes=%d limit=%d",
                        entry.server.id,
                        record.id,
                        record.remote_name,
                        entry.server.profile,
                        output_bytes,
                        256 * 1024,
                    )
                    await images.release(image_references, viewed=False)
                    return ToolResult(
                        output={"error": "MCP 返回内容超过上限，请缩小查询范围。"},
                        is_error=True,
                        metadata={"error_code": "mcp_output_too_large"},
                    )
                if image_references:
                    output = {**output, "mcp_image_references": list(image_references)}
                return ToolResult(output=output)
            except BaseException as exc:
                if image_references:
                    await images.release(image_references, viewed=False)
                if not isinstance(exc, Exception):
                    raise
                detail = _safe_error_detail(stage, exc)
                logger.warning(
                    "MCP tool execution failed: stage=%s server_id=%s tool_id=%s "
                    "remote_name=%s profile=%s error_type=%s detail=%s",
                    stage,
                    entry.server.id,
                    record.id,
                    record.remote_name,
                    entry.server.profile,
                    type(exc).__name__,
                    detail,
                )
                return ToolResult(
                    output={"error": str(exc) if isinstance(exc, McpToolError) else detail},
                    is_error=True,
                    metadata={"error_code": f"mcp_{stage}_failed"},
                )

        return Tool(
            name=record.model_name,
            description=record.description,
            input_schema=schema,
            function=execute,
            category="mcp",
            persistence_policy=PersistencePolicy.PROTECTED,
            trace_result=False,
        )
