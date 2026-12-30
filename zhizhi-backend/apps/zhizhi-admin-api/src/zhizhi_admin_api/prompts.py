"""Super-admin prompt library with two-level fragment groups and simulation preview."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from zhizhi_admin_api.dependencies import AdminSessionDep, get_current_admin_session
from zhizhi_platform.prompt_management.catalog import (
    CONDITIONS,
    VARIABLES,
    ConditionDefinition,
    VariableDefinition,
)
from zhizhi_platform.prompt_management.domain import (
    Fragment,
    FragmentGroup,
    FragmentGroupWrite,
    FragmentWrite,
    PreviewRequest,
    PromptWrite,
    SystemPromptDefinition,
    VersionRequest,
)
from zhizhi_platform.prompt_management.rendering import PromptPreview
from zhizhi_platform.prompt_management.repository import PromptLibrary, PromptRepository
from zhizhi_platform.variables import VariableRepository

EXAMPLE_TOOLS: tuple[str, ...] = (
    "list",
    "read",
    "glob",
    "grep",
    "skill",
    "ask_user",
    "delegate_agent",
    "query_business_data",
)


def require_super(user: AdminSessionDep) -> None:
    if not user.is_super:
        raise HTTPException(status_code=403, detail="仅超级管理员可管理系统提示词。")


router = APIRouter(
    prefix="/api/admin/prompts",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session), Depends(require_super)],
)


def get_repository(request: Request) -> PromptRepository:
    service = getattr(getattr(request.app.state, "runtime", None), "prompts", None)
    if not isinstance(service, PromptRepository):
        raise HTTPException(status_code=503, detail="Prompt management is not configured.")
    return service


RepositoryDep = Annotated[PromptRepository, Depends(get_repository)]


class PromptCatalog(BaseModel):
    model_config = ConfigDict(frozen=True)
    variables: tuple[VariableDefinition, ...]
    conditions: tuple[ConditionDefinition, ...]
    example_tools: tuple[str, ...]


@router.get("/catalog")
async def catalog(repository: RepositoryDep) -> PromptCatalog:
    custom = await VariableRepository(repository.sessions).list()
    return PromptCatalog(
        variables=(
            *(item for item in VARIABLES if item.prompt_allowed),
            *(row.definition() for row in custom),
        ),
        conditions=CONDITIONS,
        example_tools=EXAMPLE_TOOLS,
    )


@router.get("")
async def library(repository: RepositoryDep) -> PromptLibrary:
    return await repository.library()


@router.post("/groups")
async def create_group(
    value: FragmentGroupWrite, repository: RepositoryDep, user: AdminSessionDep
) -> FragmentGroup:
    return await repository.save_group(None, value, user.user.id)


@router.put("/groups/{group_id}")
async def update_group(
    group_id: str, value: FragmentGroupWrite, repository: RepositoryDep, user: AdminSessionDep
) -> FragmentGroup:
    return await repository.save_group(group_id, value, user.user.id)


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: str, value: VersionRequest, repository: RepositoryDep
) -> dict[str, bool]:
    await repository.delete_group(group_id, value.version)
    return {"deleted": True}


@router.post("/fragments")
async def create_fragment(
    value: FragmentWrite, repository: RepositoryDep, user: AdminSessionDep
) -> Fragment:
    return await repository.save_fragment(None, value, user.user.id)


@router.put("/fragments/{fragment_id}")
async def update_fragment(
    fragment_id: str, value: FragmentWrite, repository: RepositoryDep, user: AdminSessionDep
) -> Fragment:
    return await repository.save_fragment(fragment_id, value, user.user.id)


@router.delete("/fragments/{fragment_id}")
async def delete_fragment(
    fragment_id: str, value: VersionRequest, repository: RepositoryDep
) -> dict[str, bool]:
    await repository.delete_fragment(fragment_id, value.version)
    return {"deleted": True}


@router.post("/templates")
async def create_prompt(
    value: PromptWrite, repository: RepositoryDep, user: AdminSessionDep
) -> SystemPromptDefinition:
    return await repository.save_prompt(None, value, user.user.id)


@router.put("/templates/{prompt_id}")
async def update_prompt(
    prompt_id: str, value: PromptWrite, repository: RepositoryDep, user: AdminSessionDep
) -> SystemPromptDefinition:
    return await repository.save_prompt(prompt_id, value, user.user.id)


@router.delete("/templates/{prompt_id}")
async def delete_prompt(
    prompt_id: str, value: VersionRequest, repository: RepositoryDep
) -> dict[str, bool]:
    await repository.delete_prompt(prompt_id, value.version)
    return {"deleted": True}


@router.post("/preview")
async def preview(value: PreviewRequest, repository: RepositoryDep) -> PromptPreview:
    return await repository.preview(value.prompt, value.context)
