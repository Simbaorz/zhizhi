"""Super-admin-only MCP definitions; scoped grants use the common resource API."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from zhizhi_admin_api.dependencies import AdminSessionDep
from zhizhi_platform.mcp.domain import (
    McpServerInput,
    McpServerVariablesUpdate,
    McpToolUpdate,
)
from zhizhi_platform.mcp.service import McpCatalogService

router = APIRouter(prefix="/api/admin/mcp", tags=["admin"])


def get_service(request: Request) -> McpCatalogService:
    service = getattr(getattr(request.app.state, "runtime", None), "mcp_service", None)
    if not isinstance(service, McpCatalogService):
        raise HTTPException(status_code=503, detail="MCP management is not configured.")
    return service


ServiceDep = Annotated[McpCatalogService, Depends(get_service)]


class VersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)


@router.get("")
async def page(user: AdminSessionDep, service: ServiceDep) -> dict[str, object]:
    return await service.page(user)


@router.post("/servers")
async def create(
    value: McpServerInput, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.save_server(user, "", value)


@router.put("/servers/{server_id}")
async def update(
    server_id: str, value: McpServerInput, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.save_server(user, server_id, value)


@router.post("/servers/{server_id}/sync")
async def sync(server_id: str, user: AdminSessionDep, service: ServiceDep) -> dict[str, bool]:
    await service.sync_server(user, server_id)
    return {"synced": True}


@router.put("/servers/{server_id}/variables")
async def save_variables(
    server_id: str, value: McpServerVariablesUpdate, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.save_variables(user, server_id, value)


@router.delete("/servers/{server_id}")
async def remove(
    server_id: str, value: VersionRequest, user: AdminSessionDep, service: ServiceDep
) -> dict[str, bool]:
    await service.delete_server(user, server_id, value.version)
    return {"deleted": True}


@router.put("/tools/{tool_id}")
async def update_tool(
    tool_id: str, value: McpToolUpdate, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.save_tool(user, tool_id, value)
