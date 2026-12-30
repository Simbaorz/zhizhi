"""Resolve 致知 configuration under a shared-only, read-only workspace policy."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from gewu_agent_runtime.builtins import SceneCatalog, SkillCatalog, SkillDocument
from gewu_agent_runtime.compaction import CompactionPolicy
from gewu_agent_runtime.llm import ChatModel
from gewu_agent_runtime.media import ImagePayloadManager
from gewu_agent_runtime.prompts import SystemPrompt, WorkspacePromptContext
from gewu_agent_runtime.subagents import SubAgentExecutor
from gewu_agent_runtime.tools import Tool, ToolRuntimeBindings
from gewu_core.errors import ApplicationError, ApplicationErrorKind
from zhizhi.business_data_tool import build_business_data_tool
from zhizhi.capabilities import ReadOnlyWorkspaceBackends
from zhizhi.contracts import (
    AgentContext,
    AvailableAgentsResponse,
    AvailableAgentView,
    SubAgentSummary,
)
from zhizhi.provider import ResolvedTurnCapabilities
from zhizhi.scope import AgentScope
from zhizhi.subagents import delegate_tool
from zhizhi.vision import ZhizhiVisionAnalyzer
from zhizhi_platform.agents.domain import AgentDefinition, ManagedAgentRecord
from zhizhi_platform.agents.snapshot import AgentSnapshotSource, current_agent_snapshot
from zhizhi_platform.data_source.mcp_client import DataMcpClient
from zhizhi_platform.data_source.resolution import DataSourceResolver
from zhizhi_platform.iam import AccessScope, ScopeType
from zhizhi_platform.mcp.images import McpImageRequestContext, McpImageStore
from zhizhi_platform.mcp.runtime import ManagedMcpRuntime
from zhizhi_platform.platform_config import PlatformConfigProvider
from zhizhi_platform.prompt import (
    ZHIZHI_ASSISTANT_NAME,
    ZHIZHI_DEFAULT_LANGUAGE,
    ZHIZHI_DYNAMIC_BOUNDARY,
    build_zhizhi_system_prompt,
)
from zhizhi_platform.prompt_management.catalog import VARIABLES_BY_KEY
from zhizhi_platform.prompt_management.domain import PromptRenderContext, PromptWrite
from zhizhi_platform.prompt_management.rendering import render
from zhizhi_platform.resource_access.repository import (
    ResourceAccessRepository,
    shared_root_id,
)
from zhizhi_platform.runtime_contracts import (
    ZhizhiModelNotConfiguredError,
    ZhizhiResolvedModel,
    ZhizhiTurnModelResolver,
)
from zhizhi_platform.workspace import ScopedBackendFactory

logger = logging.getLogger(__name__)
_UNSET: Any = object()


class _FilteredSkillCatalog:
    """Restrict an authorized SkillCatalog to an agent's selected skill asset keys."""

    def __init__(self, inner: SkillCatalog, allowed_keys: frozenset[str]) -> None:
        self._inner = inner
        self._allowed = allowed_keys

    async def list_skills(self, *, limit: int | None = None) -> Sequence[SkillDocument]:
        items = [
            item
            for item in await self._inner.list_skills()
            if (item.asset_key or item.name) in self._allowed
        ]
        return items[:limit] if limit is not None else items

    async def get_skill(self, name: str) -> SkillDocument | None:
        for item in await self.list_skills():
            if item.name == name:
                if item.asset_key:
                    return await self._inner.get_skill_by_asset_key(item.asset_key)
                return item
        return None

    async def get_skill_by_asset_key(self, asset_key: str) -> SkillDocument | None:
        if asset_key not in self._allowed:
            return None
        return await self._inner.get_skill_by_asset_key(asset_key)


class _EmptySceneCatalog:
    """Empty scene catalog used when workspace tools are disabled for an agent."""

    async def list_scenes(self, *, limit: int | None = None) -> Sequence[Any]:
        del limit
        return ()

    async def get_scene(self, name: str) -> Any:
        del name
        return None

    async def get_scene_by_asset_key(self, asset_key: str) -> Any:
        del asset_key
        return None


class _FilteredSceneCatalog:
    """Restrict a SceneCatalog to authorized scene asset keys."""

    def __init__(self, inner: SceneCatalog, allowed_keys: frozenset[str]) -> None:
        self._inner = inner
        self._allowed = allowed_keys

    async def get_scene(self, asset_key: str) -> Any:
        if asset_key not in self._allowed:
            return None
        return await self._inner.get_scene(asset_key)


class AgentCatalogResolver(Protocol):
    async def resolve(
        self,
        scope: AgentScope,
    ) -> tuple[SkillCatalog, SceneCatalog]: ...


class ZhizhiCapabilityResolver:
    """Adapt managed multi-agent, MCP, prompt, and workspace configuration to a 致知 turn."""

    def __init__(
        self,
        *,
        models: ZhizhiTurnModelResolver,
        catalogs: AgentCatalogResolver,
        workspace_backends: ScopedBackendFactory,
        data_sources: DataSourceResolver | None = None,
        data_mcp_client: DataMcpClient | None = None,
        resource_access: ResourceAccessRepository | None = None,
        agent_snapshots: AgentSnapshotSource | None = None,
        default_agent_resolver: Callable[[str, Sequence[str]], Awaitable[str]] | None = None,
        mcp_runtime: ManagedMcpRuntime | None = None,
        image_payload_manager: ImagePayloadManager | None = None,
        subagent_executor: SubAgentExecutor | None = None,
        tool_runtime: ToolRuntimeBindings | None = None,
        max_iterations: int = 50,
        ask_timeout_seconds: int = 300,
        business_data_max_result_bytes: int = 512 * 1024,
        compaction_policy: CompactionPolicy | None = _UNSET,
        compaction_max_output_tokens: int = 4096,
        platform_config: PlatformConfigProvider | None = None,
        assistant_name: str = ZHIZHI_ASSISTANT_NAME,
        language: str = ZHIZHI_DEFAULT_LANGUAGE,
    ) -> None:
        self._models = models
        self._catalogs = catalogs
        self._workspace_backends = workspace_backends
        self._data_sources = data_sources
        self._data_mcp_client = data_mcp_client
        self._resource_access = resource_access
        self._agent_snapshots = agent_snapshots
        self._default_agent_resolver = default_agent_resolver
        self._mcp_runtime = mcp_runtime
        self._image_payload_manager = image_payload_manager
        self._subagent_executor = subagent_executor
        self._tool_runtime = tool_runtime or ToolRuntimeBindings()
        self._max_iterations = max_iterations
        self._ask_timeout_seconds = ask_timeout_seconds
        self._business_data_max_result_bytes = business_data_max_result_bytes
        self._compaction_policy_explicit = compaction_policy is not _UNSET
        self._compaction_policy: CompactionPolicy | None = (
            None if compaction_policy is _UNSET else compaction_policy
        )
        self._compaction_max_output_tokens = compaction_max_output_tokens
        self._platform_config = platform_config
        self._assistant_name = assistant_name
        self._language = language

    async def list_agents(self, scope: AgentScope) -> AvailableAgentsResponse:
        snapshot = current_agent_snapshot(self._agent_snapshots)
        if snapshot is None:
            return AvailableAgentsResponse()
        access = agent_access_scope(scope)
        allowed = await self._allowed_agent_ids(access, snapshot)
        default_id = await self._default_agent_id(access)
        records = snapshot.list_authorized(
            access.tenant_id,
            allowed,
            organization_unit_ids=access.organization_unit_ids,
        )
        default_key = ""
        views: list[AvailableAgentView] = []
        for record in records:
            is_default = record.id == default_id
            if is_default:
                default_key = record.agent_key
            subs = tuple(
                SubAgentSummary(
                    agent_key=child.agent_key,
                    name=child.name,
                    description=child.description,
                )
                for child in record.config.subagents
                if child.enabled
            )
            views.append(
                AvailableAgentView(
                    agent_id=record.id,
                    agent_key=record.agent_key,
                    name=record.name,
                    description=record.description,
                    is_default=is_default,
                    subagents=subs,
                    show_scene=record.config.main.slash_menu.show_scene,
                    show_skill=record.config.main.slash_menu.show_skill,
                    show_subagent=record.config.main.slash_menu.show_subagent and bool(subs),
                )
            )
        if not default_key and views:
            default_key = views[0].agent_key
        return AvailableAgentsResponse(default_agent_key=default_key, items=tuple(views))

    async def resolve_agent_record(
        self,
        scope: AgentScope,
        *,
        agent_key: str = "",
        main_agent_id: str = "",
    ) -> ManagedAgentRecord | None:
        snapshot = current_agent_snapshot(self._agent_snapshots)
        if snapshot is None:
            return None
        access = agent_access_scope(scope)
        allowed = await self._allowed_agent_ids(access, snapshot)
        default_id = await self._default_agent_id(access)
        return snapshot.resolve(
            access.tenant_id,
            allowed_agent_ids=allowed,
            organization_unit_ids=access.organization_unit_ids,
            agent_key=agent_key,
            main_agent_id=main_agent_id,
            default_agent_id=default_id,
        )

    async def resolve_title_model(
        self,
        scope: AgentScope,
        record: ManagedAgentRecord,
    ) -> ChatModel | None:
        access = agent_access_scope(scope)
        target_id = record.config.main.title_model_id or record.config.main.model_id
        resolved = await self._resolve_model(
            access,
            target_id,
            fallback_to_default=not bool(target_id),
        )
        return resolved.model if resolved is not None else None

    async def resolve(
        self,
        scope: AgentScope,
        *,
        agent: AgentDefinition | None = None,
        record: ManagedAgentRecord | None = None,
        context: AgentContext | None = None,
    ) -> ResolvedTurnCapabilities:
        return await self.resolve_for_turn(scope, agent=agent, record=record, context=context)

    async def resolve_for_turn(
        self,
        scope: AgentScope,
        *,
        agent: AgentDefinition | None = None,
        record: ManagedAgentRecord | None = None,
        context: AgentContext | None = None,
    ) -> ResolvedTurnCapabilities:
        access = agent_access_scope(scope)
        snapshot = current_agent_snapshot(self._agent_snapshots)
        is_subagent = agent is not None
        active_record = record
        if active_record is None and not is_subagent and snapshot is not None:
            active_record = await self.resolve_agent_record(
                scope,
                agent_key=context.agent_key if context is not None else "",
            )
            if active_record is None and any(
                r.tenant_id == access.tenant_id for r in getattr(snapshot, "records", ())
            ):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前组织没有可用的智能体授权。",
                )

        definition = agent or (
            active_record.main_definition() if active_record is not None else None
        )
        allowed_model_ids: frozenset[str] | None = (
            await self._resource_access.allowed_ids("model", access)
            if self._resource_access is not None
            else None
        )
        target_model_id = definition.model_id if definition is not None else ""
        resolved_model = await self._resolve_model(
            access,
            target_model_id,
            allowed_model_ids=allowed_model_ids,
            fallback_to_default=not bool(target_model_id),
        )
        if resolved_model is None:
            raise ZhizhiModelNotConfiguredError()

        vision_analyzer: ZhizhiVisionAnalyzer | None = None
        if (
            definition is not None
            and definition.vision_model_id
            and not resolved_model.model.support_vision
        ):
            vision_resolved = await self._resolve_model(
                access,
                definition.vision_model_id,
                allowed_model_ids=allowed_model_ids,
                fallback_to_default=False,
            )
            if vision_resolved is not None and vision_resolved.model.support_vision:
                vision_analyzer = ZhizhiVisionAnalyzer(
                    vision_resolved.model,
                    model_id=definition.vision_model_id,
                    language=self._language,
                )

        allowed_tool_names: frozenset[str] | None = (
            definition.effective_builtin_tools(is_subagent=is_subagent)
            if definition is not None
            else None
        )
        skill_tool_enabled = allowed_tool_names is None or "skill" in allowed_tool_names
        workspace_tools_enabled = allowed_tool_names is None or bool(
            {"list", "read", "glob", "grep"} & allowed_tool_names
        )
        if not is_subagent and context is not None and context.slash_target is not None:
            if context.slash_target.kind == "skill" and not skill_tool_enabled:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前智能体未启用技能工具。",
                )
            if context.slash_target.kind == "scene" and not workspace_tools_enabled:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前智能体未启用工作区工具。",
                )

        if (
            self._resource_access is not None
            and definition is not None
            and definition.prompt_id
        ):
            allowed_prompt_ids = await self._resource_access.allowed_ids("system_prompt", access)
            if definition.prompt_id not in allowed_prompt_ids:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前组织未获得该智能体系统提示词的授权。",
                )

        skill_catalog, scene_catalog = await self._catalogs.resolve(scope)
        allowed_skill_grants: frozenset[str] | None = (
            await self._resource_access.allowed_ids("skill", access)
            if self._resource_access is not None
            else None
        )
        allowed_scene_grants: frozenset[str] | None = (
            await self._resource_access.allowed_ids("scene", access)
            if self._resource_access is not None
            else None
        )
        if not skill_tool_enabled:
            skill_catalog = _FilteredSkillCatalog(skill_catalog, frozenset())
        else:
            effective_skills: frozenset[str] | None = allowed_skill_grants
            if definition is not None and definition.skills_mode == "selected":
                selected = frozenset(definition.skill_asset_keys)
                effective_skills = (
                    selected if effective_skills is None else (effective_skills & selected)
                )
            if effective_skills is not None:
                skill_catalog = _FilteredSkillCatalog(skill_catalog, effective_skills)
        if not workspace_tools_enabled:
            scene_catalog = _EmptySceneCatalog()
        elif allowed_scene_grants is not None:
            scene_catalog = _FilteredSceneCatalog(scene_catalog, allowed_scene_grants)
        required_skill: SkillDocument | None = None
        if skill_tool_enabled and definition is not None and definition.startup_skill_asset_key:
            required_skill = await skill_catalog.get_skill_by_asset_key(
                definition.startup_skill_asset_key
            )
        shared = access.shared_ancestor_scopes()
        allowed_file_roots: frozenset[str] | None = (
            await self._resource_access.allowed_ids("files", access)
            if self._resource_access is not None
            else None
        )
        tenant_root_allowed = (
            allowed_file_roots is None
            or shared_root_id(access.tenant_id, "tenant", "") in allowed_file_roots
        )
        authorized_org_scopes = tuple(
            item
            for item in shared[1:]
            if allowed_file_roots is None
            or shared_root_id(access.tenant_id, "organization_unit", item.organization_unit_id)
            in allowed_file_roots
        )

        platform_snapshot = (
            await self._platform_config.get() if self._platform_config is not None else None
        )
        max_result_bytes = (
            platform_snapshot.conversation_runtime.business_data_max_tool_result_bytes
            if platform_snapshot is not None
            else self._business_data_max_result_bytes
        )

        data_tool: Tool | None = None
        if (
            self._data_sources is not None
            and self._data_mcp_client is not None
            and (allowed_tool_names is None or "query_business_data" in allowed_tool_names)
        ):
            try:
                selection = await self._data_sources.resolve(access)
            except ApplicationError as exc:
                logger.warning(
                    "Data-source capability unavailable tenant_id=%s error_kind=%s",
                    scope.tenant_id,
                    exc.kind.value,
                )
                selection = None
            if selection is not None:
                data_tool = build_business_data_tool(
                    selection,
                    self._data_sources,
                    self._data_mcp_client,
                    access,
                    max_result_bytes=max_result_bytes,
                )

        # Generic MCP tools
        mcp_tools: tuple[Tool, ...] = ()
        model_request_context: McpImageRequestContext | None = None
        session_vars = _session_variables(scope, access, context)
        if self._mcp_runtime is not None:
            allowed_mcp_ids: set[str] | None = None
            if definition is not None and definition.mcp_mode == "selected":
                allowed_mcp_ids = set(definition.mcp_tool_ids)
            image_store = McpImageStore(self._image_payload_manager or ImagePayloadManager())
            model_request_context = McpImageRequestContext(image_store)
            custom_vars: dict[str, object] = (
                dict(getattr(snapshot, "custom_variables", {})) if snapshot is not None else {}
            )
            combined_vars: dict[str, object] = {**custom_vars, **session_vars}
            resolved_mcp = await self._mcp_runtime.resolve(access)
            bound_mcp: list[Tool] = []
            for entry in resolved_mcp:
                if entry.server.profile == "business_data":
                    continue
                if allowed_mcp_ids is not None and entry.tool.id not in allowed_mcp_ids:
                    continue
                bound_mcp.append(
                    self._mcp_runtime.bind(
                        entry,
                        access,
                        image_store,
                        support_vision=resolved_model.model.support_vision,
                        vision_analyzer=(
                            None if resolved_model.model.support_vision else vision_analyzer
                        ),
                        variables=combined_vars,
                    )
                )
            mcp_tools = tuple(bound_mcp)

        # Subagent delegation tool (MainAgent only, single-level)
        delegate_agent_tool: Tool | None = None
        enabled_subagents: tuple[AgentDefinition, ...] = ()
        if (
            not is_subagent
            and active_record is not None
            and active_record.config.max_delegations > 0
            and self._subagent_executor is not None
            and (allowed_tool_names is None or "delegate_agent" in allowed_tool_names)
        ):
            enabled_subagents = tuple(
                child for child in active_record.subagent_definitions() if child.enabled
            )
            if enabled_subagents:
                delegate_agent_tool = delegate_tool(
                    self,
                    scope,
                    active_record,
                    self._subagent_executor,
                    subagents=enabled_subagents,
                    context=context,
                )

        readable_roots: list[str] = []
        if tenant_root_allowed:
            readable_roots.append("/workspace/tenant")
        readable_roots.extend(
            f"/workspace/organization-{index}"
            for index in range(1, len(authorized_org_scopes) + 1)
        )
        workspace_prompt = (
            WorkspacePromptContext(
                readable_roots=tuple(readable_roots),
                relative_path_root=readable_roots[-1],
            )
            if readable_roots
            else WorkspacePromptContext(
                readable_roots=(),
                relative_path_root="/workspace/empty",
            )
        )
        prompt = self._build_prompt(
            snapshot=snapshot,
            definition=definition,
            workspace_prompt=workspace_prompt,
            session_vars=session_vars,
            allowed_tool_names=allowed_tool_names,
            has_business_data=data_tool is not None,
            mcp_tools=mcp_tools,
            enabled_subagents=enabled_subagents,
            max_delegations=(
                0 if is_subagent else (active_record.config.max_delegations if active_record else 0)
            ),
        )

        auto_title_enabled = bool(
            not is_subagent
            and active_record is not None
            and active_record.config.main.auto_title_enabled
        )

        desired_compaction_max_output_tokens = (
            platform_snapshot.context_compaction.full_compaction_max_output_tokens
            if platform_snapshot is not None
            else self._compaction_max_output_tokens
        )
        compaction_model = getattr(resolved_model, "compaction_model", None)
        if compaction_model is not None:
            rebind_tokens = getattr(compaction_model, "with_max_output_tokens", None)
            if callable(rebind_tokens):
                compaction_model = rebind_tokens(desired_compaction_max_output_tokens)

        return ResolvedTurnCapabilities(
            model=resolved_model.model,
            compaction_model=compaction_model,
            prompt=prompt,
            workspace_backends=ReadOnlyWorkspaceBackends(
                tenant=self._workspace_backends(shared[0]) if tenant_root_allowed else None,
                organization=tuple(
                    self._workspace_backends(item) for item in authorized_org_scopes
                ),
            ),
            skill_catalog=skill_catalog,
            scene_catalog=scene_catalog,
            required_skill=required_skill,
            business_data_tool=data_tool,
            mcp_tools=mcp_tools,
            delegate_agent_tool=delegate_agent_tool,
            allowed_tool_names=allowed_tool_names,
            tool_runtime=self._tool_runtime,
            model_request_context=model_request_context,
            image_analyzer=vision_analyzer if not resolved_model.model.support_vision else None,
            title_model=None,
            auto_title_enabled=auto_title_enabled,
            agent_record=active_record,
            max_iterations=(
                definition.max_iterations if definition is not None else self._max_iterations
            ),
            ask_timeout_seconds=(
                platform_snapshot.conversation_runtime.ask_user_timeout_seconds
                if platform_snapshot is not None
                else self._ask_timeout_seconds
            ),
            micro_compact_policy=(
                platform_snapshot.context_compaction.to_micro_compact_policy()
                if platform_snapshot is not None
                else (
                    self._compaction_policy.micro_compact
                    if self._compaction_policy is not None
                    else None
                )
            ),
            compaction_policy=(
                platform_snapshot.context_compaction.to_compaction_policy()
                if platform_snapshot is not None
                else self._compaction_policy
            ),
            compaction_max_output_tokens=desired_compaction_max_output_tokens,
            compaction_policy_explicit=(
                platform_snapshot is not None or self._compaction_policy_explicit
            ),
        )

    async def supports_vision(self, scope: AgentScope) -> bool:
        return await self.supports_vision_for_context(scope)

    async def supports_vision_for_context(
        self,
        scope: AgentScope,
        *,
        agent_key: str = "",
        main_agent_id: str = "",
    ) -> bool:
        access = agent_access_scope(scope)
        record = await self.resolve_agent_record(
            scope,
            agent_key=agent_key,
            main_agent_id=main_agent_id,
        )
        if record is not None:
            allowed_model_ids: frozenset[str] | None = (
                await self._resource_access.allowed_ids("model", access)
                if self._resource_access is not None
                else None
            )
            main_model = await self._resolve_model(
                access,
                record.config.main.model_id,
                allowed_model_ids=allowed_model_ids,
                fallback_to_default=not bool(record.config.main.model_id),
            )
            if main_model is None:
                raise ZhizhiModelNotConfiguredError()
            if main_model.model.support_vision:
                return True
            if record.config.main.vision_model_id:
                vision_model = await self._resolve_model(
                    access,
                    record.config.main.vision_model_id,
                    allowed_model_ids=allowed_model_ids,
                    fallback_to_default=False,
                )
                if vision_model is not None and vision_model.model.support_vision:
                    return True
            return False
        snapshot = current_agent_snapshot(self._agent_snapshots)
        if snapshot is not None and any(
            r.tenant_id == access.tenant_id for r in getattr(snapshot, "records", ())
        ):
            return False
        resolved_model = await self._resolve_model(access, "", fallback_to_default=True)
        if resolved_model is None:
            raise ZhizhiModelNotConfiguredError()
        return resolved_model.model.support_vision

    async def _resolve_model(
        self,
        access: AccessScope,
        model_id: str,
        *,
        allowed_model_ids: frozenset[str] | None = None,
        fallback_to_default: bool = True,
    ) -> ZhizhiResolvedModel | None:
        allowed = allowed_model_ids
        if allowed is None and self._resource_access is not None:
            allowed = await self._resource_access.allowed_ids("model", access)
        if model_id:
            if allowed is not None and model_id not in allowed:
                return None
            by_id = getattr(self._models, "resolve_by_id", None)
            if by_id is not None:
                resolved: ZhizhiResolvedModel | None = await by_id(access, model_id)
                if resolved is not None:
                    return resolved
            if not fallback_to_default:
                return None
        fallback_resolved = await self._models.resolve(access)
        if (
            fallback_resolved is not None
            and allowed is not None
            and fallback_resolved.model_config_id
            and fallback_resolved.model_config_id not in allowed
        ):
            return None
        return fallback_resolved

    async def _allowed_agent_ids(self, access: AccessScope, snapshot: object) -> frozenset[str]:
        if self._resource_access is None:
            records = getattr(snapshot, "records", ())
            return frozenset(r.id for r in records)
        return await self._resource_access.allowed_ids("agent", access)

    async def _default_agent_id(self, access: AccessScope) -> str:
        if self._default_agent_resolver is None:
            return ""
        return await self._default_agent_resolver(access.tenant_id, access.organization_unit_ids)

    def _build_prompt(
        self,
        *,
        snapshot: object | None,
        definition: AgentDefinition | None,
        workspace_prompt: WorkspacePromptContext,
        session_vars: dict[str, str],
        allowed_tool_names: frozenset[str] | None,
        has_business_data: bool,
        mcp_tools: Sequence[Tool],
        enabled_subagents: Sequence[AgentDefinition],
        max_delegations: int,
    ) -> SystemPrompt:
        if snapshot is not None and definition is not None:
            prompts_map = getattr(snapshot, "prompts", {})
            fragments_map = getattr(snapshot, "fragments", {})
            custom_vars = getattr(snapshot, "custom_variables", {})
            prompt_def = prompts_map.get(definition.prompt_id)
            if prompt_def is not None and prompt_def.status == "active":
                tool_names = list(
                    allowed_tool_names
                    if allowed_tool_names is not None
                    else ("list", "read", "glob", "grep", "skill", "ask_user")
                )
                if has_business_data:
                    if "query_business_data" not in tool_names:
                        tool_names.append("query_business_data")
                elif "query_business_data" in tool_names:
                    tool_names.remove("query_business_data")
                if not enabled_subagents and "delegate_agent" in tool_names:
                    tool_names.remove("delegate_agent")
                tool_names.extend(tool.name for tool in mcp_tools)
                render_vars = {
                    key: _strip_boundary(value)
                    for key, value in session_vars.items()
                    if (var_def := VARIABLES_BY_KEY.get(key)) is not None
                    and var_def.prompt_allowed
                    and not var_def.generated
                }
                def _strip_nested(val: Any) -> Any:
                    if isinstance(val, str):
                        return _strip_boundary(val)
                    if isinstance(val, list):
                        return [_strip_nested(item) for item in val]
                    if isinstance(val, dict):
                        return {
                            (_strip_boundary(k) if isinstance(k, str) else k): _strip_nested(v)
                            for k, v in val.items()
                        }
                    return val

                clean_custom_vars = {
                    key: _strip_nested(value) for key, value in custom_vars.items()
                }
                render_vars["system.assistant_name"] = _strip_boundary(
                    definition.name or self._assistant_name
                )
                render_vars["system.language"] = _strip_boundary(self._language)
                render_vars["system.max_delegations"] = str(max_delegations)
                render_vars["system.available_subagents_text"] = json.dumps(
                    [
                        {
                            "agent_key": _strip_boundary(child.agent_key),
                            "name": _strip_boundary(child.name),
                            "description": _strip_boundary(child.description),
                        }
                        for child in enabled_subagents
                    ],
                    ensure_ascii=False,
                )
                try:
                    preview = render(
                        PromptWrite.model_validate(
                            prompt_def.model_dump(exclude={"id", "update_time"})
                        ),
                        fragments_map,
                        PromptRenderContext(
                            tool_names=tuple(dict.fromkeys(tool_names))[:128],
                            variables=render_vars,
                        ),
                        custom_variables=clean_custom_vars,
                        workspace_readable_roots=workspace_prompt.readable_roots,
                        workspace_relative_root=workspace_prompt.relative_path_root,
                    )
                except ValueError as exc:
                    logger.error(
                        "Dynamic prompt context validation failed for agent=%s: %s",
                        definition.agent_key,
                        exc,
                    )
                    raise ApplicationError(
                        ApplicationErrorKind.INTERNAL,
                        "智能体系统提示词渲染失败，请检查提示词配置。",
                    ) from exc
                else:
                    if not preview.errors and preview.full:
                        static_sections = (preview.static_text,) if preview.static_text else ()
                        dynamic_sections = (
                            (ZHIZHI_DYNAMIC_BOUNDARY, preview.dynamic_text)
                            if preview.dynamic_text
                            else (ZHIZHI_DYNAMIC_BOUNDARY,)
                        )
                        return SystemPrompt(
                            static_sections=static_sections,
                            dynamic_sections=dynamic_sections,
                            full=preview.full,
                        )
                    logger.error(
                        "Dynamic prompt rendering failed for agent=%s: %s",
                        definition.agent_key,
                        "; ".join(preview.errors),
                    )
                    raise ApplicationError(
                        ApplicationErrorKind.INTERNAL,
                        "智能体系统提示词渲染失败，请检查提示词配置。",
                    )
        return build_zhizhi_system_prompt(
            workspace=workspace_prompt,
            assistant_name=_strip_boundary(self._assistant_name),
            language=_strip_boundary(self._language),
        )


def _strip_boundary(value: str) -> str:
    while ZHIZHI_DYNAMIC_BOUNDARY in value:
        value = value.replace(ZHIZHI_DYNAMIC_BOUNDARY, "")
    return value


def _session_variables(
    scope: AgentScope,
    access: AccessScope,
    context: AgentContext | None,
) -> dict[str, str]:
    raw_auth = context.authorization.strip() if context is not None else ""
    token = raw_auth[7:].strip() if raw_auth.lower().startswith("bearer ") else raw_auth
    authorization = f"Bearer {token}" if token else ""
    leaf_org = scope.organization_path[-1] if scope.organization_path else None
    org_path_text = " / ".join(unit.display_name for unit in scope.organization_path)
    tenant_name = access.tenant_name or scope.tenant_code
    return {
        "session.group_id": context.conversation_id if context is not None else "",
        "session.user_id": scope.principal_id,
        "session.user_name": (
            context.user_name if context is not None and context.user_name else scope.principal_id
        ),
        "session.email": "",
        "session.tenant_id": scope.tenant_id,
        "session.tenant_code": scope.tenant_code,
        "session.tenant_name": tenant_name,
        "session.organization_id": access.organization_unit_id,
        "session.organization_code": leaf_org.external_key if leaf_org is not None else "",
        "session.organization_name": leaf_org.display_name if leaf_org is not None else "",
        "session.organization_path": org_path_text or tenant_name,
        "session.authorization": authorization,
        "session.authorization_token": token,
    }


def agent_access_scope(scope: AgentScope) -> AccessScope:
    """Build a read-only tenant and active organization scope."""

    return AccessScope(
        tenant_id=scope.tenant_id,
        tenant_storage_key=scope.tenant_storage_key,
        scope_type=(ScopeType.ORGANIZATION_UNIT if scope.organization_path else ScopeType.TENANT),
        organization_path=scope.organization_path,
        principal_id=scope.principal_id,
        principal_type=scope.principal_type,
    )


def _workspace_prompt(organization_depth: int) -> WorkspacePromptContext:
    organization_roots = tuple(
        f"/workspace/organization-{index}" for index in range(1, organization_depth + 1)
    )
    readable_roots = ("/workspace/tenant", *organization_roots)
    return WorkspacePromptContext(
        writable_roots=(),
        readable_roots=readable_roots,
        relative_path_root=readable_roots[-1],
        relative_path_description=(
            "Relative paths resolve under the active organization workspace."
        ),
        rules=(
            "All workspace paths are read-only.",
            "Use only the tenant and organization roots listed above.",
        ),
    )
