"""Unified scoped resource-authorization API on Zhizhi's organization tree."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from zhizhi_admin_api.dependencies import AdminSessionDep
from zhizhi_platform.iam.models import AdminScopeRef
from zhizhi_platform.resource_access.domain import ResourceGrant, ResourceType
from zhizhi_platform.resource_access.service import (
    GrantTreeSaveRequest,
    ResourceEntry,
    ResourceGrantAdminService,
)

router = APIRouter(prefix="/api/admin/resource-grants", tags=["admin"])


def get_service(request: Request) -> ResourceGrantAdminService:
    service = getattr(getattr(request.app.state, "runtime", None), "resource_grant_service", None)
    if not isinstance(service, ResourceGrantAdminService):
        raise HTTPException(status_code=503, detail="Resource authorization is not configured.")
    return service


ServiceDep = Annotated[ResourceGrantAdminService, Depends(get_service)]


class GrantCatalogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: AdminScopeRef
    resource_type: ResourceType


class GrantCatalogResponse(BaseModel):
    resources: list[ResourceEntry]
    grants: list[ResourceGrant]
    grant_scope_labels: dict[str, str] = Field(default_factory=dict)
    can_edit: bool
    mcp_tool_names: dict[str, str] = Field(default_factory=dict)
    mcp_tool_unavailable_ids: list[str] = Field(default_factory=list)


class GrantTreeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=64)
    resource_type: ResourceType
    resource_id: str = Field(min_length=1, max_length=128)


@router.post("/list")
async def list_grants(
    query: GrantCatalogRequest, user: AdminSessionDep, service: ServiceDep
) -> GrantCatalogResponse:
    return GrantCatalogResponse.model_validate(
        await service.page(user, query.scope, query.resource_type)
    )


@router.put("")
async def save_grant(
    grant: ResourceGrant, user: AdminSessionDep, service: ServiceDep
) -> ResourceGrant:
    return await service.save(user, grant)


@router.delete("")
async def delete_grant(
    grant: ResourceGrant, user: AdminSessionDep, service: ServiceDep
) -> dict[str, bool]:
    await service.remove(user, grant)
    return {"deleted": True}


@router.post("/tree")
async def grant_tree(
    query: GrantTreeRequest, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.tree(user, query.tenant_id, query.resource_type, query.resource_id)


@router.put("/tree")
async def save_grant_tree(
    request: GrantTreeSaveRequest, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.save_tree(user, request)
