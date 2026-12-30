"""Scope-filtered Slash candidates for the embedded workbench."""

from __future__ import annotations

from typing import Any

from zhizhi import (
    AgentContext,
    MysqlSharedAssetRepository,
    SlashCandidate,
)
from zhizhi.provider import ZhizhiRuntimeProvider
from zhizhi.runtime_capabilities import agent_access_scope
from zhizhi.scope import AgentScope, AgentScopeResolver
from zhizhi_platform.agents.domain import ManagedAgentRecord
from zhizhi_platform.resource_access.repository import ResourceAccessRepository


class MysqlSlashCatalog:
    """List enabled shared assets while respecting active agent settings and resource grants."""

    def __init__(
        self,
        *,
        scopes: AgentScopeResolver,
        assets: MysqlSharedAssetRepository,
        provider: ZhizhiRuntimeProvider | None = None,
        store: Any = None,
        resource_access: ResourceAccessRepository | None = None,
    ) -> None:
        self._scopes = scopes
        self._assets = assets
        self._provider = provider
        self._store = store
        self._resource_access = resource_access

    async def list_skills(self, context: AgentContext) -> tuple[SlashCandidate, ...]:
        scope = await self._require_scope(context)
        record = await self._resolve_active_agent(scope, context)
        if record is not None:
            main = record.main_definition()
            allowed_tools = main.effective_builtin_tools(is_subagent=False)
            if "skill" not in allowed_tools or not record.config.main.slash_menu.show_skill:
                return ()
        allowed_keys: frozenset[str] | None = (
            frozenset(record.config.main.skill_asset_keys)
            if record is not None and record.config.main.skills_mode == "selected"
            else None
        )
        if self._resource_access is not None:
            granted = await self._resource_access.allowed_ids("skill", agent_access_scope(scope))
            allowed_keys = granted if allowed_keys is None else (allowed_keys & granted)
        assets = await self._assets.list_visible(scope, kind="skill")
        return tuple(
            SlashCandidate(
                kind="skill",
                asset_key=asset.asset_key,
                name=asset.name,
                description=asset.description,
            )
            for asset in assets
            if allowed_keys is None or asset.asset_key in allowed_keys
        )

    async def list_scenes(self, context: AgentContext) -> tuple[SlashCandidate, ...]:
        scope = await self._require_scope(context)
        record = await self._resolve_active_agent(scope, context)
        if record is not None:
            main = record.main_definition()
            allowed_tools = main.effective_builtin_tools(is_subagent=False)
            workspace_enabled = bool({"list", "read", "glob", "grep"} & allowed_tools)
            if not workspace_enabled or not record.config.main.slash_menu.show_scene:
                return ()
        allowed_keys: frozenset[str] | None = (
            await self._resource_access.allowed_ids("scene", agent_access_scope(scope))
            if self._resource_access is not None
            else None
        )
        return tuple(
            SlashCandidate(
                kind="scene",
                asset_key=asset.asset_key,
                name=asset.name,
                description=asset.description,
            )
            for asset in await self._assets.list_visible(scope, kind="scene")
            if allowed_keys is None or asset.asset_key in allowed_keys
        )

    async def _resolve_active_agent(
        self, scope: AgentScope, context: AgentContext
    ) -> ManagedAgentRecord | None:
        if self._provider is None:
            return None
        bound_main_agent_id = ""
        if (
            self._store is not None
            and context.conversation_scoped
            and context.conversation_id
        ):
            conv_id = self._provider.conversation_id(
                context.conversation_id,
                context.principal_id,
                tenant_code=context.tenant_code,
                principal_type=context.principal_type,
            )
            existing = await self._store.get_conversation(conv_id)
            principal = self._provider.principal_for(context.principal_id, context.principal_type)
            if (
                existing is not None
                and existing.owner == principal
                and isinstance(existing.metadata, dict)
            ):
                from zhizhi.service import _require_org_match

                _require_org_match(existing, context)
                zhizhi_meta = existing.metadata.get("zhizhi")
                if isinstance(zhizhi_meta, dict):
                    bound_main_agent_id = str(zhizhi_meta.get("main_agent_id") or "")
        return await self._provider.resolve_agent_record(
            scope,
            agent_key=context.agent_key,
            main_agent_id=bound_main_agent_id,
        )

    async def _require_scope(self, context: AgentContext) -> AgentScope:
        scope = await self._scopes.resolve(
            tenant_code=context.tenant_code,
            active_organization_unit_id=context.active_organization_unit_id,
            principal_id=context.principal_id,
            principal_type=context.principal_type,
        )
        if scope is None:
            from gewu_core.errors import ApplicationError, ApplicationErrorKind

            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT,
                "Tenant or active organization unit is invalid or inactive.",
            )
        return scope
