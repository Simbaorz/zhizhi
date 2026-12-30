"""FastAPI transport for the embedded zhizhi Agent workbench."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal, cast

from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.types import ASGIApp, Receive, Scope, Send

from gewu_agent_runtime.domain import StoredAttachment
from gewu_agent_runtime.persistence import IdempotencyConflictError
from gewu_agent_runtime.runtime import (
    AskExpiredError,
    AskNotPendingError,
    ConcurrentRunError,
    PrincipalMismatchError,
    SafeExecutionError,
)
from gewu_core.config import BootstrapSettings, load_bootstrap_settings_as
from gewu_core.errors import ApplicationError, ApplicationErrorKind
from gewu_core.http import (
    DownloadEgressMiddleware,
    HttpRequestBodyLimitMiddleware,
    UploadIngressMiddleware,
)
from gewu_core.http.downloads import BoundedMediaResponse
from gewu_core.http.request_limits import buffered_limited_upload_file
from zhizhi import (
    AgentContext,
    AgentTurnCommand,
    AgentUploadAttachmentCommand,
    AgentWorkbenchService,
    AskAnswerCommand,
    ConversationPatchCommand,
    SlashCatalog,
    TurnFeedbackCommand,
)
from zhizhi_web_api.error_messages import localized_error_message, localized_message_page
from zhizhi_web_api.run_streams import (
    InMemoryRunEventStreamStore,
    TurnStreamManager,
    normalize_stream_cursor,
)
from zhizhi_web_api.runtime import ZhizhiApiRuntime
from zhizhi_web_api.settings import WebApiBootstrapSettings
from zhizhi_web_api.streaming import (
    PlatformHeartbeatProvider,
    resolve_heartbeat_interval,
    resolve_turn_stream_manager,
    resume_stream_response,
    stream_response,
)


class InterruptResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    interrupted: bool


class ChatAttachmentResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    attachment_id: str
    conversation_id: str
    original_name: str
    mime_type: str
    size_bytes: int


logger = logging.getLogger(__name__)


def create_app(
    *,
    service: AgentWorkbenchService | None = None,
    catalog: SlashCatalog | None = None,
    runtime: ZhizhiApiRuntime | None = None,
    bootstrap: BootstrapSettings | None = None,
    turn_stream_manager: TurnStreamManager | None = None,
    heartbeat_provider: PlatformHeartbeatProvider | None = None,
) -> FastAPI:
    resolved_bootstrap = bootstrap or load_bootstrap_settings_as(WebApiBootstrapSettings)
    resolved_runtime = runtime
    if resolved_runtime is None and (service is None or catalog is None):
        resolved_runtime = ZhizhiApiRuntime(resolved_bootstrap)
    fallback_stream_manager = (
        turn_stream_manager
        if turn_stream_manager is not None
        else (
            TurnStreamManager(InMemoryRunEventStreamStore())
            if resolved_runtime is None or service is not None
            else None
        )
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if resolved_runtime is not None:
            await resolved_runtime.startup()
        if fallback_stream_manager is not None:
            fallback_stream_manager.reopen()
        try:
            yield
        finally:
            if fallback_stream_manager is not None:
                await fallback_stream_manager.shutdown()
            if resolved_runtime is not None:
                await resolved_runtime.shutdown()

    app_ = FastAPI(
        title="致知 Web API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app_.state.workbench_service = service
    app_.state.slash_catalog = catalog
    app_.state.runtime = resolved_runtime
    app_.state.turn_stream_manager = fallback_stream_manager
    app_.state.heartbeat_provider = heartbeat_provider
    attach = getattr(resolved_runtime, "attach_app_state", None)
    if callable(attach):
        attach(app_.state)
    app_.add_middleware(
        HttpRequestBodyLimitMiddleware,
        body_limit_resolver=_agent_request_body_limit,
    )
    app_.add_middleware(_WorkbenchPlatformConfigRefreshMiddleware)
    app_.add_middleware(
        UploadIngressMiddleware,
        request_selector=_is_attachment_upload,
    )
    app_.add_middleware(
        DownloadEgressMiddleware,
        request_selector=_is_attachment_download,
    )

    @app_.exception_handler(ApplicationError)
    async def application_error(_: Request, exc: ApplicationError) -> JSONResponse:
        return JSONResponse(
            status_code=_application_status(exc.kind),
            content={"code": exc.kind.value, "detail": exc.detail},
        )

    @app_.exception_handler(PrincipalMismatchError)
    async def owner_error(_: Request, __: PrincipalMismatchError) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={"code": "conversation_owner_mismatch", "detail": "Forbidden."},
        )

    @app_.exception_handler(ConcurrentRunError)
    async def concurrent_error(_: Request, __: ConcurrentRunError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"code": "conversation_busy", "detail": "A turn is already running."},
        )

    @app_.exception_handler(IdempotencyConflictError)
    async def idempotency_error(_: Request, __: IdempotencyConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"code": "idempotency_conflict", "detail": "request_id was reused."},
        )

    @app_.exception_handler(AskNotPendingError)
    @app_.exception_handler(AskExpiredError)
    async def ask_error(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"code": "ask_not_pending", "detail": "No resumable ask_user request."},
        )

    @app_.exception_handler(SafeExecutionError)
    async def safe_execution_error(_: Request, exc: SafeExecutionError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "code": exc.code,
                "detail": localized_error_message(exc.code, exc.message),
            },
        )

    @app_.middleware("http")
    async def verify_service_auth(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        runtime_settings = getattr(resolved_runtime, "settings", None)
        agent_settings = getattr(runtime_settings, "agent", None)
        token_secret = getattr(agent_settings, "service_auth_token", None)
        configured = (
            token_secret.get_secret_value().strip()
            if token_secret is not None and hasattr(token_secret, "get_secret_value")
            else str(token_secret or "").strip()
        )
        from starlette.routing import get_route_path

        scope_path = get_route_path(request.scope) or str(request.scope.get("path") or "")
        if configured and (scope_path == "/api/agent" or scope_path.startswith("/api/agent/")):
            provided = request.headers.get("x-zhizhi-service-token", "")
            if not provided or not hmac.compare_digest(
                provided.encode("utf-8"), configured.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=401,
                    content={"code": "unauthorized", "detail": "Invalid service token."},
                )
        return await call_next(request)

    @app_.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app_.get("/readyz")
    async def ready() -> dict[str, str]:
        if resolved_runtime is not None and not resolved_runtime.ready:
            raise HTTPException(status_code=503, detail="process_not_ready")
        return {"status": "ready"}

    @app_.post("/api/agent/chat/stream")
    async def stream_chat(
        command: AgentTurnCommand,
        heartbeat_interval: Annotated[float, Depends(resolve_heartbeat_interval)],
        stream_manager: Annotated[TurnStreamManager, Depends(resolve_turn_stream_manager)],
    ) -> StreamingResponse:
        stream_manager.check_subscriber_capacity()
        service_ = _service(app_)
        session = await service_.start_turn(command)
        take_handle = getattr(service_, "take_title_handle", None)
        title_handle = take_handle(session.run_id) if callable(take_handle) else None
        release_handle = getattr(service_, "release_title_handle", None)
        release_cb = release_handle if callable(release_handle) else None
        try:
            return await stream_response(
                session,
                command.request_id,
                stream_manager=stream_manager,
                title_handle=title_handle,
                release_title_handle=release_cb,
                check_run_state=_make_run_state_checker(service_, command, session.run_id),
                heartbeat_interval_seconds=heartbeat_interval,
            )
        except BaseException:
            if (
                title_handle is not None
                and release_cb is not None
                and not title_handle.is_pending()
            ):
                release_cb(title_handle)
            raise

    @app_.get("/api/agent/chat/stream/resume")
    async def resume_stream(
        context: Annotated[AgentContext, Depends(agent_context)],
        heartbeat_interval: Annotated[float, Depends(resolve_heartbeat_interval)],
        stream_manager: Annotated[TurnStreamManager, Depends(resolve_turn_stream_manager)],
        run_id: Annotated[str, Query(max_length=64)] = "",
        after_id: Annotated[str, Query(max_length=64)] = "",
        cursor: Annotated[str, Query(max_length=64)] = "",
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", max_length=64)] = None,
    ) -> StreamingResponse:
        if not context.conversation_scoped:
            raise HTTPException(422, "conversation_id is required.")
        raw_cursor = after_id.strip() or cursor.strip() or (last_event_id or "").strip()
        try:
            normalized_cursor = normalize_stream_cursor(raw_cursor)
        except ValueError as exc:
            raise HTTPException(422, "Invalid after_id, cursor, or Last-Event-ID.") from exc
        service_ = _service(app_)
        target = await service_.resolve_stream_target(context, run_id=run_id)

        async def _check_run_state() -> str | None:
            refreshed = await service_.resolve_stream_target(context, run_id=target.run_id)
            return refreshed.run_state

        return resume_stream_response(
            stream_manager=stream_manager,
            run_id=target.run_id,
            request_id=target.request_id,
            conversation_id=target.conversation_id,
            after_id=normalized_cursor,
            initial_run_state=target.run_state,
            check_run_state=_check_run_state,
            heartbeat_interval_seconds=heartbeat_interval,
        )

    @app_.post("/api/agent/chat/ask-answer")
    async def answer_ask(
        command: AskAnswerCommand,
        heartbeat_interval: Annotated[float, Depends(resolve_heartbeat_interval)],
        stream_manager: Annotated[TurnStreamManager, Depends(resolve_turn_stream_manager)],
    ) -> StreamingResponse:
        stream_manager.check_subscriber_capacity()
        service_ = _service(app_)
        session = await service_.resume_ask(command)

        async def _can_reset_ask() -> bool:
            state = await service_.state(command)
            pending = state.pending_ask
            return (
                state.run_id == session.run_id
                and state.run_state == "waiting_input"
                and isinstance(pending, dict)
                and str(pending.get("ask_id") or "") == command.ask_id
            )

        return await stream_response(
            session,
            command.request_id,
            stream_manager=stream_manager,
            reset_existing=True,
            can_reset=_can_reset_ask,
            check_run_state=_make_run_state_checker(service_, command, session.run_id),
            heartbeat_interval_seconds=heartbeat_interval,
        )

    @app_.get("/api/agent/capabilities")
    async def capabilities(
        context: Annotated[AgentContext, Depends(agent_context)],
    ) -> object:
        return await _service(app_).capabilities(context)

    @app_.get("/api/agent/agents")
    async def list_agents(
        context: Annotated[AgentContext, Depends(agent_context)],
    ) -> object:
        return await _service(app_).list_agents(context)

    @app_.get("/api/agent/conversations")
    async def list_conversations(
        context: Annotated[AgentContext, Depends(agent_context)],
        include_archived: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> object:
        return await _service(app_).list_conversations(
            context,
            include_archived=include_archived,
            limit=limit,
        )

    @app_.patch("/api/agent/conversations/{conversation_id}")
    async def patch_conversation(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        command: Annotated[ConversationPatchCommand, Body()],
    ) -> object:
        cleaned_id = conversation_id.strip()
        if not cleaned_id:
            raise HTTPException(status_code=422, detail="conversation_id must not be blank")
        return await _service(app_).patch_conversation(
            command.model_copy(
                update={"conversation_id": cleaned_id, "conversation_scoped": True}
            )
        )

    @app_.get(
        "/api/agent/conversations/{conversation_id}/subagents/{child_conversation_id}/messages"
    )
    async def subagent_messages(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        child_conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        context: Annotated[AgentContext, Depends(agent_context)],
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> object:
        page = await _service(app_).list_subagent_messages(
            _path_context(context, conversation_id),
            child_conversation_id,
            limit=limit,
        )
        return localized_message_page(page)

    @app_.get("/api/agent/feedback/options")
    async def feedback_options() -> object:
        return await _service(app_).feedback_options()

    @app_.post("/api/agent/conversations/{conversation_id}/feedback")
    async def submit_feedback(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        command: Annotated[TurnFeedbackCommand, Body()],
    ) -> object:
        cleaned_id = conversation_id.strip()
        if not cleaned_id:
            raise HTTPException(status_code=422, detail="conversation_id must not be blank")
        return await _service(app_).submit_feedback(
            command.model_copy(
                update={"conversation_id": cleaned_id, "conversation_scoped": True}
            )
        )

    @app_.post(
        "/api/agent/chat/attachments",
        response_model=ChatAttachmentResponse,
    )
    async def upload_attachment(
        request: Request,
        conversation_id: Annotated[str, Form(min_length=1, max_length=255)],
        tenant_code: Annotated[str, Form(min_length=1, max_length=64)],
        principal_id: Annotated[str, Form(min_length=1, max_length=128)],
        principal_type: Annotated[Literal["user", "service"], Form()],
        request_id: Annotated[str, Form(min_length=1, max_length=64)],
        file: Annotated[UploadFile, File()],
        active_organization_unit_id: Annotated[str, Form(max_length=64)] = "",
        agent_key: Annotated[str, Form(max_length=64)] = "",
    ) -> ChatAttachmentResponse:
        service_ = _service(app_)
        try:
            AgentContext(
                conversation_id=conversation_id,
                tenant_code=tenant_code,
                active_organization_unit_id=active_organization_unit_id,
                principal_id=principal_id,
                principal_type=principal_type,
                agent_key=agent_key,
            )
            if not request_id.strip():
                raise ValueError("request_id must not be blank.")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        async with buffered_limited_upload_file(
            request,
            file,
            service_.max_image_bytes,
        ) as data:
            try:
                command = AgentUploadAttachmentCommand(
                    conversation_id=conversation_id,
                    tenant_code=tenant_code,
                    active_organization_unit_id=active_organization_unit_id,
                    principal_id=principal_id,
                    principal_type=principal_type,
                    agent_key=agent_key,
                    request_id=request_id,
                    data=data,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            attachment = await service_.upload_attachment(command)
        return _attachment_response(attachment)

    @app_.get(
        "/api/agent/chat/attachments/{attachment_id}",
        response_class=Response,
        responses={
            200: {
                "content": {
                    "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                    "image/png": {"schema": {"type": "string", "format": "binary"}},
                }
            }
        },
    )
    async def download_attachment(
        attachment_id: Annotated[str, Path(min_length=1, max_length=64)],
        conversation_id: Annotated[str, Query(min_length=1, max_length=255)],
        context: Annotated[AgentContext, Depends(agent_context)],
    ) -> Response:
        service_ = _service(app_)
        attachment = await service_.resolve_attachment(
            _path_context(context, conversation_id),
            attachment_id,
        )
        return BoundedMediaResponse(
            loader=lambda: service_.read_attachment_data(attachment),
            reservation_size_bytes=service_.max_image_bytes,
            media_type=attachment.mime_type,
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app_.get("/api/agent/skills")
    async def skills(context: Annotated[AgentContext, Depends(agent_context)]) -> object:
        return {"items": await _catalog(app_).list_skills(context)}

    @app_.get("/api/agent/scenes")
    async def scenes(context: Annotated[AgentContext, Depends(agent_context)]) -> object:
        return {"items": await _catalog(app_).list_scenes(context)}

    @app_.get("/api/agent/conversations/{conversation_id}/messages")
    async def messages(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        context: Annotated[AgentContext, Depends(agent_context)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        before_sequence: Annotated[int | None, Query(ge=1)] = None,
    ) -> object:
        page = await _service(app_).list_messages(
            _path_context(context, conversation_id),
            limit=limit,
            before_sequence=before_sequence,
        )
        return localized_message_page(page)

    @app_.get("/api/agent/conversations/{conversation_id}/pending-ask")
    async def pending_ask(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        context: Annotated[AgentContext, Depends(agent_context)],
    ) -> object:
        return await _service(app_).state(_path_context(context, conversation_id))

    @app_.post("/api/agent/conversations/{conversation_id}/interrupt")
    async def interrupt(
        conversation_id: Annotated[str, Path(min_length=1, max_length=255)],
        context: Annotated[AgentContext, Body()],
    ) -> InterruptResult:
        interrupted = await _service(app_).interrupt(_path_context(context, conversation_id))
        return InterruptResult(interrupted=interrupted)

    return app_


def _service(app_: FastAPI) -> AgentWorkbenchService:
    service = app_.state.workbench_service
    if service is None and app_.state.runtime is not None:
        service = app_.state.runtime.service
    if service is None:
        raise HTTPException(status_code=503, detail="workbench_service_not_ready")
    return cast(AgentWorkbenchService, service)


def _catalog(app_: FastAPI) -> SlashCatalog:
    catalog = app_.state.slash_catalog
    if catalog is None and app_.state.runtime is not None:
        catalog = app_.state.runtime.catalog
    if catalog is None:
        raise HTTPException(status_code=503, detail="slash_catalog_not_ready")
    return cast(SlashCatalog, catalog)


def agent_context(
    request: Request,
    tenant_code: Annotated[str, Query(min_length=1, max_length=64)],
    principal_id: Annotated[str, Query(min_length=1, max_length=128)],
    principal_type: Annotated[str, Query(min_length=1, max_length=32)],
    active_organization_unit_id: Annotated[str, Query(max_length=64)] = "",
    agent_key: Annotated[str, Query(max_length=64)] = "",
    user_name: Annotated[str, Query(max_length=128)] = "",
) -> AgentContext:
    path_conversation_id = str(request.path_params.get("conversation_id") or "").strip()
    query_conversation_id = str(request.query_params.get("conversation_id") or "").strip()
    if len(query_conversation_id) > 255:
        raise HTTPException(status_code=422, detail="conversation_id is too long")
    has_explicit_conversation = bool(path_conversation_id or query_conversation_id)
    resolved_conversation_id = path_conversation_id or query_conversation_id or "catalog"
    try:
        return AgentContext(
            conversation_id=resolved_conversation_id,
            conversation_scoped=has_explicit_conversation,
            tenant_code=tenant_code,
            active_organization_unit_id=active_organization_unit_id,
            principal_id=principal_id,
            principal_type=principal_type,
            agent_key=agent_key,
            user_name=user_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _path_context(context: AgentContext, conversation_id: str) -> AgentContext:
    cleaned = conversation_id.strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="conversation_id must not be blank")
    return context.model_copy(update={"conversation_id": cleaned, "conversation_scoped": True})


def _attachment_response(attachment: StoredAttachment) -> ChatAttachmentResponse:
    return ChatAttachmentResponse(
        attachment_id=attachment.attachment_id,
        conversation_id=attachment.conversation_id,
        original_name=attachment.original_name,
        mime_type=attachment.mime_type,
        size_bytes=attachment.size_bytes,
    )


def _agent_request_body_limit(scope: Scope) -> int | None:
    path = str(scope.get("path") or "").rstrip("/")
    if path == "/api/agent/chat/attachments":
        return _media_max_image_bytes(scope) + 64 * 1024
    if path.startswith("/api/agent/"):
        return 256 * 1024
    return None


def _is_attachment_upload(scope: Scope) -> bool:
    return (
        scope["type"] == "http"
        and str(scope.get("method") or "").upper() == "POST"
        and str(scope.get("path") or "").rstrip("/") == "/api/agent/chat/attachments"
    )


def _is_attachment_download(scope: Scope) -> bool:
    return (
        scope["type"] == "http"
        and str(scope.get("method") or "").upper() in {"GET", "HEAD"}
        and str(scope.get("path") or "").startswith("/api/agent/chat/attachments/")
    )


class _WorkbenchPlatformConfigRefreshMiddleware:
    """Refresh cached platform config before upload size checks on attachment routes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if _is_attachment_upload(scope):
            state = getattr(scope.get("app"), "state", None)
            runtime = getattr(state, "runtime", None)
            provider = getattr(runtime, "platform_config_provider", None)
            if provider is not None:
                await provider.get()
        await self.app(scope, receive, send)


def _media_max_image_bytes(scope: Scope) -> int:
    state = getattr(scope.get("app"), "state", None)
    service = getattr(state, "workbench_service", None)
    if service is not None:
        value = getattr(service, "max_image_bytes", None)
        if isinstance(value, int):
            return value
    runtime = getattr(state, "runtime", None)
    provider = getattr(runtime, "platform_config_provider", None)
    if provider is not None:
        cached = provider.cached()
        value = getattr(getattr(cached, "media_workspace", None), "max_image_bytes", None)
        if isinstance(value, int):
            return value
    runtime_service = getattr(runtime, "service", None)
    if runtime_service is not None:
        value = getattr(runtime_service, "max_image_bytes", None)
        if isinstance(value, int):
            return value
    media = getattr(getattr(runtime, "settings", None), "media", None)
    value = getattr(media, "max_image_bytes", None)
    return value if isinstance(value, int) else 5 * 1024 * 1024


app = create_app()


def _application_status(kind: ApplicationErrorKind) -> int:
    return {
        ApplicationErrorKind.UNAUTHENTICATED: 401,
        ApplicationErrorKind.FORBIDDEN: 403,
        ApplicationErrorKind.NOT_FOUND: 404,
        ApplicationErrorKind.CONFLICT: 409,
        ApplicationErrorKind.PAYLOAD_TOO_LARGE: 413,
        ApplicationErrorKind.INTERNAL: 500,
        ApplicationErrorKind.UNAVAILABLE: 503,
        ApplicationErrorKind.TIMEOUT: 504,
    }.get(kind, 422)


def _make_run_state_checker(
    service: AgentWorkbenchService,
    context: AgentContext,
    run_id: str,
) -> Callable[[], Awaitable[str | None]] | None:
    resolve_target = getattr(service, "resolve_stream_target", None)
    if not callable(resolve_target):
        return None

    async def _check() -> str | None:
        refreshed = await resolve_target(context, run_id=run_id)
        return str(refreshed.run_state)

    return _check
