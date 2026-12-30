"""Super-admin runtime process monitor endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from zhizhi_admin_api.dependencies import get_current_admin_session, require_super_admin
from zhizhi_platform.runtime_monitor.contracts import RuntimeMonitorOverview
from zhizhi_platform.runtime_monitor.service import RuntimeMonitorRepository

router = APIRouter(
    prefix="/api/admin/runtime-monitor",
    tags=["admin"],
    dependencies=[Depends(get_current_admin_session), Depends(require_super_admin)],
)


def get_repository(request: Request) -> RuntimeMonitorRepository:
    repo = getattr(getattr(request.app.state, "runtime", None), "runtime_monitor_repository", None)
    if not isinstance(repo, RuntimeMonitorRepository):
        raise HTTPException(status_code=503, detail="Runtime monitor is not configured.")
    return repo


RepoDep = Annotated[RuntimeMonitorRepository, Depends(get_repository)]


@router.get("")
async def overview(
    repo: RepoDep,
    include_offline: bool = Query(default=False),
) -> RuntimeMonitorOverview:
    return await repo.overview(include_offline=include_offline)
