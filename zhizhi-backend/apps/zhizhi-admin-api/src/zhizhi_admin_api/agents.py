"""Organization-scoped multi-agent CRUD, cloning, default agent, and prompt preview API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from zhizhi_admin_api.dependencies import AdminSessionDep, get_current_admin_session
from zhizhi_platform.agents.admin_service import AgentAdminService
from zhizhi_platform.agents.domain import (
    DefaultAgentUpdate,
    ManagedAgentClone,
    ManagedAgentCreate,
    ManagedAgentRecord,
    ManagedAgentUpdate,
)
from zhizhi_platform.iam.models import AdminScopeRef
from zhizhi_platform.prompt_management.domain import PromptRenderContext, VersionRequest
from zhizhi_platform.prompt_management.rendering import PromptPreview

router = APIRouter(
    prefix="/api/admin/agents",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session)],
)


def get_service(request: Request) -> AgentAdminService:
    service = getattr(getattr(request.app.state, "runtime", None), "agent_service", None)
    if not isinstance(service, AgentAdminService):
        raise HTTPException(status_code=503, detail="Agent management is not configured.")
    return service


ServiceDep = Annotated[AgentAdminService, Depends(get_service)]


@router.post("/list")
async def list_agents(
    scope: AdminScopeRef, user: AdminSessionDep, service: ServiceDep
) -> dict[str, object]:
    return await service.page(user, scope)


@router.post("")
async def create_agent(
    payload: ManagedAgentCreate,
    user: AdminSessionDep,
    service: ServiceDep,
    tenant_id: Annotated[str, Query(min_length=1, max_length=64)],
) -> ManagedAgentRecord:
    return await service.create(user, tenant_id, payload)


@router.put("/default")
async def save_default_agent(
    payload: DefaultAgentUpdate,
    user: AdminSessionDep,
    service: ServiceDep,
    tenant_id: Annotated[str, Query(min_length=1, max_length=64)],
) -> dict[str, object]:
    return await service.save_default(user, tenant_id, payload)


@router.put("/{agent_id}")
async def update_agent(
    agent_id: str,
    payload: ManagedAgentUpdate,
    user: AdminSessionDep,
    service: ServiceDep,
) -> ManagedAgentRecord:
    return await service.update(user, agent_id, payload)


@router.post("/{agent_id}/clone")
async def clone_agent(
    agent_id: str,
    payload: ManagedAgentClone,
    user: AdminSessionDep,
    service: ServiceDep,
) -> ManagedAgentRecord:
    return await service.clone(user, agent_id, payload)


@router.delete("/{agent_id}")
async def delete_agent(
    agent_id: str,
    payload: VersionRequest,
    user: AdminSessionDep,
    service: ServiceDep,
) -> dict[str, bool]:
    await service.delete(user, agent_id, payload.version)
    return {"deleted": True}


@router.post("/{agent_id}/preview-prompt")
async def preview_agent_prompt(
    agent_id: str,
    context: PromptRenderContext,
    user: AdminSessionDep,
    service: ServiceDep,
    prompt_id: Annotated[str, Query(max_length=64)] = "",
    subagent_key: Annotated[str, Query(max_length=64)] = "",
) -> PromptPreview:
    return await service.preview_prompt(
        user, agent_id, context, prompt_id=prompt_id, subagent_key=subagent_key
    )
