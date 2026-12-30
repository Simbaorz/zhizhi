"""Super-admin section-based global configuration and Micro Compact tool catalog endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from gewu_agent_runtime.compaction import DEFAULT_MICRO_COMPACT_EXCLUDED_TOOL_NAMES
from gewu_core import ApplicationError, ApplicationErrorKind
from zhizhi_admin_api.dependencies import (
    AdminSessionDep,
    get_current_admin_session,
    require_super_admin,
)
from zhizhi_platform.agents.domain import TOOL_GROUPS
from zhizhi_platform.mcp.service import McpCatalogService
from zhizhi_platform.platform_config import (
    PlatformConfigProvider,
    PlatformConfigRepository,
    PlatformConfigSection,
    PlatformConfigSectionState,
    PlatformConfigSectionUpdate,
    validate_section_config,
)

router = APIRouter(
    prefix="/api/admin/global-config",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session), Depends(require_super_admin)],
)


class MicroCompactBuiltinToolItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    recommended_excluded: bool = False


class MicroCompactBuiltinToolGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    tools: tuple[MicroCompactBuiltinToolItem, ...]


class MicroCompactMcpToolItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    model_name: str
    display_name: str
    remote_name: str


class MicroCompactMcpServerGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    server_id: str
    server_name: str
    tools: tuple[MicroCompactMcpToolItem, ...]


class MicroCompactToolCatalogResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    default_excluded_tool_names: tuple[str, ...]
    builtin_groups: tuple[MicroCompactBuiltinToolGroup, ...]
    mcp_servers: tuple[MicroCompactMcpServerGroup, ...]


def get_repository(request: Request) -> PlatformConfigRepository:
    repo = getattr(getattr(request.app.state, "runtime", None), "platform_config_repository", None)
    if not isinstance(repo, PlatformConfigRepository):
        raise HTTPException(status_code=503, detail="Platform config is not configured.")
    return repo


def get_provider(request: Request) -> PlatformConfigProvider | None:
    runtime = getattr(request.app.state, "runtime", None)
    provider = getattr(runtime, "platform_config_provider", None)
    return provider if isinstance(provider, PlatformConfigProvider) else None


def get_mcp_service(request: Request) -> McpCatalogService | None:
    runtime = getattr(request.app.state, "runtime", None)
    service = getattr(runtime, "mcp_service", None)
    return service if isinstance(service, McpCatalogService) else None


RepoDep = Annotated[PlatformConfigRepository, Depends(get_repository)]


@router.get("")
async def get_global_config(
    repo: RepoDep,
    request: Request,
) -> dict[PlatformConfigSection, PlatformConfigSectionState]:
    provider = get_provider(request)
    if provider is not None:
        snapshot = await provider.get(force_refresh=True)
        return snapshot.sections_response()
    snapshot = await repo.load()
    return snapshot.sections_response()


@router.get("/micro-compact-tools")
async def get_micro_compact_tools(request: Request) -> MicroCompactToolCatalogResponse:
    builtin_groups = tuple(
        MicroCompactBuiltinToolGroup(
            key=group_key,
            label=group_label,
            tools=tuple(
                MicroCompactBuiltinToolItem(
                    name=tool_name,
                    recommended_excluded=tool_name in DEFAULT_MICRO_COMPACT_EXCLUDED_TOOL_NAMES,
                )
                for tool_name in tool_names
            ),
        )
        for group_key, group_label, tool_names in TOOL_GROUPS
    )
    mcp_servers: list[MicroCompactMcpServerGroup] = []
    mcp_service = get_mcp_service(request)
    if mcp_service is not None:
        servers = [
            server
            for server in await mcp_service.repository.servers()
            if server.status == "active" and getattr(server, "profile", "") != "business_data"
        ]
        tools_by_server: dict[str, list[MicroCompactMcpToolItem]] = {}
        for tool in await mcp_service.repository.tools():
            if not tool.available or not tool.enabled:
                continue
            tools_by_server.setdefault(tool.server_id, []).append(
                MicroCompactMcpToolItem(
                    id=tool.id,
                    model_name=tool.model_name,
                    display_name=tool.display_name or tool.model_name,
                    remote_name=tool.remote_name,
                )
            )
        for server in sorted(servers, key=lambda item: item.name.lower()):
            items = sorted(
                tools_by_server.get(server.id, ()),
                key=lambda item: item.model_name.lower(),
            )
            if items:
                mcp_servers.append(
                    MicroCompactMcpServerGroup(
                        server_id=server.id,
                        server_name=server.name,
                        tools=tuple(items),
                    )
                )
    return MicroCompactToolCatalogResponse(
        default_excluded_tool_names=tuple(sorted(DEFAULT_MICRO_COMPACT_EXCLUDED_TOOL_NAMES)),
        builtin_groups=builtin_groups,
        mcp_servers=tuple(mcp_servers),
    )


@router.put("/{section}")
async def save_global_config_section(
    section: Annotated[PlatformConfigSection, Path()],
    payload: PlatformConfigSectionUpdate,
    user: AdminSessionDep,
    repo: RepoDep,
    request: Request,
) -> PlatformConfigSectionState:
    try:
        validated = validate_section_config(section, payload.config)
    except ValidationError as exc:
        first_error = exc.errors()[0] if exc.errors() else None
        detail = str(first_error["msg"]) if first_error else "全局配置参数不合法。"
        raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, detail) from exc
    if section == "security" and getattr(validated, "login_throttle_enabled", False):
        runtime = getattr(request.app.state, "runtime", None)
        settings = getattr(runtime, "settings", None)
        redis_settings = getattr(settings, "redis", None)
        if redis_settings is not None and not getattr(redis_settings, "enabled", True):
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "当前环境未启用 Redis，无法开启管理员登录失败限流。",
            )
    saved = await repo.save_section(section, payload, user.user.id)
    provider = get_provider(request)
    if provider is not None:
        await provider.get(force_refresh=True)
    return saved
