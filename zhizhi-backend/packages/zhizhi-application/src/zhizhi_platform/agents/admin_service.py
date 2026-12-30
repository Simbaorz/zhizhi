"""Admin CRUD, cloning, default-agent inheritance, and prompt preview for Zhizhi agents."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import db_now
from gewu_core.ids import new_entity_id
from zhizhi.assets import SharedAssetModel
from zhizhi_platform.agents.domain import (
    TOOL_GROUPS,
    DefaultAgentUpdate,
    MainAgentConfig,
    ManagedAgentClone,
    ManagedAgentConfig,
    ManagedAgentCreate,
    ManagedAgentRecord,
    ManagedAgentUpdate,
    SubAgentDefinition,
    _validate_main_vs_subagents,
)
from zhizhi_platform.agents.models import AgentModel, DefaultAgentModel
from zhizhi_platform.agents.repository import agent_record
from zhizhi_platform.audit import AdminAuditActor, AdminAuditWriter
from zhizhi_platform.iam.adapters.mysql.models import OrganizationUnitModel, TenantModel
from zhizhi_platform.iam.models import (
    AdminScopeRef,
    AdminScopeType,
    AdminSessionUser,
)
from zhizhi_platform.llm.adapters.mysql.models import LLMConfigModel
from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
from zhizhi_platform.prompt_management.catalog import VARIABLES
from zhizhi_platform.prompt_management.domain import PromptRenderContext, PromptWrite
from zhizhi_platform.prompt_management.models import SystemPromptModel
from zhizhi_platform.prompt_management.rendering import PromptPreview, render
from zhizhi_platform.prompt_management.repository import PromptRepository
from zhizhi_platform.resource_access.models import ResourceGrantModel
from zhizhi_platform.resource_access.repository import (
    ResourceAccessRepository,
    resolve_active_org_path,
)
from zhizhi_platform.variables import VariableRepository


class AgentAdminService:
    """Organization-scoped multi-agent management service."""

    def __init__(
        self,
        sessions: Callable[[], AsyncSession],
        resource_access: ResourceAccessRepository | None = None,
        audit: AdminAuditWriter | None = None,
    ) -> None:
        self.sessions = sessions
        self.resource_access = resource_access or ResourceAccessRepository(sessions)
        self.audit = audit

    def _can_view_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> bool:
        if user.is_super:
            return True
        codes = set(user.permission_codes_for_scope(scope))
        return bool(codes & {"llm.view", "llm.bindings.edit"})

    def _can_manage_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> bool:
        if user.is_super:
            return True
        codes = set(user.permission_codes_for_scope(scope))
        return "llm.bindings.edit" in codes

    def _require_view_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> None:
        if not self._can_view_scope(user, scope):
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN, "没有查看当前组织智能体配置的权限。"
            )

    def _require_manage_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> None:
        if not self._can_manage_scope(user, scope):
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN, "没有管理当前组织智能体配置的权限。"
            )

    async def _resolve_scope(
        self,
        session: AsyncSession,
        tenant_id: str,
        scope_type: str,
        organization_unit_id: str,
        *,
        allow_inactive: bool = False,
    ) -> AdminScopeRef:
        tenant = await session.get(TenantModel, tenant_id)
        if tenant is None or (not allow_inactive and tenant.status != "active"):
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "租户不存在或未启用。")
        if scope_type == "tenant":
            return AdminScopeRef(
                scope_type=AdminScopeType.TENANT,
                scope_tenant_id=tenant_id,
                scope_tenant_storage_key=tenant.storage_key,
            )
        path = await resolve_active_org_path(
            session, tenant_id, organization_unit_id, require_active=not allow_inactive
        )
        if not path:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "组织单元不存在或已停用。")
        return AdminScopeRef(
            scope_type=AdminScopeType.ORGANIZATION_UNIT,
            scope_tenant_id=tenant_id,
            scope_tenant_storage_key=tenant.storage_key,
            scope_organization_unit_id=organization_unit_id,
            scope_organization_path=path,
        )

    async def _validate_references(
        self,
        session: AsyncSession,
        user: AdminSessionUser,
        scope: AdminScopeRef,
        config: ManagedAgentConfig,
        *,
        retained_mcp_tool_ids: frozenset[str] = frozenset(),
        target_status: str = "active",
    ) -> None:
        allowed_models = await self.resource_access.effective_ids_for_scope(
            "model", scope, session=session
        )
        allowed_prompts = await self.resource_access.effective_ids_for_scope(
            "system_prompt", scope, session=session
        )
        allowed_mcp = await self.resource_access.effective_ids_for_scope(
            "mcp_tool", scope, session=session
        )
        enforce_strict = not user.is_super
        all_defs: tuple[MainAgentConfig | SubAgentDefinition, ...] = (
            config.main,
            *config.subagents,
        )
        model_ids = {item.model_id for item in all_defs} | {
            mid for mid in (config.main.vision_model_id, config.main.title_model_id) if mid
        }
        prompt_ids = {item.prompt_id for item in all_defs}

        existing_models = set(
            await session.scalars(
                select(LLMConfigModel.id).where(
                    LLMConfigModel.id.in_(model_ids),
                    LLMConfigModel.status == "active",
                )
            )
        )
        if model_ids - existing_models:
            raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "引用的模型不存在或未启用。")
        if (enforce_strict or allowed_models) and (model_ids - allowed_models):
            raise ApplicationError(ApplicationErrorKind.FORBIDDEN, "包含当前组织未获授权的模型。")

        existing_prompts = set(
            await session.scalars(
                select(SystemPromptModel.id)
                .where(
                    SystemPromptModel.id.in_(prompt_ids),
                    SystemPromptModel.status == "active",
                )
                .order_by(SystemPromptModel.id)
                .with_for_update()
            )
        )
        if prompt_ids - existing_prompts:
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT, "引用的系统提示词不存在或未启用。"
            )
        if (enforce_strict or allowed_prompts) and (prompt_ids - allowed_prompts):
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN, "包含当前组织未获授权的系统提示词。"
            )

        requested_mcp_all: set[str] = set()
        requested_skills_all: set[str] = set()
        for item in all_defs:
            if item.mcp_mode == "selected" and item.mcp_tool_ids:
                requested_mcp_all.update(item.mcp_tool_ids)
            if item.skills_mode == "selected" and item.skill_asset_keys:
                requested_skills_all.update(item.skill_asset_keys)
            if item.startup_skill_asset_key:
                requested_skills_all.add(item.startup_skill_asset_key)

        if requested_mcp_all:
            existing_all_mcp = set(
                await session.scalars(
                    select(McpToolModel.id).where(McpToolModel.id.in_(requested_mcp_all))
                )
            )
            if requested_mcp_all - existing_all_mcp:
                raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "引用的 MCP 工具不存在。")
            newly_requested_mcp = (
                set() if target_status != "active" else (requested_mcp_all - retained_mcp_tool_ids)
            )
            if newly_requested_mcp:
                active_mcp = set(
                    await session.scalars(
                        select(McpToolModel.id)
                        .join(McpServerModel, McpServerModel.id == McpToolModel.server_id)
                        .where(
                            McpToolModel.id.in_(newly_requested_mcp),
                            McpToolModel.enabled.is_(True),
                            McpToolModel.available.is_(True),
                            McpServerModel.status == "active",
                        )
                    )
                )
                if newly_requested_mcp - active_mcp:
                    raise ApplicationError(
                        ApplicationErrorKind.INVALID_INPUT, "引用的 MCP 工具未启用或不可用。"
                    )
            if (enforce_strict or allowed_mcp) and (requested_mcp_all - allowed_mcp):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "包含当前组织未获授权的 MCP 工具。"
                )

        if requested_skills_all:
            existing_skills = set(
                await session.scalars(
                    select(SharedAssetModel.asset_key).where(
                        SharedAssetModel.tenant_id == scope.scope_tenant_id,
                        SharedAssetModel.kind == "skill",
                        SharedAssetModel.status == "enabled",
                        SharedAssetModel.asset_key.in_(requested_skills_all),
                    )
                )
            )
            if requested_skills_all - existing_skills:
                raise ApplicationError(
                    ApplicationErrorKind.INVALID_INPUT, "引用的技能不存在或未启用。"
                )
            allowed_skills = await self.resource_access.effective_ids_for_scope(
                "skill", scope, session=session
            )
            if enforce_strict and (requested_skills_all - allowed_skills):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "包含当前组织未获授权的技能。"
                )

    async def page(self, user: AdminSessionUser, scope: AdminScopeRef) -> dict[str, Any]:
        async with self.sessions() as session:
            resolved_scope = await self._resolve_scope(
                session,
                scope.scope_tenant_id,
                scope.scope_type.value,
                scope.scope_organization_unit_id,
            )
            self._require_view_scope(user, resolved_scope)
            can_edit = self._can_manage_scope(user, resolved_scope)

            tenant_id = resolved_scope.scope_tenant_id
            org_ids = tuple(unit.id for unit in resolved_scope.scope_organization_path)
            org_names = {
                row.id: row.name
                for row in await session.scalars(
                    select(OrganizationUnitModel).where(
                        OrganizationUnitModel.tenant_id == tenant_id
                    )
                )
            }
            tenant = await session.get(TenantModel, tenant_id)
            tenant_name = tenant.tenant_name if tenant is not None else tenant_id

            all_rows = list(
                await session.scalars(
                    select(AgentModel)
                    .where(AgentModel.tenant_id == tenant_id)
                    .order_by(AgentModel.created_at, AgentModel.id)
                )
            )
            allowed_agent_ids = await self.resource_access.effective_ids_for_scope(
                "agent", resolved_scope, session=session
            )

            agents_payload: list[dict[str, Any]] = []
            for row in all_rows:
                rec = agent_record(row)
                is_owner = (
                    rec.owner_scope_type == resolved_scope.scope_type.value
                    and rec.owner_organization_unit_id == resolved_scope.scope_organization_unit_id
                )
                is_ancestor_owner = rec.owner_scope_type == "tenant" or (
                    rec.owner_organization_unit_id in org_ids
                )
                if not is_owner and not (is_ancestor_owner and rec.id in allowed_agent_ids):
                    continue
                owner_label = (
                    f"{tenant_name}（租户）"
                    if rec.owner_scope_type == "tenant"
                    else org_names.get(
                        rec.owner_organization_unit_id, rec.owner_organization_unit_id
                    )
                )
                agents_payload.append(
                    {
                        **rec.model_dump(mode="json"),
                        "owner_label": owner_label,
                        "is_owner": is_owner,
                        "granted_here": rec.id in allowed_agent_ids,
                        "can_edit": can_edit and is_owner,
                    }
                )

            # Default agent resolution (own + effective inherited)
            default_rows = list(
                await session.scalars(
                    select(DefaultAgentModel).where(DefaultAgentModel.tenant_id == tenant_id)
                )
            )
            defaults_by_key = {
                (row.scope_type, row.organization_unit_id): row for row in default_rows
            }
            own_default = defaults_by_key.get(
                (resolved_scope.scope_type.value, resolved_scope.scope_organization_unit_id)
            )
            effective_default_id = ""
            inherited_default_id = ""
            for unit_id in reversed(org_ids):
                row_def = defaults_by_key.get(("organization_unit", unit_id))
                if row_def is not None and row_def.agent_id:
                    if not effective_default_id:
                        effective_default_id = row_def.agent_id
                    if (
                        unit_id != resolved_scope.scope_organization_unit_id
                        and not inherited_default_id
                    ):
                        inherited_default_id = row_def.agent_id
            tenant_default = defaults_by_key.get(("tenant", ""))
            if tenant_default is not None and tenant_default.agent_id:
                if not effective_default_id:
                    effective_default_id = tenant_default.agent_id
                if (
                    resolved_scope.scope_type is AdminScopeType.ORGANIZATION_UNIT
                    and not inherited_default_id
                ):
                    inherited_default_id = tenant_default.agent_id

            # Selectable resource options
            allowed_model_ids = await self.resource_access.effective_ids_for_scope(
                "model", resolved_scope, session=session
            )
            allowed_prompt_ids = await self.resource_access.effective_ids_for_scope(
                "system_prompt", resolved_scope, session=session
            )
            allowed_mcp_ids = await self.resource_access.effective_ids_for_scope(
                "mcp_tool", resolved_scope, session=session
            )
            model_rows = list(
                await session.scalars(select(LLMConfigModel).order_by(LLMConfigModel.alias))
            )
            prompt_rows = list(
                await session.scalars(select(SystemPromptModel).order_by(SystemPromptModel.name))
            )
            servers_by_id = {
                row.id: row
                for row in await session.scalars(
                    select(McpServerModel).order_by(McpServerModel.name)
                )
            }
            tool_rows = list(
                await session.scalars(
                    select(McpToolModel).order_by(McpToolModel.server_id, McpToolModel.remote_name)
                )
            )
            skill_rows = list(
                await session.scalars(
                    select(SharedAssetModel)
                    .where(
                        SharedAssetModel.tenant_id == tenant_id,
                        SharedAssetModel.kind == "skill",
                        SharedAssetModel.status == "enabled",
                    )
                    .order_by(SharedAssetModel.name)
                )
            )

            allowed_skill_ids = await self.resource_access.effective_ids_for_scope(
                "skill", resolved_scope, session=session
            )
            enforce_strict = not user.is_super
            return {
                "scope": resolved_scope.model_dump(mode="json"),
                "can_edit": can_edit,
                "agents": agents_payload,
                "default_agent": {
                    "mode": "configured" if own_default is not None else "inherit",
                    "agent_id": own_default.agent_id if own_default is not None else "",
                    "effective_agent_id": effective_default_id,
                    "inherited_agent_id": inherited_default_id,
                    "version": own_default.version if own_default is not None else 0,
                },
                "options": {
                    "models": [
                        {
                            "id": row.id,
                            "name": row.display_name or row.alias,
                            "provider": row.provider,
                            "model_name": row.model_name,
                            "support_vision": bool(getattr(row, "support_vision", False)),
                            "status": row.status,
                        }
                        for row in model_rows
                        if (not enforce_strict and not allowed_model_ids)
                        or row.id in allowed_model_ids
                    ],
                    "prompts": [
                        {
                            "id": row.id,
                            "name": row.name,
                            "description": row.description,
                            "status": row.status,
                        }
                        for row in prompt_rows
                        if (not enforce_strict and not allowed_prompt_ids)
                        or row.id in allowed_prompt_ids
                    ],
                    "mcp_tools": [
                        {
                            "id": tool.id,
                            "name": tool.display_name or tool.custom_name or tool.name,
                            "model_name": tool.custom_name or tool.name,
                            "server_id": tool.server_id,
                            "server_name": servers_by_id[tool.server_id].name,
                            "enabled": (
                                tool.enabled
                                and tool.available
                                and servers_by_id[tool.server_id].status == "active"
                            ),
                        }
                        for tool in tool_rows
                        if tool.server_id in servers_by_id
                        and (
                            (not enforce_strict and not allowed_mcp_ids)
                            or tool.id in allowed_mcp_ids
                        )
                    ],
                    "skills": [
                        {
                            "asset_key": row.asset_key,
                            "name": row.name,
                            "description": row.description,
                        }
                        for row in skill_rows
                        if not enforce_strict or row.asset_key in allowed_skill_ids
                    ],
                    "tool_groups": [
                        {"key": key, "label": label, "tools": list(names)}
                        for key, label, names in TOOL_GROUPS
                    ],
                },
            }

    async def create(
        self,
        user: AdminSessionUser,
        tenant_id: str,
        payload: ManagedAgentCreate,
    ) -> ManagedAgentRecord:
        try:
            async with self.sessions() as session, session.begin():
                scope = await self._resolve_scope(
                    session, tenant_id, payload.scope_type, payload.organization_unit_id
                )
                self._require_manage_scope(user, scope)
                await self._validate_references(
                    session,
                    user,
                    scope,
                    payload.config,
                    target_status=payload.status,
                )
                now = db_now()
                row = AgentModel(
                    id=new_entity_id(),
                    tenant_id=tenant_id,
                    owner_scope_type=payload.scope_type,
                    owner_organization_unit_id=payload.organization_unit_id,
                    agent_key=payload.agent_key,
                    name=payload.name,
                    description=payload.description,
                    status=payload.status,
                    config=payload.config.model_dump(mode="json"),
                    version=1,
                    updated_by_admin_user_id=user.user.id,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                await session.flush()
                if payload.grant_to_owner:
                    session.add(
                        ResourceGrantModel(
                            id=new_entity_id(),
                            tenant_id=tenant_id,
                            scope_type=payload.scope_type,
                            organization_unit_id=payload.organization_unit_id,
                            resource_type="agent",
                            resource_id=row.id,
                            include_descendants=payload.include_descendants,
                            status="active",
                            version=1,
                        )
                    )
                await session.flush()
                created = agent_record(row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "智能体调用标识（agent_key）在当前租户下已存在。"
            ) from exc
        await self._audit(user, "agent.create", created.id, tenant_id=tenant_id)
        return created

    async def update(
        self,
        user: AdminSessionUser,
        agent_id: str,
        payload: ManagedAgentUpdate,
    ) -> ManagedAgentRecord:
        async with self.sessions() as session, session.begin():
            row = await session.get(AgentModel, agent_id, with_for_update=True)
            if row is None:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT, "智能体配置已被他人修改或不存在，请刷新后重试。"
                )
            scope = await self._resolve_scope(
                session,
                row.tenant_id,
                row.owner_scope_type,
                row.owner_organization_unit_id,
                allow_inactive=True,
            )
            self._require_manage_scope(user, scope)
            if row.version != payload.version:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT, "智能体配置已被他人修改或不存在，请刷新后重试。"
                )
            if payload.agent_key is not None and payload.agent_key != row.agent_key:
                raise ApplicationError(
                    ApplicationErrorKind.INVALID_INPUT, "智能体调用标识创建后不允许修改。"
                )
            try:
                _validate_main_vs_subagents(
                    main_id=row.id,
                    main_key=row.agent_key,
                    main_name=payload.name,
                    subagents=payload.config.subagents,
                )
            except ValueError as exc:
                raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, str(exc)) from exc
            if row.status == "active" and payload.status != "active":
                default_in_use = await session.scalar(
                    select(DefaultAgentModel.agent_id)
                    .where(DefaultAgentModel.agent_id == agent_id)
                    .with_for_update()
                )
                if default_in_use is not None:
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT,
                        "该智能体仍被设为默认智能体，请先切换默认智能体后再停用。",
                    )
            prior_config = ManagedAgentConfig.model_validate(row.config)
            retained_mcp: set[str] = set()
            if row.status == "active":
                prior_defs: tuple[MainAgentConfig | SubAgentDefinition, ...] = (
                    prior_config.main,
                    *prior_config.subagents,
                )
                for prior_def in prior_defs:
                    if prior_def.mcp_mode == "selected" and prior_def.mcp_tool_ids:
                        retained_mcp.update(prior_def.mcp_tool_ids)
            await self._validate_references(
                session,
                user,
                scope,
                payload.config,
                retained_mcp_tool_ids=frozenset(retained_mcp),
                target_status=payload.status,
            )
            row.name = payload.name
            row.description = payload.description
            row.status = payload.status
            row.config = payload.config.model_dump(mode="json")
            row.version += 1
            row.updated_by_admin_user_id = user.user.id
            row.updated_at = db_now()
            await session.flush()
            updated = agent_record(row)
        await self._audit(user, "agent.update", updated.id, tenant_id=updated.tenant_id)
        return updated

    async def clone(
        self,
        user: AdminSessionUser,
        source_agent_id: str,
        payload: ManagedAgentClone,
    ) -> ManagedAgentRecord:
        try:
            async with self.sessions() as session, session.begin():
                source = await session.get(AgentModel, source_agent_id)
                if source is None:
                    raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "源智能体不存在。")
                scope = await self._resolve_scope(
                    session, source.tenant_id, payload.scope_type, payload.organization_unit_id
                )
                self._require_manage_scope(user, scope)
                source_scope = await self._resolve_scope(
                    session,
                    source.tenant_id,
                    source.owner_scope_type,
                    source.owner_organization_unit_id,
                )
                if not self._can_view_scope(user, source_scope):
                    org_ids = tuple(unit.id for unit in scope.scope_organization_path)
                    is_ancestor_owner = source.owner_scope_type == "tenant" or (
                        source.owner_organization_unit_id in org_ids
                    )
                    allowed_agent_ids = await self.resource_access.effective_ids_for_scope(
                        "agent", scope, session=session
                    )
                    if not (is_ancestor_owner and source.id in allowed_agent_ids):
                        raise ApplicationError(
                            ApplicationErrorKind.FORBIDDEN, "没有克隆源智能体的权限。"
                        )
                parsed_config = ManagedAgentConfig.model_validate(source.config)
                if parsed_config.subagents:
                    parsed_config = parsed_config.model_copy(
                        update={
                            "subagents": tuple(
                                child.model_copy(update={"agent_id": new_entity_id()})
                                for child in parsed_config.subagents
                            )
                        }
                    )
                clone_name = payload.name.strip() or f"{source.name[:124]}（副本）"
                try:
                    _validate_main_vs_subagents(
                        main_id="",
                        main_key=payload.agent_key,
                        main_name=clone_name,
                        subagents=parsed_config.subagents,
                    )
                except ValueError as exc:
                    raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, str(exc)) from exc
                await self._validate_references(
                    session, user, scope, parsed_config, target_status=source.status
                )
                now = db_now()
                clone_row = AgentModel(
                    id=new_entity_id(),
                    tenant_id=source.tenant_id,
                    owner_scope_type=payload.scope_type,
                    owner_organization_unit_id=payload.organization_unit_id,
                    agent_key=payload.agent_key,
                    name=clone_name,
                    description=source.description,
                    status=source.status,
                    config=parsed_config.model_dump(mode="json"),
                    version=1,
                    updated_by_admin_user_id=user.user.id,
                    created_at=now,
                    updated_at=now,
                )
                session.add(clone_row)
                await session.flush()
                if payload.grant_to_owner and source.status == "active":
                    session.add(
                        ResourceGrantModel(
                            id=new_entity_id(),
                            tenant_id=source.tenant_id,
                            scope_type=payload.scope_type,
                            organization_unit_id=payload.organization_unit_id,
                            resource_type="agent",
                            resource_id=clone_row.id,
                            include_descendants=payload.include_descendants,
                            status="active",
                            version=1,
                        )
                    )
                await session.flush()
                created = agent_record(clone_row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "智能体调用标识（agent_key）在当前租户下已存在。"
            ) from exc
        await self._audit(user, "agent.clone", created.id, tenant_id=created.tenant_id)
        return created

    async def delete(self, user: AdminSessionUser, agent_id: str, version: int) -> None:
        async with self.sessions() as session, session.begin():
            row = await session.get(AgentModel, agent_id, with_for_update=True)
            if row is None:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT, "智能体配置已变更或不存在，请刷新后重试。"
                )
            scope = await self._resolve_scope(
                session,
                row.tenant_id,
                row.owner_scope_type,
                row.owner_organization_unit_id,
                allow_inactive=True,
            )
            self._require_manage_scope(user, scope)
            if row.version != version:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT, "智能体配置已变更或不存在，请刷新后重试。"
                )
            default_in_use = await session.scalar(
                select(DefaultAgentModel.agent_id)
                .where(DefaultAgentModel.agent_id == agent_id)
                .with_for_update()
            )
            if default_in_use is not None:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "该智能体仍被设为默认智能体，请先切换默认智能体。",
                )
            tenant_id = row.tenant_id
            await session.execute(
                delete(ResourceGrantModel).where(
                    ResourceGrantModel.resource_type == "agent",
                    ResourceGrantModel.resource_id == agent_id,
                )
            )
            await session.delete(row)
        await self._audit(user, "agent.delete", agent_id, tenant_id=tenant_id)

    async def save_default(
        self,
        user: AdminSessionUser,
        tenant_id: str,
        payload: DefaultAgentUpdate,
    ) -> dict[str, Any]:
        try:
            async with self.sessions() as session, session.begin():
                scope = await self._resolve_scope(
                    session, tenant_id, payload.scope_type, payload.organization_unit_id
                )
                self._require_manage_scope(user, scope)
                # Lock AgentModel before DefaultAgentModel to match update()/delete() and avoid ABBA deadlocks.
                target: AgentModel | None = None
                if payload.mode != "inherit" and payload.agent_id:
                    target = await session.get(AgentModel, payload.agent_id, with_for_update=True)
                existing = await session.get(
                    DefaultAgentModel,
                    (tenant_id, payload.scope_type, payload.organization_unit_id),
                    with_for_update=True,
                )
                if (existing is None and payload.version != 0) or (
                    existing is not None and existing.version != payload.version
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT, "默认智能体配置已变更，请刷新后重试。"
                    )
                if payload.mode == "inherit":
                    if existing is not None:
                        await session.delete(existing)
                    version = 0
                    saved_agent_id = ""
                else:
                    if payload.agent_id:
                        if target is None or target.tenant_id != tenant_id or target.status != "active":
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT, "所选默认智能体不存在或未启用。"
                            )
                        org_ids = tuple(unit.id for unit in scope.scope_organization_path)
                        is_owner = (
                            target.owner_scope_type == scope.scope_type.value
                            and target.owner_organization_unit_id == scope.scope_organization_unit_id
                        )
                        is_ancestor_owner = target.owner_scope_type == "tenant" or (
                            target.owner_organization_unit_id in org_ids
                        )
                        allowed_agent_ids = await self.resource_access.effective_ids_for_scope(
                            "agent", scope, session=session
                        )
                        if target.id not in allowed_agent_ids or (
                            not is_owner and not is_ancestor_owner
                        ):
                            raise ApplicationError(
                                ApplicationErrorKind.FORBIDDEN,
                                "所选默认智能体未获当前组织授权或不属于当前组织层级。",
                            )
                    if existing is None:
                        existing = DefaultAgentModel(
                            tenant_id=tenant_id,
                            scope_type=payload.scope_type,
                            organization_unit_id=payload.organization_unit_id,
                            agent_id=payload.agent_id,
                            version=1,
                            updated_by_admin_user_id=user.user.id,
                            updated_at=db_now(),
                        )
                        session.add(existing)
                    else:
                        existing.agent_id = payload.agent_id
                        existing.version += 1
                        existing.updated_by_admin_user_id = user.user.id
                        existing.updated_at = db_now()
                    await session.flush()
                    version = existing.version
                    saved_agent_id = existing.agent_id
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "默认智能体配置已变更，请刷新后重试。"
            ) from exc
        await self._audit(
            user,
            "agent.default.save",
            f"{payload.scope_type}:{payload.organization_unit_id or 'root'}",
            tenant_id=tenant_id,
        )
        return {
            "mode": payload.mode,
            "agent_id": saved_agent_id,
            "version": version,
        }

    async def preview_prompt(
        self,
        user: AdminSessionUser,
        agent_id: str,
        context: PromptRenderContext,
        *,
        prompt_id: str = "",
        subagent_key: str = "",
    ) -> PromptPreview:
        async with self.sessions() as session:
            row = await session.get(AgentModel, agent_id)
            if row is None:
                raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "智能体不存在。")
            scope = await self._resolve_scope(
                session,
                row.tenant_id,
                row.owner_scope_type,
                row.owner_organization_unit_id,
                allow_inactive=True,
            )
            allowed_preview = self._can_view_scope(user, scope)
            if not allowed_preview:
                active_grants = tuple(
                    await session.scalars(
                        select(ResourceGrantModel).where(
                            ResourceGrantModel.tenant_id == row.tenant_id,
                            ResourceGrantModel.resource_type == "agent",
                            ResourceGrantModel.resource_id == row.id,
                            ResourceGrantModel.status == "active",
                        )
                    )
                )
                for member in user.active_tenant_members():
                    if member.tenant_id != row.tenant_id:
                        continue
                    for grant_scope in member.granted_scopes:
                        try:
                            resolved_grant = await self._resolve_scope(
                                session,
                                row.tenant_id,
                                grant_scope.scope_type.value,
                                grant_scope.scope_organization_unit_id,
                            )
                        except ApplicationError as exc:
                            if exc.kind is ApplicationErrorKind.NOT_FOUND:
                                continue
                            raise
                        if not self._can_view_scope(user, resolved_grant):
                            continue
                        org_ids = tuple(unit.id for unit in resolved_grant.scope_organization_path)
                        is_ancestor_owner = row.owner_scope_type == "tenant" or (
                            row.owner_organization_unit_id in org_ids
                        )
                        if is_ancestor_owner:
                            allowed_ids = await self.resource_access.effective_ids_for_scope(
                                "agent", resolved_grant, session=session
                            )
                            if row.id in allowed_ids:
                                allowed_preview = True
                                break
                        # Also allow preview if the agent is explicitly granted to any
                        # descendant organization unit inside this admin's viewable scope.
                        for grant_row in active_grants:
                            if grant_row.scope_type != "organization_unit":
                                continue
                            unit_path = await resolve_active_org_path(
                                session, row.tenant_id, grant_row.organization_unit_id
                            )
                            if not unit_path:
                                continue
                            unit_scope = AdminScopeRef(
                                scope_type=AdminScopeType.ORGANIZATION_UNIT,
                                scope_tenant_id=row.tenant_id,
                                scope_organization_unit_id=grant_row.organization_unit_id,
                                scope_organization_path=unit_path,
                            )
                            if self._can_view_scope(user, unit_scope):
                                allowed_preview = True
                                break
                        if allowed_preview:
                            break
                    if allowed_preview:
                        break
            if not allowed_preview:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "没有预览该智能体系统提示词的权限。"
                )
            record = agent_record(row)
        requested_prompt_id = prompt_id.strip()
        requested_subagent_key = subagent_key.strip()
        target_prompt_id = record.config.main.prompt_id
        assistant_name = record.name
        max_delegations = str(record.config.max_delegations)
        target_def = record.main_definition()
        is_subagent = False
        if requested_subagent_key:
            matched_sub = next(
                (
                    sub
                    for sub in record.subagent_definitions()
                    if sub.agent_key == requested_subagent_key
                ),
                None,
            )
            if matched_sub is None or (
                requested_prompt_id and matched_sub.prompt_id != requested_prompt_id
            ):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "仅支持预览当前智能体已绑定的主或子智能体系统提示词。",
                )
            target_prompt_id = matched_sub.prompt_id
            assistant_name = matched_sub.name
            max_delegations = "0"
            target_def = matched_sub
            is_subagent = True
        elif requested_prompt_id and requested_prompt_id != record.config.main.prompt_id:
            matched_sub = next(
                (
                    sub
                    for sub in record.subagent_definitions()
                    if sub.prompt_id == requested_prompt_id
                ),
                None,
            )
            if matched_sub is None or (
                requested_prompt_id and matched_sub.prompt_id != requested_prompt_id
            ):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "仅支持预览当前智能体已绑定的主或子智能体系统提示词。",
                )
            target_prompt_id = matched_sub.prompt_id
            assistant_name = matched_sub.name
            max_delegations = "0"
            target_def = matched_sub
            is_subagent = True
        library = await PromptRepository(self.sessions).library()
        custom_vars = await VariableRepository(self.sessions).values()
        prompts_by_id = {p.id: p for p in library.prompts}
        prompt = prompts_by_id.get(target_prompt_id)
        if prompt is None or prompt.status != "active":
            raise ApplicationError(
                ApplicationErrorKind.NOT_FOUND, "智能体绑定的系统提示词不存在或未启用。"
            )
        fragments_by_id = {f.id: f for f in library.fragments}
        preview_vars = {
            var.key: (var.example or var.name)
            for var in VARIABLES
            if var.prompt_allowed and not var.generated
        }
        preview_vars["system.assistant_name"] = assistant_name
        preview_vars["system.max_delegations"] = max_delegations
        preview_vars.update(context.variables)
        tool_names = (
            context.tool_names
            if context.tool_names
            else tuple(sorted(target_def.effective_builtin_tools(is_subagent=is_subagent)))
        )
        effective_context = PromptRenderContext(
            variables=preview_vars,
            tool_names=tool_names,
            query_config_changed=context.query_config_changed,
            scene_read_available=context.scene_read_available,
        )
        return render(
            PromptWrite.model_validate(prompt.model_dump(exclude={"id", "update_time"})),
            fragments_by_id,
            effective_context,
            custom_variables=custom_vars,
        )

    async def _audit(
        self,
        user: AdminSessionUser,
        action: str,
        target_id: str,
        *,
        tenant_id: str | None = None,
    ) -> None:
        if self.audit is None:
            return
        await self.audit.write(
            actor=AdminAuditActor(
                admin_user_id=user.user.id,
                is_super=user.is_super,
            ),
            action=action,
            target_resource_type="agent",
            target_resource_id=target_id,
            target_tenant_id=tenant_id,
        )
