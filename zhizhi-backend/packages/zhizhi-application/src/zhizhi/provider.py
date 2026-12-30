"""致知 SubscriberRuntimeProvider implementation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from gewu_agent_runtime import (
    AttachmentLoader,
    AttachmentRef,
    PreparedAgentTurn,
    PrincipalRef,
    PrincipalType,
    TurnBindings,
    TurnRequest,
)
from gewu_agent_runtime.builtins import SceneCatalog, SkillCatalog, SkillDocument
from gewu_agent_runtime.compaction import CompactionModel, CompactionPolicy, MicroCompactPolicy
from gewu_agent_runtime.invocation import InvocationTarget, InvocationTargetKind
from gewu_agent_runtime.llm import ChatModel, ModelRequestContext
from gewu_agent_runtime.prompts import SystemPrompt
from gewu_agent_runtime.runtime.contracts import ImageAnalyzer
from gewu_agent_runtime.runtime.errors import SafeExecutionError
from gewu_agent_runtime.tools import Tool, ToolRuntimeBindings
from gewu_core.errors import ApplicationError, ApplicationErrorKind
from zhizhi.capabilities import (
    ReadOnlyWorkspaceBackends,
    build_read_only_tool_set,
    build_read_only_workspace,
)
from zhizhi.contracts import AgentContext, AgentTurnCommand, AvailableAgentsResponse
from zhizhi.conversations import runtime_conversation_id
from zhizhi.scope import AgentScope, AgentScopeResolver
from zhizhi_platform.agents.domain import ManagedAgentRecord


class ResolvedTurnCapabilities(BaseModel):
    """Already-authorized 致知 capabilities for one turn."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    model: SkipValidation[ChatModel]
    compaction_model: SkipValidation[CompactionModel | None] = None
    prompt: SystemPrompt
    workspace_backends: ReadOnlyWorkspaceBackends
    skill_catalog: SkipValidation[SkillCatalog]
    scene_catalog: SkipValidation[SceneCatalog]
    required_skill: SkillDocument | None = None
    business_data_tool: SkipValidation[Tool | None] = None
    mcp_tools: tuple[SkipValidation[Tool], ...] = ()
    delegate_agent_tool: SkipValidation[Tool | None] = None
    allowed_tool_names: frozenset[str] | None = None
    tool_runtime: ToolRuntimeBindings = Field(default_factory=ToolRuntimeBindings)
    model_request_context: SkipValidation[ModelRequestContext | None] = None
    image_analyzer: SkipValidation[ImageAnalyzer | None] = None
    title_model: SkipValidation[ChatModel | None] = None
    auto_title_enabled: bool = False
    agent_record: ManagedAgentRecord | None = None
    max_iterations: int = Field(default=50, ge=1)
    ask_timeout_seconds: int = Field(default=300, ge=1)
    micro_compact_policy: MicroCompactPolicy | None = None
    compaction_policy: CompactionPolicy | None = None
    compaction_max_output_tokens: int = Field(default=4096, ge=256)
    compaction_policy_explicit: bool = False


class TurnCapabilityResolver(Protocol):
    """Resolve management-configured capabilities for one validated scope."""

    async def resolve(self, scope: AgentScope) -> ResolvedTurnCapabilities: ...

    async def supports_vision(self, scope: AgentScope) -> bool: ...


class ZhizhiRuntimeProvider:
    """Prepare one complete, read-only Agent workbench turn."""

    def __init__(
        self,
        *,
        subscriber_id: str,
        scopes: AgentScopeResolver,
        capabilities: TurnCapabilityResolver,
        attachment_loader: AttachmentLoader | None = None,
    ) -> None:
        if not subscriber_id.strip():
            raise ValueError("subscriber_id is required")
        self.subscriber_id = subscriber_id.strip()
        self._scopes = scopes
        self._capabilities = capabilities
        self._attachment_loader = attachment_loader

    def principal_for(self, principal_id: str, principal_type: str = "user") -> PrincipalRef:
        return PrincipalRef(
            subscriber_id=self.subscriber_id,
            principal_id=principal_id.strip(),
            principal_type=PrincipalType(principal_type),
        )

    async def list_agents(self, context: AgentContext) -> AvailableAgentsResponse:
        scope = await self.resolve_scope(context)
        lister: Callable[[AgentScope], Awaitable[AvailableAgentsResponse]] | None = getattr(
            self._capabilities, "list_agents", None
        )
        if lister is None:
            return AvailableAgentsResponse()
        return await lister(scope)

    async def resolve_agent_record(
        self,
        scope: AgentScope,
        *,
        agent_key: str = "",
        main_agent_id: str = "",
    ) -> ManagedAgentRecord | None:
        resolver = getattr(self._capabilities, "resolve_agent_record", None)
        if resolver is None:
            return None
        record: ManagedAgentRecord | None = await resolver(
            scope, agent_key=agent_key, main_agent_id=main_agent_id
        )
        return record

    async def resolve_title_model(
        self,
        scope: AgentScope,
        record: ManagedAgentRecord | None,
    ) -> ChatModel | None:
        resolver = getattr(self._capabilities, "resolve_title_model", None)
        if resolver is None or record is None or not record.config.main.auto_title_enabled:
            return None
        model: ChatModel | None = await resolver(scope, record)
        return model

    async def prepare_turn(
        self,
        principal: PrincipalRef,
        command: AgentTurnCommand,
        attachments: tuple[AttachmentRef, ...] = (),
        *,
        bound_main_agent_id: str = "",
    ) -> PreparedAgentTurn:
        expected = self.principal_for(command.principal_id, command.principal_type)
        if principal != expected:
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN,
                "Turn principal does not match the caller principal.",
            )
        scope = await self.resolve_scope(command)
        record = await self.resolve_agent_record(
            scope,
            agent_key=command.agent_key,
            main_agent_id=bound_main_agent_id,
        )
        zhizhi_meta: dict[str, object] = {
            "conversation_id": command.conversation_id,
            "tenant_id": scope.tenant_id,
            "tenant_code": scope.tenant_code,
            "active_organization_unit_id": command.active_organization_unit_id,
            "principal_id": command.principal_id,
            "principal_type": command.principal_type,
        }
        if record is not None:
            zhizhi_meta["main_agent_id"] = record.id
            zhizhi_meta["agent_key"] = record.agent_key
            zhizhi_meta["agent_name"] = record.name

        request = TurnRequest(
            invoker=principal,
            owner=principal,
            content=command.content,
            attachments=attachments,
            conversation_id=self.conversation_id(
                command.conversation_id,
                command.principal_id,
                tenant_code=scope.tenant_code,
                principal_type=command.principal_type,
            ),
            request_id=command.request_id,
            input_message_id=command.request_id,
            idempotency_key=command.request_id,
            conversation_title=command.conversation_id,
            metadata={
                **{
                    k: v
                    for k, v in command.metadata.items()
                    if k not in {"zhizhi", "auto_title"}
                },
                "zhizhi": zhizhi_meta,
            },
            invocation_target=_invocation_target(command),
        )

        return PreparedAgentTurn(
            request=request,
            bindings_factory=lambda: self.prepare_bindings(
                scope,
                record=record,
                context=command,
            ),
        )

    def conversation_id(
        self,
        conversation_id: str,
        principal_id: str,
        *,
        tenant_code: str,
        principal_type: str = "user",
    ) -> str:
        return runtime_conversation_id(
            self.subscriber_id,
            conversation_id,
            principal_id,
            tenant_code=tenant_code,
            principal_type=principal_type,
        )

    async def resolve_scope(self, command: AgentContext) -> AgentScope:
        scope = await self._scopes.resolve(
            tenant_code=command.tenant_code,
            active_organization_unit_id=command.active_organization_unit_id,
            principal_id=command.principal_id,
            principal_type=command.principal_type,
        )
        if scope is None:
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "Tenant or active organization unit is invalid or inactive.",
            )
        return scope

    async def supports_vision(self, command: AgentContext, *, main_agent_id: str = "") -> bool:
        scope = await self.resolve_scope(command)
        resolver = getattr(self._capabilities, "supports_vision_for_context", None)
        if resolver is not None:
            supported: bool = await resolver(
                scope,
                agent_key=command.agent_key,
                main_agent_id=main_agent_id,
            )
            return supported
        return await self._capabilities.supports_vision(scope)

    async def prepare_bindings(
        self,
        scope: AgentScope,
        *,
        record: ManagedAgentRecord | None = None,
        context: AgentContext | None = None,
    ) -> TurnBindings:
        rich_resolver = getattr(self._capabilities, "resolve_for_turn", None)
        try:
            if rich_resolver is not None:
                resolved: ResolvedTurnCapabilities = await rich_resolver(
                    scope, record=record, context=context
                )
            else:
                resolved = await self._capabilities.resolve(scope)
        except ApplicationError as exc:
            raise SafeExecutionError(code=exc.kind.value, message=exc.detail) from exc
        workspace = build_read_only_workspace(resolved.workspace_backends)
        return TurnBindings(
            model=resolved.model,
            micro_compact_policy=resolved.micro_compact_policy,
            compaction_policy=(
                resolved.compaction_policy
                if resolved.compaction_policy_explicit or resolved.compaction_policy is not None
                else (CompactionPolicy() if resolved.compaction_model is not None else None)
            ),
            compaction_model=resolved.compaction_model,
            workspace=workspace,
            tool_set=build_read_only_tool_set(
                business_data=resolved.business_data_tool,
                ask_timeout_seconds=resolved.ask_timeout_seconds,
                mcp_tools=resolved.mcp_tools,
                delegate_agent=resolved.delegate_agent_tool,
                allowed_tool_names=resolved.allowed_tool_names,
            ),
            tool_runtime=resolved.tool_runtime,
            prompt=resolved.prompt,
            skill_catalog=resolved.skill_catalog,
            required_skill=resolved.required_skill,
            scene_catalog=resolved.scene_catalog,
            attachment_loader=self._attachment_loader,
            image_analyzer=resolved.image_analyzer,
            model_request_context=resolved.model_request_context,
            max_iterations=resolved.max_iterations,
        )


def _invocation_target(command: AgentTurnCommand) -> InvocationTarget | None:
    target = command.slash_target
    if target is None:
        return None
    if target.kind == "subagent":
        return InvocationTarget(
            kind=InvocationTargetKind.SUBAGENT,
            resource_id=target.asset_key,
            name=target.name,
            arguments=command.content.strip(),
        )
    kind = InvocationTargetKind(target.kind)
    return InvocationTarget(
        kind=kind,
        resource_id=target.asset_key,
        name=target.name,
        arguments=command.content.strip() if kind is InvocationTargetKind.SKILL else "",
    )
