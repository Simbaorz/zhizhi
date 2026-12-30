"""Super-admin platform global configuration endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from zhizhi_admin_api.dependencies import (
    AdminSessionDep,
    get_current_admin_session,
    require_super_admin,
)
from zhizhi_platform.platform_config import (
    PlatformConfigRepository,
    PlatformConfigSnapshot,
    PlatformConfigUpdate,
)

router = APIRouter(
    prefix="/api/admin/global-config",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session), Depends(require_super_admin)],
)


def get_repository(request: Request) -> PlatformConfigRepository:
    repo = getattr(getattr(request.app.state, "runtime", None), "platform_config_repository", None)
    if not isinstance(repo, PlatformConfigRepository):
        raise HTTPException(status_code=503, detail="Platform config is not configured.")
    return repo


RepoDep = Annotated[PlatformConfigRepository, Depends(get_repository)]


@router.get("")
async def get_global_config(repo: RepoDep) -> PlatformConfigSnapshot:
    return await repo.load()


@router.put("")
async def save_global_config(
    payload: PlatformConfigUpdate, user: AdminSessionDep, repo: RepoDep
) -> PlatformConfigSnapshot:
    return await repo.save(payload, user.user.id)
