"""Public endpoints for one-time Zhizhi installation."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from zhizhi_admin_api.dependencies import AdminBootstrapServiceDep
from zhizhi_platform.iam import AdminSeedError, InstallationStatus

router = APIRouter(prefix="/api/admin/bootstrap", tags=["admin-bootstrap"])


class BootstrapStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: str
    bootstrap_enabled: bool


class BootstrapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bootstrap_token: str = Field(min_length=1)
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="超级管理员", min_length=1, max_length=128)
    encrypted_password: str = Field(min_length=1)


def _response(
    service: AdminBootstrapServiceDep,
    status: InstallationStatus,
) -> BootstrapStatusResponse:
    return BootstrapStatusResponse(
        state=status.state.value,
        bootstrap_enabled=service.bootstrap_enabled(status),
    )


@router.get("/status", response_model=BootstrapStatusResponse)
async def bootstrap_status(
    service: AdminBootstrapServiceDep,
) -> BootstrapStatusResponse:
    """Return durable installation state without exposing account details."""

    return _response(service, await service.status())


@router.post("", response_model=BootstrapStatusResponse)
async def initialize_bootstrap(
    payload: BootstrapRequest,
    request: Request,
    service: AdminBootstrapServiceDep,
) -> BootstrapStatusResponse:
    """Create the first super administrator and permanently seal setup."""

    client_ip = request.client.host if request.client is not None else "unknown"
    runtime = getattr(request.app.state, "runtime", None)
    auth_service = getattr(runtime, "auth_service", None) or getattr(
        request.app.state, "admin_auth_service", None
    )
    throttle = getattr(auth_service, "_login_throttle", None)
    if throttle is not None:
        decision = await throttle.check_key("bootstrap", client_ip)
        if decision.blocked:
            raise HTTPException(
                status_code=429,
                detail="初始化尝试次数过多，请稍后重试。",
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )
    try:
        status = await service.initialize(
            bootstrap_token=payload.bootstrap_token,
            username=payload.username,
            display_name=payload.display_name,
            encrypted_password=payload.encrypted_password,
        )
    except AdminSeedError as exc:
        if throttle is not None and exc.status_code in {401, 403}:
            await throttle.register_key_failure("bootstrap", client_ip)
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if throttle is not None:
        await throttle.clear_key("bootstrap", client_ip)
    return _response(service, status)
