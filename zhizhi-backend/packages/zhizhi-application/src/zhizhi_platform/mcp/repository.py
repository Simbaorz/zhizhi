"""Versioned MCP catalog persistence. Discovery never changes grants or overrides."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import db_now
from zhizhi_platform.mcp.domain import (
    RESERVED_BUILTIN_TOOL_NAMES,
    McpHeaderSpec,
    McpServerInput,
    McpServerRecord,
    McpServerVariablesUpdate,
    McpToolRecord,
    McpToolUpdate,
    public_tool_name,
)
from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
from zhizhi_platform.resource_access.models import ResourceGrantModel
from zhizhi_platform.variables import require_custom_keys


def server_record(row: McpServerModel) -> McpServerRecord:
    return McpServerRecord.model_validate(
        {
            key: getattr(row, key)
            for key in McpServerRecord.model_fields
            if key != "has_authorization"
        }
        | {"has_authorization": bool(row.authorization_ciphertext)}
    )


def tool_record(row: McpToolModel) -> McpToolRecord:
    return McpToolRecord.model_validate(
        {
            key: (getattr(row, key) or "") if key == "custom_name" else getattr(row, key)
            for key in McpToolRecord.model_fields
        }
    )


def conflict() -> ApplicationError:
    return ApplicationError(ApplicationErrorKind.CONFLICT, "MCP 配置已变更，请刷新后重试。")


class McpRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def servers(self, *, session: AsyncSession | None = None) -> tuple[McpServerRecord, ...]:
        query = select(McpServerModel).order_by(McpServerModel.name)
        if session is not None:
            return tuple(server_record(row) for row in await session.scalars(query))
        async with self.sessions() as own_session:
            return tuple(server_record(row) for row in await own_session.scalars(query))

    async def get_server(self, server_id: str) -> McpServerRecord:
        async with self.sessions() as session:
            row = await session.get(McpServerModel, server_id)
            if row is None:
                raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "MCP 服务不存在。")
            return server_record(row)

    async def due_server_ids(self) -> tuple[str, ...]:
        now = db_now()
        async with self.sessions() as session:
            rows = await session.execute(
                select(
                    McpServerModel.id,
                    McpServerModel.refreshed_at,
                    McpServerModel.refresh_interval_seconds,
                )
                .where(McpServerModel.status == "active")
                .order_by(McpServerModel.refreshed_at, McpServerModel.id)
            )
            return tuple(
                server_id
                for server_id, refreshed_at, interval in rows
                if refreshed_at is None or refreshed_at + timedelta(seconds=interval) <= now
            )

    async def tools(
        self, server_id: str | None = None, *, session: AsyncSession | None = None
    ) -> tuple[McpToolRecord, ...]:
        query = select(McpToolModel).order_by(McpToolModel.server_id, McpToolModel.remote_name)
        if server_id is not None:
            query = query.where(McpToolModel.server_id == server_id)
        if session is not None:
            return tuple(tool_record(row) for row in await session.scalars(query))
        async with self.sessions() as own_session:
            return tuple(tool_record(row) for row in await own_session.scalars(query))

    async def save_server(
        self,
        server_id: str,
        value: McpServerInput,
        ciphertext: str | None = None,
        *,
        build_credentials: Callable[[str], tuple[str, bool]] | None = None,
    ) -> McpServerRecord:
        try:
            async with self.sessions() as session, session.begin():
                row = (
                    await session.get(McpServerModel, server_id, with_for_update=True)
                    if server_id
                    else None
                )
                if (
                    (server_id and row is None)
                    or (row is not None and row.version != value.version)
                    or (row is None and value.version)
                ):
                    raise conflict()
                if row is not None and row.profile != value.profile:
                    raise ApplicationError(
                        ApplicationErrorKind.INVALID_INPUT,
                        "不能修改已有 MCP 服务的服务类型，请新增服务。",
                    )
                if row is not None:
                    from urllib.parse import urlsplit as _urlsplit

                    old_p = _urlsplit(row.endpoint_url)
                    new_p = _urlsplit(value.endpoint_url)
                    old_origin = (
                        old_p.scheme.lower(),
                        (old_p.hostname or "").lower(),
                        old_p.port or (80 if old_p.scheme.lower() == "http" else 443),
                    )
                    new_origin = (
                        new_p.scheme.lower(),
                        (new_p.hostname or "").lower(),
                        new_p.port or (80 if new_p.scheme.lower() == "http" else 443),
                    )
                    if (
                        old_origin != new_origin
                        or (row.host or "") != (value.host or "")
                        or (row.verify_tls and not value.verify_tls)
                    ) and any(
                        item.source == "static"
                        and not (item.value.get_secret_value() if item.value is not None else "")
                        for item in value.headers
                    ):
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT,
                            "修改服务地址、Host 覆盖或关闭 TLS 校验后，请重新填写静态请求头凭据。",
                        )
                    configured_tools = await session.scalars(
                        select(McpToolModel).where(McpToolModel.server_id == row.id)
                    )
                    used = {
                        key
                        for tool in configured_tools
                        for key in tool.argument_bindings.values()
                        if key.startswith("mcp.")
                    }
                    if used - value.variables.keys():
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT,
                            "服务变量仍被工具参数引用，请先解除引用。",
                        )
                variable_header_keys = {
                    item.variable_key for item in value.headers if item.source == "variable"
                }
                header_service_keys = {
                    key for key in variable_header_keys if key.startswith("mcp.")
                }
                if header_service_keys - value.variables.keys():
                    raise ApplicationError(
                        ApplicationErrorKind.INVALID_INPUT,
                        "请求头引用的服务变量不存在。",
                    )
                await require_custom_keys(session, variable_header_keys)
                existing_ciphertext = row.authorization_ciphertext if row is not None else ""
                if build_credentials is not None:
                    new_ciphertext, secrets_changed = build_credentials(existing_ciphertext)
                else:
                    new_ciphertext = ciphertext if ciphertext is not None else existing_ciphertext
                    secrets_changed = ciphertext is not None
                header_specs = [
                    McpHeaderSpec(
                        name=item.name,
                        source=item.source,
                        variable_key=item.variable_key if item.source == "variable" else "",
                        has_value=item.source == "static",
                    ).model_dump()
                    for item in value.headers
                ]
                existing_static_names = (
                    [
                        str(item.get("name", ""))
                        for item in (row.headers or ())
                        if isinstance(item, dict) and item.get("source") == "static"
                    ]
                    if row is not None
                    else []
                )
                new_static_names = [item.name for item in value.headers if item.source == "static"]
                runtime_only = (
                    row is not None
                    and all(
                        getattr(row, key) == item
                        for key, item in value.model_dump(
                            exclude={"version", "variables", "headers"}
                        ).items()
                    )
                    and not secrets_changed
                    and existing_static_names == new_static_names
                )
                if row is None:
                    row = McpServerModel(version=0)
                    session.add(row)
                for key, item in value.model_dump(exclude={"version", "headers"}).items():
                    setattr(row, key, item)
                row.headers = header_specs
                row.authorization_ciphertext = new_ciphertext
                row.version += 1
                if not runtime_only:
                    row.refreshed_at = None
                for tool in (
                    await session.scalars(
                        select(McpToolModel).where(McpToolModel.server_id == row.id)
                    )
                    if row.id and not runtime_only
                    else ()
                ):
                    tool.available = False
                await session.flush()
                return server_record(row)
        except IntegrityError as exc:
            raise ApplicationError(ApplicationErrorKind.CONFLICT, "MCP 服务名称已存在。") from exc

    async def save_tool(self, tool_id: str, value: McpToolUpdate) -> McpToolRecord:
        try:
            return await self._save_tool(tool_id, value)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "模型调用名称已被其他工具使用。"
            ) from exc

    async def save_variables(
        self, server_id: str, value: McpServerVariablesUpdate
    ) -> McpServerRecord:
        async with self.sessions() as session, session.begin():
            row = await session.get(McpServerModel, server_id, with_for_update=True)
            if row is None or row.version != value.version:
                raise conflict()
            tools = await session.scalars(
                select(McpToolModel).where(McpToolModel.server_id == server_id)
            )
            used = {
                key
                for tool in tools
                for key in tool.argument_bindings.values()
                if key.startswith("mcp.")
            } | {
                str(item.get("variable_key", ""))
                for item in (row.headers or ())
                if isinstance(item, dict)
                and item.get("source") == "variable"
                and str(item.get("variable_key", "")).startswith("mcp.")
            }
            if used - value.variables.keys():
                raise ApplicationError(
                    ApplicationErrorKind.INVALID_INPUT,
                    "服务变量仍被请求头或工具参数引用，请先解除引用。",
                )
            row.variables = dict(value.variables)
            row.version += 1
            await session.flush()
            return server_record(row)

    async def _save_tool(self, tool_id: str, value: McpToolUpdate) -> McpToolRecord:
        async with self.sessions() as session, session.begin():
            target = await session.get(McpToolModel, tool_id)
            if target is None:
                raise conflict()
            server = await session.get(McpServerModel, target.server_id, with_for_update=True)
            row = await session.get(
                McpToolModel, tool_id, with_for_update=True, populate_existing=True
            )
            if row is None or row.version != value.version or server is None:
                raise conflict()
            if server.profile == "business_data" and (value.custom_name or value.argument_bindings):
                raise ApplicationError(
                    ApplicationErrorKind.INVALID_INPUT,
                    "业务查询由专用适配器管理，不能修改调用名称或参数来源。",
                )
            if value.custom_name in RESERVED_BUILTIN_TOOL_NAMES:
                raise ApplicationError(
                    ApplicationErrorKind.INVALID_INPUT, "不能使用内置工具的保留名称。"
                )
            if value.custom_name and await session.scalar(
                select(McpToolModel.id).where(
                    McpToolModel.id != row.id, McpToolModel.name == value.custom_name
                )
            ):
                raise ApplicationError(ApplicationErrorKind.CONFLICT, "模型调用名称已存在。")
            candidate = tool_record(row).model_copy(
                update={"argument_bindings": value.argument_bindings}
            )
            try:
                candidate.effective_input_schema(server_record(server).profile)
            except ValueError as exc:
                raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, str(exc)) from exc
            await require_custom_keys(session, set(value.argument_bindings.values()))
            if {
                key for key in value.argument_bindings.values() if key.startswith("mcp.")
            } - server.variables.keys():
                raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "引用的服务变量不存在。")
            row.custom_name = value.custom_name or None
            row.argument_bindings = dict(value.argument_bindings)
            row.display_name, row.custom_description, row.enabled = (
                value.display_name,
                value.custom_description,
                value.enabled,
            )
            row.version += 1
            await session.flush()
            return tool_record(row)

    async def publish(
        self, expected: McpServerRecord, definitions: tuple[dict[str, Any], ...]
    ) -> None:
        async with self.sessions() as session, session.begin():
            server = await session.get(McpServerModel, expected.id, with_for_update=True)
            if server is None or server.version != expected.version or server.status != "active":
                raise conflict()
            rows = {
                row.remote_name: row
                for row in await session.scalars(
                    select(McpToolModel)
                    .where(McpToolModel.server_id == server.id)
                    .with_for_update()
                )
            }
            for existing_tool in rows.values():
                existing_tool.available = False
            for definition in definitions:
                remote = definition["name"]
                row = rows.get(remote)
                if row is None:
                    row = McpToolModel(
                        server_id=server.id,
                        remote_name=remote,
                        name=(
                            remote
                            if server.profile == "business_data"
                            else public_tool_name(server.id, remote)
                        ),
                    )
                    session.add(row)
                row.original_description = definition.get("description", "")
                row.input_schema = definition["inputSchema"]
                row.output_schema = definition.get("outputSchema")
                row.available = True
            server.discovery_error, server.refreshed_at = "", db_now()

    async def discovery_failed(self, expected: McpServerRecord) -> None:
        async with self.sessions() as session, session.begin():
            row = await session.get(McpServerModel, expected.id, with_for_update=True)
            if row is not None and row.version == expected.version:
                row.discovery_error = "工具同步失败，请检查服务连接和鉴权。"
                row.refreshed_at = db_now()

    async def remove(self, server_id: str, version: int) -> None:
        from zhizhi_platform.agents.models import AgentModel

        async with self.sessions() as session, session.begin():
            server = await session.get(McpServerModel, server_id, with_for_update=True)
            if server is None or server.version != version:
                raise conflict()
            tool_ids = set(
                await session.scalars(
                    select(McpToolModel.id).where(McpToolModel.server_id == server_id)
                )
            )
            if tool_ids:
                configs = await session.scalars(select(AgentModel.config))
                for raw in configs:
                    if not isinstance(raw, dict):
                        continue
                    defs: list[Any] = []
                    if isinstance(raw.get("main"), dict):
                        defs.append(raw["main"])
                    if isinstance(raw.get("subagents"), list):
                        defs.extend(item for item in raw["subagents"] if isinstance(item, dict))
                    for item in defs:
                        selected = item.get("mcp_tool_ids")
                        if isinstance(selected, list) and any(tid in tool_ids for tid in selected):
                            raise ApplicationError(
                                ApplicationErrorKind.CONFLICT,
                                "该 MCP 服务的工具仍被智能体引用，请先解除智能体绑定后再删除。",
                            )
            ids = select(McpToolModel.id).where(McpToolModel.server_id == server_id)
            await session.execute(
                delete(ResourceGrantModel).where(
                    ResourceGrantModel.resource_type == "mcp_tool",
                    ResourceGrantModel.resource_id.in_(ids),
                )
            )
            await session.execute(delete(McpToolModel).where(McpToolModel.server_id == server_id))
            await session.delete(server)
