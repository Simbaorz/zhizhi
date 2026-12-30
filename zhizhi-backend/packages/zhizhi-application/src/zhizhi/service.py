"""致知 Web API use cases built on the Gewu Agent Runtime."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from gewu_agent_runtime import (
    AgentRun,
    AgentRuntime,
    AskAnswer,
    AttachmentRef,
    Conversation,
    ConversationMessage,
    PrincipalRef,
    RuntimeConversationSnapshot,
    RunTimingSummary,
    TurnSession,
)
from gewu_agent_runtime.domain import ConversationStatus, MessageKind, StoredAttachment
from gewu_agent_runtime.persistence import ConcurrentWriteError, RuntimeStore
from gewu_core.blocking import run_cpu_task
from gewu_core.errors import (
    ApplicationError,
    ApplicationErrorKind,
    CommitOutcomeUnknownError,
)
from gewu_core.ids import new_id
from zhizhi.contracts import (
    AgentContext,
    AgentTurnCommand,
    AgentUploadAttachmentCommand,
    AskAnswerCommand,
    AvailableAgentsResponse,
    ConversationListResponse,
    ConversationPatchCommand,
    ConversationSummaryView,
    TurnFeedbackCommand,
)
from zhizhi.provider import ZhizhiRuntimeProvider
from zhizhi.title_generation import (
    AUTO_TITLE_METADATA_KEY,
    AutoTitleState,
    ConversationTitleCoordinator,
    TurnTitleHandle,
    parse_auto_title_state,
)
from zhizhi_platform.chat_media import (
    ACCEPTED_IMAGE_MIME_TYPES,
    ZhizhiChatMediaStore,
    build_chat_media_resource_key,
    detect_image_upload_mime_type,
    image_extension_for_mime,
)
from zhizhi_platform.platform_config import PlatformConfigProvider
from zhizhi_platform.turn_feedback import (
    TurnFeedbackOptions,
    TurnFeedbackRecord,
    TurnFeedbackStore,
    TurnFeedbackWrite,
)

logger = logging.getLogger(__name__)


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return normalized.isoformat()


class RunTimingView(BaseModel):
    """Per-run execution timing summary returned with message history."""

    model_config = ConfigDict(frozen=True)

    status: str
    duration_ms: int | None = Field(default=None, ge=0)
    approximate: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    timing: RunTimingSummary | None = None


def resolve_run_duration_ms(run: AgentRun) -> tuple[int | None, bool]:
    """Return exact persisted duration_ms or legacy timestamp approximation."""

    if run.duration_ms is not None:
        return run.duration_ms, False
    if run.timing_summary is not None:
        return run.timing_summary.duration_ms, False
    if run.started_at is not None and run.finished_at is not None:
        start = (
            run.started_at.replace(tzinfo=UTC)
            if run.started_at.tzinfo is None
            else run.started_at.astimezone(UTC)
        )
        end = (
            run.finished_at.replace(tzinfo=UTC)
            if run.finished_at.tzinfo is None
            else run.finished_at.astimezone(UTC)
        )
        return max(0, round((end - start).total_seconds() * 1000)), True
    return None, False


def resolve_run_timing(run: AgentRun) -> RunTimingView:
    """Project one AgentRun into a stable timing summary for workbench clients."""

    duration_ms, approximate = resolve_run_duration_ms(run)
    return RunTimingView(
        status=run.status.value,
        duration_ms=duration_ms,
        approximate=approximate,
        started_at=_iso_utc(run.started_at),
        finished_at=_iso_utc(run.finished_at),
        timing=run.timing_summary,
    )


class MessagePage(BaseModel):
    """Newest-first page navigation with messages ordered for display."""

    model_config = ConfigDict(frozen=True)

    conversation_id: str
    messages: tuple[ConversationMessage, ...] = ()
    has_more: bool = False
    next_before_sequence: int | None = Field(default=None, ge=1)
    run_state: str | None = None
    pending_ask: dict[str, object] | None = None
    agent_key: str = ""
    agent_name: str = ""
    feedback_by_run: dict[str, dict[str, Any]] = Field(default_factory=dict)
    run_timings: dict[str, RunTimingView] = Field(default_factory=dict)


class SubagentMessagePage(MessagePage):
    """Subagent child conversation messages with run execution timing."""

    duration_ms: int | None = Field(default=None, ge=0)
    approximate: bool = False
    timing: RunTimingSummary | None = None


class ConversationStateView(BaseModel):
    """Minimal workbench state restored after the host page refreshes."""

    model_config = ConfigDict(frozen=True)

    conversation_id: str
    run_state: str | None = None
    run_id: str | None = None
    pending_ask: dict[str, object] | None = None
    title: str = ""
    title_source: str = ""


class WorkbenchStreamTarget(BaseModel):
    """Authorized target run resolved for resuming a workbench SSE stream."""

    model_config = ConfigDict(frozen=True)

    conversation_id: str
    run_id: str
    request_id: str = ""
    run_state: str


class WorkbenchCapabilities(BaseModel):
    """Input capabilities and limits exposed to the external Agent workbench."""

    model_config = ConfigDict(frozen=True)

    support_vision: bool
    max_image_bytes: int = Field(ge=1)
    max_images_per_message: int = Field(ge=1)
    accepted_mime_types: tuple[str, ...] = ACCEPTED_IMAGE_MIME_TYPES


class AgentWorkbenchService:
    """Expose conversation, multi-agent, subagent, and feedback operations for the workbench."""

    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        store: RuntimeStore,
        provider: ZhizhiRuntimeProvider,
        media: ZhizhiChatMediaStore | None = None,
        feedback_store: TurnFeedbackStore | None = None,
        title_coordinator: ConversationTitleCoordinator | None = None,
        max_image_bytes: int = 5 * 1024 * 1024,
        max_images_per_message: int = 4,
        platform_config: PlatformConfigProvider | None = None,
    ) -> None:
        self._runtime = runtime
        self._store = store
        self._provider = provider
        self._media = media
        self._feedback_store = feedback_store
        self._title_coordinator = title_coordinator
        self._max_image_bytes = max_image_bytes
        self._max_images_per_message = max_images_per_message
        self._platform_config = platform_config

    @property
    def max_image_bytes(self) -> int:
        if self._platform_config is not None:
            return self._platform_config.cached().media_workspace.max_image_bytes
        return self._max_image_bytes

    async def _current_media_limits(self) -> tuple[int, int]:
        if self._platform_config is not None:
            media = (await self._platform_config.get()).media_workspace
            return media.max_image_bytes, media.max_images_per_message
        return self._max_image_bytes, self._max_images_per_message

    def take_title_handle(self, run_id: str) -> TurnTitleHandle | None:
        if self._title_coordinator is None:
            return None
        return self._title_coordinator.take_handle(run_id)

    def release_title_handle(self, handle: TurnTitleHandle | None) -> None:
        if self._title_coordinator is None or handle is None:
            return
        self._title_coordinator.release_handle(handle)

    async def capabilities(self, context: AgentContext) -> WorkbenchCapabilities:
        await self._provider.resolve_scope(context)
        bound_main_agent_id = ""
        if context.conversation_scoped and context.conversation_id:
            principal = self._provider.principal_for(context.principal_id, context.principal_type)
            existing = await self._store.get_conversation(self._conversation_id(context))
            if (
                existing is not None
                and existing.owner == principal
                and isinstance(existing.metadata, dict)
            ):
                _require_org_match(existing, context)
                zhizhi_meta = existing.metadata.get("zhizhi")
                if isinstance(zhizhi_meta, dict):
                    bound_main_agent_id = str(zhizhi_meta.get("main_agent_id") or "")
        max_image_bytes, max_images_per_message = await self._current_media_limits()
        return WorkbenchCapabilities(
            support_vision=await self._provider.supports_vision(
                context, main_agent_id=bound_main_agent_id
            ),
            max_image_bytes=max_image_bytes,
            max_images_per_message=max_images_per_message,
        )

    async def list_agents(self, context: AgentContext) -> AvailableAgentsResponse:
        return await self._provider.list_agents(context)

    async def list_conversations(
        self,
        context: AgentContext,
        *,
        include_archived: bool = False,
        limit: int = 30,
    ) -> ConversationListResponse:
        scope = await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        fetch_limit = min(max(limit * 4, 50), 200)
        items: list[ConversationSummaryView] = []
        before_updated_at = None
        before_conversation_id = ""
        for _ in range(5):
            if before_updated_at is None:
                page = await self._store.list_conversations(
                    principal,
                    include_archived=include_archived,
                    limit=fetch_limit,
                )
            else:
                try:
                    page = await self._store.list_conversations(
                        principal,
                        include_archived=include_archived,
                        before_updated_at=before_updated_at,
                        before_conversation_id=before_conversation_id,
                        limit=fetch_limit,
                    )
                except TypeError:
                    break
            if not page.items:
                break
            for conv in page.items:
                if conv.parent_conversation_id:
                    continue
                zhizhi_meta = (
                    conv.metadata.get("zhizhi") if isinstance(conv.metadata, dict) else None
                )
                if not isinstance(zhizhi_meta, dict):
                    continue
                conv_tenant = str(zhizhi_meta.get("tenant_code") or "")
                if (
                    not conv_tenant
                    or conv_tenant.strip().casefold() != scope.tenant_code.strip().casefold()
                ):
                    continue
                if "active_organization_unit_id" not in zhizhi_meta:
                    continue
                conv_org = str(zhizhi_meta.get("active_organization_unit_id") or "")
                if conv_org != context.active_organization_unit_id:
                    continue
                external_id = str(zhizhi_meta.get("conversation_id") or conv.conversation_id)
                agent_key = str(zhizhi_meta.get("agent_key") or "")
                agent_name = str(zhizhi_meta.get("agent_name") or "")
                items.append(
                    ConversationSummaryView(
                        conversation_id=external_id,
                        title=conv.title or external_id,
                        agent_key=agent_key,
                        agent_name=agent_name,
                        archived=conv.status is ConversationStatus.ARCHIVED,
                        updated_at=conv.updated_at,
                        created_at=conv.created_at,
                    )
                )
                if len(items) >= limit:
                    break
            if len(items) >= limit or len(page.items) < fetch_limit:
                break
            last_conv = page.items[-1]
            before_updated_at = last_conv.updated_at
            before_conversation_id = last_conv.conversation_id
        return ConversationListResponse(items=tuple(items))

    async def patch_conversation(
        self, command: ConversationPatchCommand
    ) -> ConversationSummaryView:
        await self._provider.resolve_scope(command)
        principal = self._provider.principal_for(command.principal_id, command.principal_type)
        conversation_id = self._conversation_id(command)
        existing = await self._store.get_conversation(conversation_id)
        if existing is None or existing.owner != principal:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
        _require_org_match(existing, command)

        new_title: str | None = None
        if command.title is not None:
            cleaned = command.title.strip()
            if not cleaned:
                raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "会话标题不能为空。")
            new_title = cleaned

        new_status: ConversationStatus | None = None
        if command.archived is not None:
            new_status = (
                ConversationStatus.ARCHIVED if command.archived else ConversationStatus.ACTIVE
            )

        async def _apply_patch() -> Conversation | None:
            if new_title is not None:
                if self._title_coordinator is not None:
                    self._title_coordinator.cancel(conversation_id)
                manual_state = AutoTitleState(source="manual", attempts=0)
                await self._store.compare_and_patch_conversation_metadata(
                    conversation_id,
                    expected_values={},
                    set_values={AUTO_TITLE_METADATA_KEY: manual_state.to_metadata()},
                )
            return await self._store.update_conversation(
                conversation_id,
                title=new_title,
                status=new_status,
            )

        if self._title_coordinator is not None and new_title is not None:
            async with self._title_coordinator.lock_for(conversation_id):
                updated = await _apply_patch()
        else:
            updated = await _apply_patch()
        if updated is None:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在。")
        zhizhi_meta = updated.metadata.get("zhizhi") if isinstance(updated.metadata, dict) else {}
        return ConversationSummaryView(
            conversation_id=command.conversation_id,
            title=updated.title or command.conversation_id,
            agent_key=(
                str(zhizhi_meta.get("agent_key") or "") if isinstance(zhizhi_meta, dict) else ""
            ),
            agent_name=(
                str(zhizhi_meta.get("agent_name") or "") if isinstance(zhizhi_meta, dict) else ""
            ),
            archived=updated.status is ConversationStatus.ARCHIVED,
            updated_at=updated.updated_at,
            created_at=updated.created_at,
        )

    async def start_turn(self, command: AgentTurnCommand) -> TurnSession:
        principal = self._provider.principal_for(command.principal_id, command.principal_type)
        scope = await self._provider.resolve_scope(command)
        conversation_id = self._conversation_id(command)
        existing_before = await self._store.get_conversation(conversation_id)
        if existing_before is not None:
            if existing_before.owner != principal:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "Conversation is owned by a different principal.",
                )
            _require_org_match(existing_before, command)
            if existing_before.status is ConversationStatus.ARCHIVED:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "Archived conversations cannot accept new messages.",
                )
        existing_meta = (
            existing_before.metadata.get("zhizhi")
            if existing_before is not None and isinstance(existing_before.metadata, dict)
            else {}
        )
        bound_main_agent_id = (
            str(existing_meta.get("main_agent_id") or "")
            if isinstance(existing_meta, dict)
            else ""
        )
        attachments = await self._resolve_turn_attachments(command, principal)
        if attachments and not await self._provider.supports_vision(
            command, main_agent_id=bound_main_agent_id
        ):
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "The effective model does not support image input.",
            )
        record = await self._provider.resolve_agent_record(
            scope,
            agent_key=command.agent_key,
            main_agent_id=bound_main_agent_id,
        )
        if record is None:
            capabilities_obj = getattr(self._provider, "_capabilities", None)
            snapshot_source = getattr(capabilities_obj, "_agent_snapshots", None)
            if snapshot_source is not None:
                from zhizhi_platform.agents.snapshot import current_agent_snapshot

                snapshot = current_agent_snapshot(snapshot_source)
                if snapshot is not None and any(
                    item.tenant_id == scope.tenant_id
                    for item in getattr(snapshot, "records", ())
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.FORBIDDEN,
                        "当前组织没有可用的智能体授权。",
                    )
        if record is not None and command.slash_target is not None:
            main_def = record.main_definition()
            allowed_tools = main_def.effective_builtin_tools(is_subagent=False)
            if command.slash_target.kind == "skill" and "skill" not in allowed_tools:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前智能体未启用技能工具。",
                )
            if command.slash_target.kind == "scene" and not (
                {"list", "read", "glob", "grep"} & allowed_tools
            ):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前智能体未启用工作区工具。",
                )
            if command.slash_target.kind == "subagent":
                enabled_subagent_keys = {
                    child.agent_key
                    for child in record.subagent_definitions()
                    if child.enabled
                }
                if (
                    "delegate_agent" not in allowed_tools
                    or record.config.max_delegations <= 0
                    or command.slash_target.asset_key not in enabled_subagent_keys
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.INVALID_INPUT,
                        "所选子智能体不可用或当前智能体未启用子智能体委托。",
                    )
        prepared = await self._provider.prepare_turn(
            principal,
            command,
            attachments,
            bound_main_agent_id=bound_main_agent_id,
        )
        existing = await self._ensure_conversation(
            command,
            principal,
            scope=scope,
            initial_agent=record,
        )
        zhizhi_meta = existing.metadata.get("zhizhi") if isinstance(existing.metadata, dict) else {}
        session = await self._runtime.start_prepared_turn(prepared)

        # Persist main_agent binding if the conversation pre-existed without one
        if (
            record is not None
            and not bound_main_agent_id
            and isinstance(zhizhi_meta, dict)
            and not zhizhi_meta.get("main_agent_id")
        ):
            updated_meta = {
                **zhizhi_meta,
                "main_agent_id": record.id,
                "agent_key": record.agent_key,
                "agent_name": record.name,
            }
            await self._store.compare_and_patch_conversation_metadata(
                session.conversation_id,
                expected_values={"zhizhi": zhizhi_meta},
                set_values={"zhizhi": updated_meta},
            )

        if (
            self._title_coordinator is not None
            and record is not None
            and record.config.main.auto_title_enabled
        ):
            latest_conv = await self._store.get_conversation(session.conversation_id)
            effective_conv = latest_conv or existing
            title_state = parse_auto_title_state(effective_conv.metadata)
            had_default = (not effective_conv.title) or effective_conv.title == command.conversation_id
            if self._title_coordinator.should_attempt(title_state, had_empty_title=had_default):
                effective_state = title_state or AutoTitleState(source="derived", attempts=0)
                if title_state is None:
                    claimed = await self._store.compare_and_patch_conversation_metadata(
                        session.conversation_id,
                        expected_values={AUTO_TITLE_METADATA_KEY: None},
                        set_values={AUTO_TITLE_METADATA_KEY: effective_state.to_metadata()},
                    )
                    if claimed is None:
                        title_model = None
                    else:
                        title_model = await self._provider.resolve_title_model(scope, record)
                else:
                    title_model = await self._provider.resolve_title_model(scope, record)
                if title_model is not None:
                    await self._title_coordinator.prepare_for_turn(
                        conversation_id=session.conversation_id,
                        run_id=session.run_id,
                        state=effective_state,
                        model=title_model,
                        user_content=command.content,
                        has_attachments=bool(attachments),
                        slash_target_name=(
                            command.slash_target.name if command.slash_target else ""
                        ),
                    )
        return session

    async def upload_attachment(
        self,
        command: AgentUploadAttachmentCommand,
    ) -> StoredAttachment:
        media = self._require_media()
        principal = self._provider.principal_for(command.principal_id, command.principal_type)
        scope = await self._provider.resolve_scope(command)
        conversation_id = self._conversation_id(command)
        existing_before = await self._store.get_conversation(conversation_id)
        if existing_before is not None:
            if existing_before.owner != principal:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "Conversation is owned by a different principal.",
                )
            _require_org_match(existing_before, command)
            if existing_before.status is ConversationStatus.ARCHIVED:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "Archived conversations cannot accept new attachments.",
                )
        zhizhi_meta = (
            existing_before.metadata.get("zhizhi")
            if existing_before is not None and isinstance(existing_before.metadata, dict)
            else {}
        )
        bound_main_agent_id = (
            str(zhizhi_meta.get("main_agent_id") or "") if isinstance(zhizhi_meta, dict) else ""
        )
        if not await self._provider.supports_vision(command, main_agent_id=bound_main_agent_id):
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "The effective model does not support image input.",
            )
        max_image_bytes, _ = await self._current_media_limits()
        if len(command.data) > max_image_bytes:
            raise ApplicationError(
                ApplicationErrorKind.PAYLOAD_TOO_LARGE,
                "Image exceeds the configured maximum size.",
            )
        try:
            mime_type = await run_cpu_task(
                detect_image_upload_mime_type,
                command.data,
                max_image_bytes=max_image_bytes,
            )
        except ValueError as exc:
            raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, str(exc)) from exc
        await self._ensure_conversation(command, principal, scope=scope)
        attachment_id = new_id()
        resource_key = build_chat_media_resource_key(attachment_id, mime_type)
        await media.save(resource_key, command.data, mime_type)
        try:
            return await self._store.create_attachment(
                StoredAttachment(
                    attachment_id=attachment_id,
                    owner=principal,
                    conversation_id=self._conversation_id(command),
                    request_id=command.request_id,
                    storage_backend=media.storage_backend,
                    resource_key=resource_key,
                    original_name=(
                        f"image-{attachment_id[:8]}{image_extension_for_mime(mime_type)}"
                    ),
                    mime_type=mime_type,
                    size_bytes=len(command.data),
                )
            )
        except CommitOutcomeUnknownError:
            raise
        except BaseException:
            try:
                await media.delete(resource_key)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Unable to delete media after attachment metadata creation failed "
                    "attachment_id=%s exception_type=%s",
                    attachment_id,
                    type(exc).__name__,
                )
            raise

    async def resolve_attachment(
        self,
        context: AgentContext,
        attachment_id: str,
    ) -> StoredAttachment:
        await self._provider.resolve_scope(context)
        owner = self._provider.principal_for(context.principal_id, context.principal_type)
        attachment = await self._store.get_active_attachment(attachment_id, owner)
        if attachment is None or attachment.conversation_id != self._conversation_id(context):
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "Attachment does not exist.")
        conv = await self._store.get_conversation(attachment.conversation_id)
        if conv is None or conv.owner != owner:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "Attachment does not exist.")
        _require_org_match(conv, context)
        return attachment

    async def read_attachment_data(self, attachment: StoredAttachment) -> bytes:
        return await self._require_media().read(attachment.resource_key)

    async def list_messages(
        self,
        context: AgentContext,
        *,
        limit: int = 50,
        before_sequence: int | None = None,
    ) -> MessagePage:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        conversation_id = self._conversation_id(context)
        conv = await self._store.get_conversation(conversation_id)
        if conv is None:
            return MessagePage(conversation_id=conversation_id)
        if conv.owner != principal:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
        _require_org_match(conv, context)
        snapshot = await self._inspect(context, resolve_expired_ask=True)
        candidates = await self._store.list_recent_messages(
            conversation_id,
            limit=limit + 1,
            before_sequence=before_sequence,
        )
        has_more = len(candidates) > limit
        raw_page = candidates[-limit:]
        next_before_sequence = raw_page[0].sequence if has_more and raw_page else None
        messages = tuple(
            msg
            for msg in raw_page
            if msg.kind not in {MessageKind.SYSTEM, MessageKind.META}
        )
        get_subagent_run = getattr(self._store, "get_subagent_run", None)
        if callable(get_subagent_run) and messages:
            enriched = []
            for msg in messages:
                if (
                    msg.kind is MessageKind.TOOL_USE
                    and msg.run_id
                    and msg.payload.get("tool_name") == "delegate_agent"
                    and not msg.payload.get("child_conversation_id")
                ):
                    child_run = await get_subagent_run(msg.run_id, msg.message_id)
                    if child_run is not None:
                        msg = msg.model_copy(
                            update={
                                "payload": {
                                    **msg.payload,
                                    "child_conversation_id": child_run.conversation_id,
                                }
                            }
                        )
                enriched.append(msg)
            messages = tuple(enriched)
        zhizhi_meta = conv.metadata.get("zhizhi") if isinstance(conv.metadata, dict) else {}
        agent_key = str(zhizhi_meta.get("agent_key") or "") if isinstance(zhizhi_meta, dict) else ""
        agent_name = (
            str(zhizhi_meta.get("agent_name") or "") if isinstance(zhizhi_meta, dict) else ""
        )

        run_ids = tuple(dict.fromkeys(msg.run_id for msg in messages if msg.run_id))
        run_timings: dict[str, RunTimingView] = {}
        if run_ids:
            runs = await self._store.get_runs(run_ids)
            run_timings = {
                rid: resolve_run_timing(runs[rid])
                for rid in run_ids
                if rid in runs and runs[rid].conversation_id == conversation_id
            }

        feedback_by_run: dict[str, dict[str, Any]] = {}
        if self._feedback_store is not None and run_ids:
            records = await self._feedback_store.list_by_runs(conversation_id, list(run_ids))
            feedback_by_run = {rid: rec.model_dump(mode="json") for rid, rec in records.items()}

        return MessagePage(
            conversation_id=conversation_id,
            messages=messages,
            has_more=has_more,
            next_before_sequence=next_before_sequence,
            run_state=snapshot.run.status.value if snapshot.run is not None else None,
            pending_ask=snapshot.pending_ask,
            agent_key=agent_key,
            agent_name=agent_name,
            feedback_by_run=feedback_by_run,
            run_timings=run_timings,
        )

    async def list_subagent_messages(
        self,
        context: AgentContext,
        child_conversation_id: str,
        *,
        limit: int = 100,
    ) -> SubagentMessagePage:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        parent_id = self._conversation_id(context)
        parent = await self._store.get_conversation(parent_id)
        if parent is None or parent.owner != principal:
            raise ApplicationError(
                ApplicationErrorKind.NOT_FOUND, "子智能体执行记录不存在或无权访问。"
            )
        _require_org_match(parent, context)
        child = await self._store.get_conversation(child_conversation_id)
        if child is None or child.owner != principal or child.parent_conversation_id != parent_id:
            raise ApplicationError(
                ApplicationErrorKind.NOT_FOUND, "子智能体执行记录不存在或无权访问。"
            )
        raw_messages = await self._store.list_recent_messages(child_conversation_id, limit=limit)
        visible_messages = tuple(
            msg
            for msg in raw_messages
            if msg.kind not in {MessageKind.SYSTEM, MessageKind.META}
        )
        latest = await self._store.get_latest_run(child_conversation_id)
        child_duration_ms: int | None = None
        child_approximate = False
        child_timing: RunTimingSummary | None = None
        child_run_timings: dict[str, RunTimingView] = {}
        if latest is not None:
            child_duration_ms, child_approximate = resolve_run_duration_ms(latest)
            child_timing = latest.timing_summary
            child_run_timings[latest.run_id] = resolve_run_timing(latest)
        return SubagentMessagePage(
            conversation_id=child_conversation_id,
            messages=visible_messages,
            run_state=latest.status.value if latest is not None else None,
            run_timings=child_run_timings,
            duration_ms=child_duration_ms,
            approximate=child_approximate,
            timing=child_timing,
        )

    async def feedback_options(self) -> TurnFeedbackOptions:
        if self._feedback_store is None:
            from zhizhi_platform.turn_feedback import (
                PRESET_TURN_FEEDBACK_OPTIONS,
                TurnFeedbackOption,
            )

            return TurnFeedbackOptions(
                error_types=tuple(
                    TurnFeedbackOption(label=p.label, description=p.description)
                    for p in PRESET_TURN_FEEDBACK_OPTIONS
                )
            )
        return await self._feedback_store.list_options()

    async def submit_feedback(self, command: TurnFeedbackCommand) -> TurnFeedbackRecord:
        if self._feedback_store is None:
            raise ApplicationError(ApplicationErrorKind.UNAVAILABLE, "反馈功能未启用。")
        scope = await self._provider.resolve_scope(command)
        principal = self._provider.principal_for(command.principal_id, command.principal_type)
        conversation_id = self._conversation_id(command)
        conv = await self._store.get_conversation(conversation_id)
        if conv is None or conv.owner != principal:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
        _require_org_match(conv, command)
        if conv.status is ConversationStatus.ARCHIVED:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT,
                "已归档的会话不能提交反馈。",
            )
        run = await self._store.get_run(command.run_id)
        if run is None or run.conversation_id != conversation_id:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "对应的回答轮次不存在。")
        zhizhi_meta = conv.metadata.get("zhizhi") if isinstance(conv.metadata, dict) else {}
        agent_key = str(zhizhi_meta.get("agent_key") or "") if isinstance(zhizhi_meta, dict) else ""
        return await self._feedback_store.create(
            TurnFeedbackWrite(
                conversation_id=conversation_id,
                run_id=command.run_id,
                tenant_id=scope.tenant_id,
                organization_unit_id=command.active_organization_unit_id,
                principal_id=command.principal_id,
                agent_key=agent_key,
                rating=command.rating,
                error_types=command.error_types,
                correction_text=command.correction_text.strip(),
            )
        )

    async def state(self, context: AgentContext) -> ConversationStateView:
        await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        conversation_id = self._conversation_id(context)
        conv = await self._store.get_conversation(conversation_id)
        if conv is not None:
            if conv.owner != principal:
                raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
            _require_org_match(conv, context)
        snapshot = await self._inspect(context, resolve_expired_ask=True)
        title_state = parse_auto_title_state(conv.metadata) if conv is not None else None
        return ConversationStateView(
            conversation_id=conversation_id,
            run_state=snapshot.run.status.value if snapshot.run is not None else None,
            run_id=snapshot.run.run_id if snapshot.run is not None else None,
            pending_ask=snapshot.pending_ask,
            title=conv.title if conv is not None else "",
            title_source=title_state.source if title_state is not None else "",
        )

    async def resolve_stream_target(
        self,
        context: AgentContext,
        *,
        run_id: str = "",
    ) -> WorkbenchStreamTarget:
        await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        conversation_id = self._conversation_id(context)
        conv = await self._store.get_conversation(conversation_id)
        if conv is None or conv.owner != principal:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
        _require_org_match(conv, context)
        snapshot = await self._inspect(context, resolve_expired_ask=True)
        requested_run_id = run_id.strip()
        if requested_run_id:
            if (
                snapshot.run is not None
                and snapshot.run.run_id == requested_run_id
                and snapshot.run.parent_run_id is None
            ):
                run = snapshot.run
            else:
                stored_run = await self._store.get_run(requested_run_id)
                if (
                    stored_run is None
                    or stored_run.conversation_id != conversation_id
                    or stored_run.parent_run_id is not None
                ):
                    raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "目标问答轮次不存在。")
                run = stored_run
        else:
            if snapshot.run is None or snapshot.run.parent_run_id is not None:
                raise ApplicationError(
                    ApplicationErrorKind.NOT_FOUND,
                    "当前会话暂无可续订的执行轮次。",
                )
            run = snapshot.run
        return WorkbenchStreamTarget(
            conversation_id=conversation_id,
            run_id=run.run_id,
            request_id=run.request_id,
            run_state=run.status.value,
        )

    async def resume_ask(self, command: AskAnswerCommand) -> TurnSession:
        scope = await self._provider.resolve_scope(command)
        principal = self._provider.principal_for(command.principal_id, command.principal_type)
        conv = await self._store.get_conversation(self._conversation_id(command))
        if conv is None or conv.owner != principal:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
        _require_org_match(conv, command)
        if conv.status is ConversationStatus.ARCHIVED:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT,
                "已归档的会话不能提交反馈。",
            )
        snapshot = await self._inspect(command, resolve_expired_ask=True)
        if snapshot.run is None or snapshot.pending_ask is None:
            from gewu_agent_runtime.runtime import AskNotPendingError

            raise AskNotPendingError("No pending ask_user request.")
        pending_ask_id = str(snapshot.pending_ask.get("ask_id") or "")
        if pending_ask_id != command.ask_id:
            from gewu_agent_runtime.runtime import AskNotPendingError

            raise AskNotPendingError("ask_id does not match the pending request.")
        zhizhi_meta = conv.metadata.get("zhizhi") if isinstance(conv.metadata, dict) else {}
        bound_main_agent_id = (
            str(zhizhi_meta.get("main_agent_id") or "") if isinstance(zhizhi_meta, dict) else ""
        )
        record = await self._provider.resolve_agent_record(
            scope,
            agent_key=command.agent_key,
            main_agent_id=bound_main_agent_id,
        )
        return await self._runtime.resume_ask(
            run_id=snapshot.run.run_id,
            invoker=principal,
            answer=AskAnswer(
                ask_id=command.ask_id,
                answers=command.answers,
                status=command.status,
                metadata=command.metadata,
            ),
            bindings_factory=lambda: self._provider.prepare_bindings(
                scope, record=record, context=command
            ),
            request_id=command.request_id,
        )

    async def interrupt(self, context: AgentContext) -> bool:
        await self._provider.resolve_scope(context)
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        conversation_id = self._conversation_id(context)
        conv = await self._store.get_conversation(conversation_id)
        if conv is not None:
            if conv.owner != principal:
                raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "会话不存在或无权访问。")
            _require_org_match(conv, context)
        return await self._runtime.interrupt_conversation(
            conversation_id,
            principal,
            record_idle_interrupt=False,
        )

    def _conversation_id(self, context: AgentContext) -> str:
        return self._provider.conversation_id(
            context.conversation_id,
            context.principal_id,
            tenant_code=context.tenant_code,
            principal_type=context.principal_type,
        )

    async def _inspect(
        self,
        context: AgentContext,
        *,
        resolve_expired_ask: bool,
    ) -> RuntimeConversationSnapshot:
        principal = self._provider.principal_for(context.principal_id, context.principal_type)
        return await self._runtime.inspect_conversation(
            self._conversation_id(context),
            principal,
            resolve_expired_ask=resolve_expired_ask,
        )

    async def _ensure_conversation(
        self,
        command: AgentContext,
        principal: PrincipalRef,
        *,
        scope: Any | None = None,
        initial_agent: Any | None = None,
    ) -> Conversation:
        resolved_scope = scope if scope is not None else await self._provider.resolve_scope(command)
        conversation_id = self._conversation_id(command)
        existing = await self._store.get_conversation(conversation_id)
        if existing is None:
            zhizhi_meta: dict[str, Any] = {
                "conversation_id": command.conversation_id,
                "tenant_id": resolved_scope.tenant_id,
                "tenant_code": resolved_scope.tenant_code,
                "active_organization_unit_id": command.active_organization_unit_id,
                "principal_id": command.principal_id,
                "principal_type": command.principal_type,
            }
            if initial_agent is not None:
                zhizhi_meta["main_agent_id"] = initial_agent.id
                zhizhi_meta["agent_key"] = initial_agent.agent_key
                zhizhi_meta["agent_name"] = initial_agent.name
            conversation = Conversation(
                conversation_id=conversation_id,
                owner=self._provider.principal_for(command.principal_id, command.principal_type),
                title=command.conversation_id,
                metadata={
                    **{
                        k: v
                        for k, v in command.metadata.items()
                        if k not in {"zhizhi", AUTO_TITLE_METADATA_KEY}
                    },
                    "zhizhi": zhizhi_meta,
                },
            )
            try:
                existing = await self._store.create_conversation(conversation)
            except ConcurrentWriteError:
                existing = await self._store.get_conversation(conversation_id)
        if existing is None or existing.owner != principal:
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN,
                "Conversation is owned by a different principal.",
            )
        _require_org_match(existing, command)
        return existing

    async def _resolve_turn_attachments(
        self,
        command: AgentTurnCommand,
        principal: PrincipalRef,
    ) -> tuple[AttachmentRef, ...]:
        if not command.attachment_ids:
            return ()
        _, max_images_per_message = await self._current_media_limits()
        if len(command.attachment_ids) > max_images_per_message:
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "Too many images in one message.",
            )
        attachments = await self._store.list_active_attachments(
            principal,
            conversation_id=self._conversation_id(command),
            request_id=command.request_id,
            attachment_ids=command.attachment_ids,
        )
        if len(attachments) != len(command.attachment_ids):
            raise ApplicationError(
                ApplicationErrorKind.NOT_FOUND,
                "One or more attachments do not exist for this message.",
            )
        return tuple(
            AttachmentRef(
                attachment_id=value.attachment_id,
                resource_key=value.resource_key,
                original_name=value.original_name,
                mime_type=value.mime_type,
                size_bytes=value.size_bytes,
            )
            for value in attachments
        )

    def _require_media(self) -> ZhizhiChatMediaStore:
        if self._media is None:
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE,
                "Image media storage is not configured.",
            )
        return self._media


def _require_org_match(conversation: Conversation, command: AgentContext) -> None:
    zhizhi_meta = (
        conversation.metadata.get("zhizhi") if isinstance(conversation.metadata, dict) else None
    )
    if not isinstance(zhizhi_meta, dict) or "active_organization_unit_id" not in zhizhi_meta:
        raise ApplicationError(
            ApplicationErrorKind.FORBIDDEN,
            "会话缺少组织归属信息。",
        )
    conv_tenant = str(zhizhi_meta.get("tenant_code") or "").strip()
    if not conv_tenant or conv_tenant.casefold() != command.tenant_code.strip().casefold():
        raise ApplicationError(
            ApplicationErrorKind.FORBIDDEN,
            "会话不属于当前租户范围。",
        )
    conv_org = str(zhizhi_meta.get("active_organization_unit_id") or "")
    if conv_org != command.active_organization_unit_id:
        raise ApplicationError(
            ApplicationErrorKind.FORBIDDEN,
            "会话不属于当前组织范围。",
        )
