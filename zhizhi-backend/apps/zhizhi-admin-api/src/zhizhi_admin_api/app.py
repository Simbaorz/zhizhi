"""Management-facing 致知 FastAPI process entrypoint."""

from __future__ import annotations

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from gewu_core.config import BootstrapSettings, load_bootstrap_settings_as
from gewu_core.http import (
    DownloadEgressMiddleware,
    HttpRequestBodyLimitMiddleware,
    UploadIngressMiddleware,
    create_base_http_app,
    create_lifespan,
)
from gewu_core.http.lifecycle import HttpProcessRuntime
from zhizhi_admin_api.agents import router as agents_router
from zhizhi_admin_api.auth import router as auth_router
from zhizhi_admin_api.bootstrap import router as bootstrap_router
from zhizhi_admin_api.data_sources import router as data_sources_router
from zhizhi_admin_api.git_repositories import router as git_repositories_router
from zhizhi_admin_api.global_config import router as global_config_router
from zhizhi_admin_api.http_policy import (
    admin_request_body_limit,
    is_admin_download_request,
    is_admin_upload_request,
)
from zhizhi_admin_api.llm import router as llm_router
from zhizhi_admin_api.mcp import router as mcp_router
from zhizhi_admin_api.mutation_audit import AdminMutationAuditMiddleware
from zhizhi_admin_api.organization import router as organization_router
from zhizhi_admin_api.prompts import router as prompts_router
from zhizhi_admin_api.resource_access import router as resource_access_router
from zhizhi_admin_api.response_security import AdminNoStoreMiddleware
from zhizhi_admin_api.roles import router as roles_router
from zhizhi_admin_api.runtime import ZhizhiAdminApiRuntime
from zhizhi_admin_api.runtime_monitor import router as runtime_monitor_router
from zhizhi_admin_api.scene_assets import router as scene_assets_router
from zhizhi_admin_api.scene_files import router as scene_files_router
from zhizhi_admin_api.scene_git import router as scene_git_router
from zhizhi_admin_api.scopes import router as scopes_router
from zhizhi_admin_api.settings import AdminApiBootstrapSettings
from zhizhi_admin_api.skills import skill_files_router, skills_router
from zhizhi_admin_api.tenant_members import router as tenant_members_router
from zhizhi_admin_api.users import router as users_router
from zhizhi_admin_api.variables import router as variables_router


def _route_path(scope: Scope) -> str:
    path = str(scope.get("path") or "")
    root_path = str(scope.get("root_path") or "").rstrip("/")
    if root_path and path.startswith(root_path):
        stripped = path[len(root_path) :]
        if not stripped or stripped.startswith("/"):
            return stripped or "/"
    return path


class AdminPlatformConfigRefreshMiddleware:
    """Keep this Admin API replica's PlatformConfigProvider fresh within its TTL."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _route_path(scope).startswith("/api/admin/"):
            state = getattr(scope.get("app"), "state", None)
            runtime = getattr(state, "runtime", None)
            provider = getattr(runtime, "platform_config_provider", None)
            if provider is not None:
                await provider.get()
        await self.app(scope, receive, send)


def create_admin_app(
    *,
    bootstrap: BootstrapSettings | None = None,
    runtime: HttpProcessRuntime | None = None,
) -> FastAPI:
    """Create an app that will compose only management dependencies."""
    resolved_bootstrap = bootstrap or load_bootstrap_settings_as(AdminApiBootstrapSettings)
    resolved_runtime = runtime or ZhizhiAdminApiRuntime(resolved_bootstrap)
    app_ = create_base_http_app(
        create_lifespan(resolved_runtime),
        timezone_name=resolved_bootstrap.timezone,
        title="致知 Admin API",
        description="致知 management service",
        version="0.1.0",
    )
    from zhizhi_platform import should_enforce_strong_secrets

    explicit_fields: set[str] = getattr(resolved_bootstrap, "model_fields_set", set())
    if "admin_session_cookie_secure" in explicit_fields:
        cookie_secure = bool(getattr(resolved_bootstrap, "admin_session_cookie_secure", False))
    else:
        cookie_secure = bool(getattr(resolved_bootstrap, "admin_session_cookie_secure", False)) or (
            should_enforce_strong_secrets(resolved_bootstrap)
        )
    app_.state.admin_session_cookie_secure = cookie_secure
    attach = getattr(resolved_runtime, "attach_app_state", None)
    if callable(attach):
        attach(app_.state)
    app_.add_middleware(AdminNoStoreMiddleware)
    app_.add_middleware(AdminMutationAuditMiddleware)
    app_.add_middleware(
        HttpRequestBodyLimitMiddleware,
        body_limit_resolver=admin_request_body_limit,
    )
    app_.add_middleware(AdminPlatformConfigRefreshMiddleware)
    app_.add_middleware(
        UploadIngressMiddleware,
        request_selector=is_admin_upload_request,
    )
    app_.add_middleware(
        DownloadEgressMiddleware,
        request_selector=is_admin_download_request,
    )
    app_.include_router(agents_router)
    app_.include_router(auth_router)
    app_.include_router(bootstrap_router)
    app_.include_router(global_config_router)
    app_.include_router(runtime_monitor_router)
    app_.include_router(users_router)
    app_.include_router(git_repositories_router)
    app_.include_router(llm_router)
    app_.include_router(mcp_router)
    app_.include_router(data_sources_router)
    app_.include_router(organization_router)
    app_.include_router(prompts_router)
    app_.include_router(resource_access_router)
    app_.include_router(roles_router)
    app_.include_router(scopes_router)
    app_.include_router(scene_git_router)
    app_.include_router(scene_files_router)
    app_.include_router(scene_assets_router)
    app_.include_router(tenant_members_router)
    app_.include_router(skill_files_router)
    app_.include_router(skills_router)
    app_.include_router(variables_router)
    return app_


app = create_admin_app()
