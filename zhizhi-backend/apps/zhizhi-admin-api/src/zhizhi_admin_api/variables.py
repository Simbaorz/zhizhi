"""Super-admin variable catalog and versioned global values."""

from typing import Annotated

from fastapi import APIRouter, Depends

from zhizhi_admin_api.dependencies import (
    AdminSessionDep,
    get_current_admin_session,
    require_super_admin,
)
from zhizhi_admin_api.prompts import RepositoryDep
from zhizhi_platform.prompt_management.catalog import VARIABLES
from zhizhi_platform.prompt_management.domain import VersionRequest
from zhizhi_platform.variables import VariableRecord, VariableRepository, VariableWrite

router = APIRouter(
    prefix="/api/admin/variables",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session), Depends(require_super_admin)],
)


def variables(repository: RepositoryDep) -> VariableRepository:
    return VariableRepository(repository.sessions)


VariablesDep = Annotated[VariableRepository, Depends(variables)]


@router.get("")
async def catalog(repository: VariablesDep) -> dict[str, object]:
    custom = await repository.list()
    return {"builtin": VARIABLES, "custom": custom}


@router.post("")
async def create(
    value: VariableWrite, user: AdminSessionDep, repository: VariablesDep
) -> VariableRecord:
    del user
    return await repository.save(None, value)


@router.put("/{key}")
async def update(
    key: str, value: VariableWrite, user: AdminSessionDep, repository: VariablesDep
) -> VariableRecord:
    del user
    return await repository.save(key, value)


@router.delete("/{key}")
async def remove(key: str, value: VersionRequest, repository: VariablesDep) -> dict[str, bool]:
    await repository.delete(key, value.version)
    return {"deleted": True}
