"""Unified resource grant administration on Zhizhi's arbitrary-depth organization tree."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gewu_core import ApplicationError, ApplicationErrorKind
from zhizhi_platform.audit import AdminAuditActor, AdminAuditWriter
from zhizhi_platform.data_source.repository import DataSourceModel
from zhizhi_platform.git.adapters.mysql.models import GitRepositoryModel
from zhizhi_platform.iam.adapters.mysql.models import OrganizationUnitModel, TenantModel
from zhizhi_platform.iam.models import AdminScopeRef, AdminSessionUser
from zhizhi_platform.llm.adapters.mysql.models import LLMConfigModel
from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
from zhizhi_platform.prompt_management.models import SystemPromptModel
from zhizhi_platform.resource_access.domain import (
    EXACT_NODE_ONLY_RESOURCE_TYPES,
    GLOBAL_RESOURCE_TYPES,
    ResourceGrant,
    ResourceType,
)
from zhizhi_platform.resource_access.models import GRANT_MODELS, ResourceGrantModel
from zhizhi_platform.resource_access.repository import (
    ResourceAccessRepository,
    grant_record,
    load_active_org_paths,
    resolve_active_org_path,
    shared_root_id,
)


class ResourceEntry(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    name: str
    subtitle: str = ""
    status: str = "active"
    group_name: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


class GrantTreeNode(BaseModel):
    model_config = ConfigDict(frozen=True)
    scope_type: Literal["tenant", "organization_unit"]
    organization_unit_id: str = ""
    parent_id: str | None = None
    name: str
    code: str = ""
    granted: bool = False
    include_descendants: bool = False
    inherited: bool = False
    version: int = 0


class GrantTreeSaveItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_type: Literal["tenant", "organization_unit"]
    organization_unit_id: str = ""
    granted: StrictBool
    include_descendants: StrictBool = False
    version: int | None = Field(default=None, ge=0)


class GrantTreeSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=64)
    resource_type: ResourceType
    resource_id: str = Field(min_length=1, max_length=128)
    nodes: list[GrantTreeSaveItem] = Field(default_factory=list, max_length=500)


class ResourceGrantAdminService:
    def __init__(
        self,
        sessions: Callable[[], AsyncSession],
        repository: ResourceAccessRepository | None = None,
        audit: AdminAuditWriter | None = None,
    ) -> None:
        self.sessions = sessions
        self.repository = repository or ResourceAccessRepository(sessions)
        self.audit = audit

    def _can_view_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> bool:
        if user.is_super:
            return True
        codes = set(user.permission_codes_for_scope(scope))
        return bool(codes & {"org.view", "org.manage"})

    def _can_manage_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> bool:
        if user.is_super:
            return True
        codes = set(user.permission_codes_for_scope(scope))
        return "org.manage" in codes

    def _require_view_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> None:
        if not self._can_view_scope(user, scope):
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN, "没有查看当前组织资源授权的权限。"
            )

    def _require_manage_scope(self, user: AdminSessionUser, scope: AdminScopeRef) -> None:
        if not self._can_manage_scope(user, scope):
            raise ApplicationError(
                ApplicationErrorKind.FORBIDDEN, "没有管理当前组织资源授权的权限。"
            )

    async def _require_resource_exists(
        self,
        session: AsyncSession,
        tenant_id: str,
        resource_type: ResourceType,
        resource_id: str,
        *,
        lock: bool = False,
    ) -> None:
        exists = False
        if resource_type == "model":
            exists = await session.get(LLMConfigModel, resource_id) is not None
        elif resource_type == "data_source":
            exists = await session.get(DataSourceModel, resource_id) is not None
        elif resource_type == "git":
            exists = await session.get(GitRepositoryModel, resource_id) is not None
        elif resource_type == "mcp_tool":
            exists = await session.get(McpToolModel, resource_id) is not None
        elif resource_type == "system_prompt":
            exists = (
                await session.get(SystemPromptModel, resource_id, with_for_update=lock) is not None
            )
        elif resource_type == "agent":
            from zhizhi_platform.agents.models import AgentModel

            row = await session.get(AgentModel, resource_id, with_for_update=lock)
            exists = row is not None and row.tenant_id == tenant_id
        elif resource_type in {"skill", "scene"}:
            from zhizhi.assets import SharedAssetModel

            row = await session.scalar(
                select(SharedAssetModel.id).where(
                    SharedAssetModel.tenant_id == tenant_id,
                    SharedAssetModel.kind == resource_type,
                    SharedAssetModel.asset_key == resource_id,
                    SharedAssetModel.status != "deleted",
                )
            )
            exists = row is not None
        elif resource_type == "files":
            valid_ids = {shared_root_id(tenant_id, "tenant", "")}
            active_paths = await load_active_org_paths(session, tenant_id)
            valid_ids.update(
                shared_root_id(tenant_id, "organization_unit", unit_id)
                for unit_id in active_paths
            )
            exists = resource_id in valid_ids
        if not exists:
            raise ApplicationError(
                ApplicationErrorKind.NOT_FOUND, "目标资源不存在或不属于当前租户。"
            )

    async def _require_non_super_org_resource_access(
        self,
        session: AsyncSession,
        user: AdminSessionUser,
        target: AdminScopeRef,
        resource_type: ResourceType,
        resource_id: str,
    ) -> None:
        if user.is_super or resource_type in GLOBAL_RESOURCE_TYPES:
            return
        tenant_scope = AdminScopeRef(
            scope_type="tenant",  # type: ignore[arg-type]
            scope_tenant_id=target.scope_tenant_id,
        )
        if resource_type == "files":
            manageable_ids: set[str] = set()
            if self._can_manage_scope(user, tenant_scope):
                manageable_ids.add(shared_root_id(target.scope_tenant_id, "tenant", ""))
            active_paths = await load_active_org_paths(session, target.scope_tenant_id)
            for unit_id, unit_path in active_paths.items():
                unit_scope = AdminScopeRef(
                    scope_type="organization_unit",  # type: ignore[arg-type]
                    scope_tenant_id=target.scope_tenant_id,
                    scope_organization_unit_id=unit_id,
                    scope_organization_path=unit_path,
                )
                if self._can_manage_scope(user, unit_scope):
                    manageable_ids.add(
                        shared_root_id(target.scope_tenant_id, "organization_unit", unit_id)
                    )
            if resource_id not in manageable_ids:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "无权授权超出当前管理范围的知识目录。"
                )
            return
        if resource_type == "agent":
            from zhizhi_platform.agents.models import AgentModel

            row = await session.get(AgentModel, resource_id)
            if row is None or row.tenant_id != target.scope_tenant_id:
                raise ApplicationError(
                    ApplicationErrorKind.NOT_FOUND, "目标资源不存在或不属于当前租户。"
                )
            owner_path = (
                await resolve_active_org_path(
                    session, row.tenant_id, row.owner_organization_unit_id
                )
                if row.owner_scope_type == "organization_unit"
                else ()
            )
            owner_scope = AdminScopeRef(
                scope_type=row.owner_scope_type,  # type: ignore[arg-type]
                scope_tenant_id=row.tenant_id,
                scope_organization_unit_id=row.owner_organization_unit_id,
                scope_organization_path=owner_path or (),
            )
            if self._can_manage_scope(user, owner_scope):
                return
            org_ids = tuple(unit.id for unit in target.scope_organization_path)
            is_ancestor_owner = row.owner_scope_type == "tenant" or (
                row.owner_organization_unit_id in org_ids
            )
            allowed = await self.repository.effective_ids_for_scope(
                "agent", target, session=session
            )
            if not (is_ancestor_owner and resource_id in allowed):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "无权授权未归属或未获授权的智能体。"
                )
            return
        if resource_type in {"skill", "scene"}:
            if self._can_manage_scope(user, tenant_scope):
                return
            allowed = await self.repository.effective_ids_for_scope(
                resource_type, target, session=session
            )
            if resource_id not in allowed:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN, "无权授权未获当前范围授权的技能或场景。"
                )

    async def _tenant_granted_global_ids(
        self,
        session: AsyncSession,
        tenant_id: str,
        resource_type: ResourceType,
        *,
        require_descendants: bool = False,
    ) -> frozenset[str]:
        stmt = select(ResourceGrantModel.resource_id).where(
            ResourceGrantModel.tenant_id == tenant_id,
            ResourceGrantModel.scope_type == "tenant",
            ResourceGrantModel.organization_unit_id == "",
            ResourceGrantModel.resource_type == resource_type,
            ResourceGrantModel.status == "active",
        )
        if require_descendants:
            stmt = stmt.where(ResourceGrantModel.include_descendants.is_(True))
        rows = await session.scalars(stmt)
        return frozenset(rows)

    async def _has_inheritable_ancestor_grant(
        self,
        session: AsyncSession,
        tenant_id: str,
        resource_type: ResourceType,
        resource_id: str,
        ancestor_unit_ids: Sequence[str],
    ) -> bool:
        from sqlalchemy import and_, or_

        clauses = [
            and_(
                ResourceGrantModel.scope_type == "tenant",
                ResourceGrantModel.organization_unit_id == "",
            )
        ]
        if ancestor_unit_ids:
            clauses.append(
                and_(
                    ResourceGrantModel.scope_type == "organization_unit",
                    ResourceGrantModel.organization_unit_id.in_(tuple(ancestor_unit_ids)),
                )
            )
        row = await session.scalar(
            select(ResourceGrantModel.id).where(
                ResourceGrantModel.tenant_id == tenant_id,
                ResourceGrantModel.resource_type == resource_type,
                ResourceGrantModel.resource_id == resource_id,
                ResourceGrantModel.status == "active",
                ResourceGrantModel.include_descendants.is_(True),
                or_(*clauses),
            )
        )
        return row is not None

    async def _require_target_scope(
        self, session: AsyncSession, tenant_id: str, scope_type: str, organization_unit_id: str
    ) -> AdminScopeRef:
        tenant = await session.get(TenantModel, tenant_id)
        if tenant is None or tenant.status != "active":
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "租户不存在或未启用。")
        if scope_type == "tenant":
            from zhizhi_platform.iam.models import AdminScopeType

            return AdminScopeRef(scope_type=AdminScopeType.TENANT, scope_tenant_id=tenant_id)
        path = await resolve_active_org_path(session, tenant_id, organization_unit_id)
        if not path:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "组织节点不存在或未启用。")
        from zhizhi_platform.iam.models import AdminScopeType

        return AdminScopeRef(
            scope_type=AdminScopeType.ORGANIZATION_UNIT,
            scope_tenant_id=tenant_id,
            scope_organization_unit_id=organization_unit_id,
            scope_organization_path=path,
        )

    async def _list_resources(
        self, session: AsyncSession, tenant_id: str, resource_type: ResourceType
    ) -> tuple[list[ResourceEntry], dict[str, str], list[str]]:
        mcp_tool_names: dict[str, str] = {}
        mcp_tool_unavailable_ids: list[str] = []
        if resource_type == "model":
            llm_rows = await session.scalars(select(LLMConfigModel).order_by(LLMConfigModel.alias))
            return (
                [
                    ResourceEntry(
                        id=row.id,
                        name=row.display_name or row.alias,
                        subtitle=f"{row.provider} · {row.model_name}",
                        status=row.status,
                    )
                    for row in llm_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type == "data_source":
            ds_rows = await session.scalars(
                select(DataSourceModel).order_by(DataSourceModel.source_key)
            )
            return (
                [
                    ResourceEntry(
                        id=row.id,
                        name=str(row.configuration.get("name") or row.source_key),
                        subtitle=row.source_key,
                        status=str(row.configuration.get("status") or "active"),
                    )
                    for row in ds_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type == "git":
            git_rows = await session.scalars(
                select(GitRepositoryModel).order_by(GitRepositoryModel.alias)
            )
            return (
                [
                    ResourceEntry(
                        id=row.id,
                        name=row.display_name or row.alias,
                        subtitle=row.repo_url,
                        status=row.status,
                    )
                    for row in git_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type == "mcp_tool":
            servers = {
                row.id: row
                for row in await session.scalars(
                    select(McpServerModel).order_by(McpServerModel.name)
                )
            }
            tools = await session.scalars(
                select(McpToolModel).order_by(McpToolModel.server_id, McpToolModel.remote_name)
            )
            entries: list[ResourceEntry] = []
            for tool in tools:
                server = servers.get(tool.server_id)
                if server is None:
                    continue
                model_name = tool.custom_name or tool.name
                mcp_tool_names[tool.id] = tool.display_name or model_name
                is_active = server.status == "active" and tool.enabled and tool.available
                if not is_active:
                    mcp_tool_unavailable_ids.append(tool.id)
                entries.append(
                    ResourceEntry(
                        id=tool.id,
                        name=tool.display_name or model_name,
                        subtitle=model_name,
                        status="active" if is_active else "inactive",
                        group_name=server.name,
                        extra={"server_id": server.id, "profile": server.profile},
                    )
                )
            return entries, mcp_tool_names, mcp_tool_unavailable_ids
        if resource_type == "system_prompt":
            prompt_rows = await session.scalars(
                select(SystemPromptModel).order_by(SystemPromptModel.name)
            )
            return (
                [
                    ResourceEntry(
                        id=row.id,
                        name=row.name,
                        subtitle=row.description,
                        status=row.status,
                    )
                    for row in prompt_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type in {"skill", "scene"}:
            from zhizhi.assets import SharedAssetModel

            asset_rows = await session.scalars(
                select(SharedAssetModel)
                .where(
                    SharedAssetModel.tenant_id == tenant_id,
                    SharedAssetModel.kind == resource_type,
                    SharedAssetModel.status != "deleted",
                )
                .order_by(SharedAssetModel.name)
            )
            return (
                [
                    ResourceEntry(
                        id=row.asset_key,
                        name=row.name,
                        subtitle=row.description,
                        status="active" if row.status == "enabled" else "inactive",
                    )
                    for row in asset_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type == "agent":
            from zhizhi_platform.agents.models import AgentModel

            agent_rows = await session.scalars(
                select(AgentModel)
                .where(AgentModel.tenant_id == tenant_id)
                .order_by(AgentModel.name)
            )
            return (
                [
                    ResourceEntry(
                        id=row.id,
                        name=row.name,
                        subtitle=row.agent_key,
                        status=row.status,
                    )
                    for row in agent_rows
                ],
                mcp_tool_names,
                mcp_tool_unavailable_ids,
            )
        if resource_type == "files":
            tenant = await session.get(TenantModel, tenant_id)
            active_paths = await load_active_org_paths(session, tenant_id)
            units = await session.scalars(
                select(OrganizationUnitModel)
                .where(
                    OrganizationUnitModel.tenant_id == tenant_id,
                    OrganizationUnitModel.status == "active",
                )
                .order_by(OrganizationUnitModel.sort_order, OrganizationUnitModel.name)
            )
            entries = []
            if tenant is not None:
                entries.append(
                    ResourceEntry(
                        id=shared_root_id(tenant_id, "tenant", ""),
                        name=f"{tenant.tenant_name or tenant.tenant_code}（租户知识根目录）",
                        subtitle="tenant",
                        status=tenant.status,
                    )
                )
            for unit in units:
                if unit.id not in active_paths:
                    continue
                entries.append(
                    ResourceEntry(
                        id=shared_root_id(tenant_id, "organization_unit", unit.id),
                        name=f"{unit.name or unit.external_key}（组织知识目录）",
                        subtitle=unit.external_key,
                        status=unit.status,
                    )
                )
            return entries, mcp_tool_names, mcp_tool_unavailable_ids
        return [], mcp_tool_names, mcp_tool_unavailable_ids

    async def page(
        self, user: AdminSessionUser, scope: AdminScopeRef, resource_type: ResourceType
    ) -> dict[str, Any]:
        async with self.sessions() as session:
            target = await self._require_target_scope(
                session,
                scope.scope_tenant_id,
                scope.scope_type.value,
                scope.scope_organization_unit_id,
            )
            self._require_view_scope(user, target)
            can_edit = self._can_manage_scope(user, target)
            resources, mcp_tool_names, mcp_tool_unavailable_ids = await self._list_resources(
                session, target.scope_tenant_id, resource_type
            )
            if not user.is_super:
                tenant_scope = AdminScopeRef(
                    scope_type="tenant",  # type: ignore[arg-type]
                    scope_tenant_id=target.scope_tenant_id,
                )
                if resource_type in GLOBAL_RESOURCE_TYPES:
                    allowed_global = await self.repository.effective_ids_for_scope(
                        resource_type, target, session=session
                    ) | await self._tenant_granted_global_ids(
                        session,
                        target.scope_tenant_id,
                        resource_type,
                        require_descendants=(not self._can_view_scope(user, tenant_scope)),
                    )
                    resources = [item for item in resources if item.id in allowed_global]
                    if resource_type == "mcp_tool":
                        mcp_tool_names = {
                            k: v for k, v in mcp_tool_names.items() if k in allowed_global
                        }
                        mcp_tool_unavailable_ids = [
                            i for i in mcp_tool_unavailable_ids if i in allowed_global
                        ]
                elif resource_type == "files":
                    viewable_roots: set[str] = set()
                    tenant_scope = AdminScopeRef(
                        scope_type="tenant",  # type: ignore[arg-type]
                        scope_tenant_id=target.scope_tenant_id,
                    )
                    if self._can_view_scope(user, tenant_scope):
                        viewable_roots.add(shared_root_id(target.scope_tenant_id, "tenant", ""))
                    active_paths = await load_active_org_paths(session, target.scope_tenant_id)
                    for unit_id, unit_path in active_paths.items():
                        unit_scope = AdminScopeRef(
                            scope_type="organization_unit",  # type: ignore[arg-type]
                            scope_tenant_id=target.scope_tenant_id,
                            scope_organization_unit_id=unit_id,
                            scope_organization_path=unit_path,
                        )
                        if self._can_view_scope(user, unit_scope):
                            viewable_roots.add(
                                shared_root_id(
                                    target.scope_tenant_id, "organization_unit", unit_id
                                )
                            )
                    viewable_roots |= await self.repository.effective_ids_for_scope(
                        "files", target, session=session
                    )
                    resources = [item for item in resources if item.id in viewable_roots]
                elif resource_type == "agent":
                    from zhizhi_platform.agents.models import AgentModel

                    agent_rows = {
                        r.id: r
                        for r in await session.scalars(
                            select(AgentModel).where(
                                AgentModel.tenant_id == target.scope_tenant_id
                            )
                        )
                    }
                    allowed_agents = await self.repository.effective_ids_for_scope(
                        "agent", target, session=session
                    )
                    active_paths = await load_active_org_paths(session, target.scope_tenant_id)
                    visible_agent_ids: set[str] = set(allowed_agents)
                    for ag_id, ag_row in agent_rows.items():
                        owner_path = (
                            active_paths.get(ag_row.owner_organization_unit_id, ())
                            if ag_row.owner_scope_type == "organization_unit"
                            else ()
                        )
                        owner_scope = AdminScopeRef(
                            scope_type=ag_row.owner_scope_type,  # type: ignore[arg-type]
                            scope_tenant_id=ag_row.tenant_id,
                            scope_organization_unit_id=ag_row.owner_organization_unit_id,
                            scope_organization_path=owner_path,
                        )
                        if self._can_view_scope(user, owner_scope):
                            visible_agent_ids.add(ag_id)
                    resources = [item for item in resources if item.id in visible_agent_ids]
                elif resource_type in {"skill", "scene"}:
                    tenant_scope = AdminScopeRef(
                        scope_type="tenant",  # type: ignore[arg-type]
                        scope_tenant_id=target.scope_tenant_id,
                    )
                    if not self._can_view_scope(user, tenant_scope):
                        allowed_assets = await self.repository.effective_ids_for_scope(
                            resource_type, target, session=session
                        )
                        resources = [item for item in resources if item.id in allowed_assets]
            tenant = await session.get(TenantModel, target.scope_tenant_id)
            units = {
                unit.id: unit
                for unit in await session.scalars(
                    select(OrganizationUnitModel).where(
                        OrganizationUnitModel.tenant_id == target.scope_tenant_id
                    )
                )
            }
            ancestor_ids = {unit.id for unit in target.scope_organization_path}
            rows = await session.scalars(
                select(ResourceGrantModel).where(
                    ResourceGrantModel.tenant_id == target.scope_tenant_id,
                    ResourceGrantModel.resource_type == resource_type,
                )
            )
            visible_resource_ids = {item.id for item in resources}
            grants: list[ResourceGrant] = []
            scope_labels: dict[str, str] = {}
            for row in rows:
                if not user.is_super and (
                    row.resource_id not in visible_resource_ids or row.status != "active"
                ):
                    continue
                if row.scope_type == "tenant" or row.organization_unit_id in ancestor_ids:
                    grant = grant_record(row)
                    grants.append(grant)
                    if row.scope_type == "tenant":
                        scope_labels[row.id] = (
                            (tenant.tenant_name or tenant.tenant_code) if tenant else "租户"
                        )
                    else:
                        unit = units.get(row.organization_unit_id)
                        scope_labels[row.id] = (
                            (unit.name or unit.external_key)
                            if unit is not None
                            else row.organization_unit_id
                        )
            return {
                "resources": resources,
                "grants": grants,
                "grant_scope_labels": scope_labels,
                "can_edit": can_edit,
                "mcp_tool_names": mcp_tool_names,
                "mcp_tool_unavailable_ids": mcp_tool_unavailable_ids,
            }

    async def save(self, user: AdminSessionUser, grant: ResourceGrant) -> ResourceGrant:
        try:
            async with self.sessions() as session, session.begin():
                target = await self._require_target_scope(
                    session, grant.tenant_id, grant.scope_type, grant.organization_unit_id
                )
                self._require_manage_scope(user, target)
                await self._require_resource_exists(
                    session, grant.tenant_id, grant.resource_type, grant.resource_id, lock=True
                )
                locked_rows = tuple(
                    await session.scalars(
                        select(ResourceGrantModel)
                        .where(
                            ResourceGrantModel.tenant_id == grant.tenant_id,
                            ResourceGrantModel.resource_type == grant.resource_type,
                            ResourceGrantModel.resource_id == grant.resource_id,
                        )
                        .order_by(ResourceGrantModel.id.asc())
                        .with_for_update()
                    )
                )
                rows_by_key = {
                    (item.scope_type, item.organization_unit_id): item for item in locked_rows
                }
                if not user.is_super and grant.resource_type in GLOBAL_RESOURCE_TYPES:
                    if grant.scope_type == "tenant":
                        raise ApplicationError(
                            ApplicationErrorKind.FORBIDDEN,
                            "仅超级管理员可向租户授予或修改平台级全局资源。",
                        )
                    tenant_scope = AdminScopeRef(
                        scope_type="tenant",  # type: ignore[arg-type]
                        scope_tenant_id=grant.tenant_id,
                    )
                    if self._can_manage_scope(user, tenant_scope):
                        tenant_allowed = await self._tenant_granted_global_ids(
                            session, grant.tenant_id, grant.resource_type
                        )
                    else:
                        tenant_allowed = await self.repository.effective_ids_for_scope(
                            grant.resource_type, target, session=session
                        ) | await self._tenant_granted_global_ids(
                            session,
                            grant.tenant_id,
                            grant.resource_type,
                            require_descendants=True,
                        )
                    if grant.resource_id not in tenant_allowed:
                        raise ApplicationError(
                            ApplicationErrorKind.FORBIDDEN,
                            "该平台级全局资源尚未授予当前租户或授权不可向下转授。",
                        )
                await self._require_non_super_org_resource_access(
                    session, user, target, grant.resource_type, grant.resource_id
                )
                existing = rows_by_key.get((grant.scope_type, grant.organization_unit_id))
                if existing is not None:
                    if grant.version != existing.version:
                        raise ApplicationError(
                            ApplicationErrorKind.CONFLICT, "授权记录已变更，请刷新后重试。"
                        )
                    if (
                        not user.is_super
                        and not existing.include_descendants
                        and grant.include_descendants
                        and grant.scope_type == "organization_unit"
                    ):
                        tenant_scope = AdminScopeRef(
                            scope_type="tenant",  # type: ignore[arg-type]
                            scope_tenant_id=grant.tenant_id,
                        )
                        if not self._can_manage_scope(user, tenant_scope):
                            # Org admins cannot amplify a non-inheritable grant pushed to them
                            # unless they own the agent in this org unit or a strict ancestor
                            # already granted it with include_descendants=True.
                            owns_agent_in_scope = False
                            if grant.resource_type == "agent":
                                from zhizhi_platform.agents.models import AgentModel

                                ag_row = await session.get(AgentModel, grant.resource_id)
                                owns_agent_in_scope = (
                                    ag_row is not None
                                    and ag_row.tenant_id == grant.tenant_id
                                    and ag_row.owner_scope_type == "organization_unit"
                                    and ag_row.owner_organization_unit_id
                                    == grant.organization_unit_id
                                )
                            if not owns_agent_in_scope:
                                ancestor_ids = tuple(
                                    unit.id for unit in target.scope_organization_path[:-1]
                                )
                                has_inheritable = await self._has_inheritable_ancestor_grant(
                                    session,
                                    grant.tenant_id,
                                    grant.resource_type,
                                    grant.resource_id,
                                    ancestor_ids,
                                )
                                if not has_inheritable:
                                    raise ApplicationError(
                                        ApplicationErrorKind.FORBIDDEN,
                                        "不能将不可向下继承的授权扩大为向下共享。",
                                    )
                    if (
                        not user.is_super
                        and grant.resource_type in GLOBAL_RESOURCE_TYPES
                        and grant.scope_type == "organization_unit"
                        and existing.status == "active"
                        and grant.status != "active"
                    ):
                        tenant_scope = AdminScopeRef(
                            scope_type="tenant",  # type: ignore[arg-type]
                            scope_tenant_id=grant.tenant_id,
                        )
                        if not self._can_manage_scope(user, tenant_scope):
                            ancestor_ids = tuple(
                                unit.id for unit in target.scope_organization_path[:-1]
                            )
                            if not await self._has_inheritable_ancestor_grant(
                                session,
                                grant.tenant_id,
                                grant.resource_type,
                                grant.resource_id,
                                ancestor_ids,
                            ):
                                raise ApplicationError(
                                    ApplicationErrorKind.FORBIDDEN,
                                    "无权停用上级下发的平台全局资源授权。",
                                )
                    was_active = existing.status == "active"
                    was_inheritable = existing.include_descendants
                    existing.include_descendants = grant.include_descendants
                    existing.status = grant.status
                    existing.version += 1
                    row = existing
                    if (
                        grant.scope_type == "tenant"
                        and grant.resource_type in GLOBAL_RESOURCE_TYPES
                        and grant.status != "active"
                    ):
                        for child in locked_rows:
                            if (
                                child.scope_type == "organization_unit"
                                and child.status == "active"
                            ):
                                child.status = "inactive"
                                child.version += 1
                    elif (
                        grant.scope_type == "organization_unit"
                        and was_active
                        and was_inheritable
                        and (grant.status != "active" or not grant.include_descendants)
                    ):
                        await self._cascade_revoke_descendant_org_grants(
                            session,
                            locked_rows,
                            grant.tenant_id,
                            grant.organization_unit_id,
                            delete_rows=False,
                        )
                else:
                    if grant.version:
                        raise ApplicationError(
                            ApplicationErrorKind.CONFLICT, "授权记录已变更，请刷新后重试。"
                        )
                    cls = GRANT_MODELS[grant.resource_type]
                    row = cls(
                        resource_type=grant.resource_type,
                        resource_id=grant.resource_id,
                        tenant_id=grant.tenant_id,
                        scope_type=grant.scope_type,
                        organization_unit_id=grant.organization_unit_id,
                        include_descendants=grant.include_descendants,
                        status=grant.status,
                        version=1,
                    )
                    session.add(row)
                await session.flush()
                saved = grant_record(row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "授权记录已存在，请刷新后重试。"
            ) from exc
        await self._audit(user, "resource_grant.save", f"{grant.resource_type}:{grant.resource_id}")
        return saved

    async def remove(self, user: AdminSessionUser, grant: ResourceGrant) -> None:
        async with self.sessions() as session, session.begin():
            target = await self._require_target_scope(
                session, grant.tenant_id, grant.scope_type, grant.organization_unit_id
            )
            self._require_manage_scope(user, target)
            locked_rows = tuple(
                await session.scalars(
                    select(ResourceGrantModel)
                    .where(
                        ResourceGrantModel.tenant_id == grant.tenant_id,
                        ResourceGrantModel.resource_type == grant.resource_type,
                        ResourceGrantModel.resource_id == grant.resource_id,
                    )
                    .order_by(ResourceGrantModel.id.asc())
                    .with_for_update()
                )
            )
            rows_by_key = {
                (item.scope_type, item.organization_unit_id): item for item in locked_rows
            }
            if not user.is_super and grant.resource_type in GLOBAL_RESOURCE_TYPES:
                if grant.scope_type == "tenant":
                    raise ApplicationError(
                        ApplicationErrorKind.FORBIDDEN,
                        "仅超级管理员可撤销租户级平台全局资源授权。",
                    )
                tenant_scope = AdminScopeRef(
                    scope_type="tenant",  # type: ignore[arg-type]
                    scope_tenant_id=grant.tenant_id,
                )
                if not self._can_manage_scope(user, tenant_scope):
                    ancestor_ids = tuple(unit.id for unit in target.scope_organization_path[:-1])
                    if not await self._has_inheritable_ancestor_grant(
                        session,
                        grant.tenant_id,
                        grant.resource_type,
                        grant.resource_id,
                        ancestor_ids,
                    ):
                        raise ApplicationError(
                            ApplicationErrorKind.FORBIDDEN,
                            "无权撤销上级下发的平台全局资源授权。",
                        )
            await self._require_non_super_org_resource_access(
                session, user, target, grant.resource_type, grant.resource_id
            )
            existing = rows_by_key.get((grant.scope_type, grant.organization_unit_id))
            if existing is None:
                return
            if grant.version != existing.version:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT, "授权记录已变更，请刷新后重试。"
                )
            was_active_inheritable = existing.status == "active" and existing.include_descendants
            await session.delete(existing)
            if grant.scope_type == "tenant" and grant.resource_type in GLOBAL_RESOURCE_TYPES:
                for child in locked_rows:
                    if child.scope_type == "organization_unit":
                        await session.delete(child)
            elif grant.scope_type == "organization_unit" and was_active_inheritable:
                await self._cascade_revoke_descendant_org_grants(
                    session,
                    locked_rows,
                    grant.tenant_id,
                    grant.organization_unit_id,
                    delete_rows=True,
                    deleted_row_id=existing.id,
                )
        await self._audit(
            user, "resource_grant.delete", f"{grant.resource_type}:{grant.resource_id}"
        )

    async def tree(
        self,
        user: AdminSessionUser,
        tenant_id: str,
        resource_type: ResourceType,
        resource_id: str,
    ) -> dict[str, Any]:
        async with self.sessions() as session:
            target = await self._require_target_scope(session, tenant_id, "tenant", "")
            self._require_view_scope(user, target)
            await self._require_resource_exists(session, tenant_id, resource_type, resource_id)
            can_edit = self._can_manage_scope(user, target)
            if not user.is_super and resource_type in GLOBAL_RESOURCE_TYPES:
                tenant_allowed = await self._tenant_granted_global_ids(
                    session, tenant_id, resource_type
                )
                if resource_id not in tenant_allowed:
                    raise ApplicationError(
                        ApplicationErrorKind.FORBIDDEN,
                        "该平台级全局资源尚未授予当前租户。",
                    )
            tenant = await session.get(TenantModel, tenant_id)
            assert tenant is not None
            active_paths = await load_active_org_paths(session, tenant_id)
            units = tuple(
                unit
                for unit in await session.scalars(
                    select(OrganizationUnitModel)
                    .where(
                        OrganizationUnitModel.tenant_id == tenant_id,
                        OrganizationUnitModel.status == "active",
                    )
                    .order_by(OrganizationUnitModel.sort_order, OrganizationUnitModel.name)
                )
                if unit.id in active_paths
            )
            grants = tuple(
                await session.scalars(
                    select(ResourceGrantModel).where(
                        ResourceGrantModel.tenant_id == tenant_id,
                        ResourceGrantModel.resource_type == resource_type,
                        ResourceGrantModel.resource_id == resource_id,
                        ResourceGrantModel.status == "active",
                    )
                )
            )
            by_scope = {(row.scope_type, row.organization_unit_id): row for row in grants}
            tenant_grant = by_scope.get(("tenant", ""))
            tenant_inherited = (
                tenant_grant is not None
                and tenant_grant.include_descendants
                and resource_type not in EXACT_NODE_ONLY_RESOURCE_TYPES
            )
            unit_by_id = {u.id: u for u in units}

            def is_inherited_for_unit(unit_id: str) -> bool:
                if tenant_inherited:
                    return True
                if resource_type in EXACT_NODE_ONLY_RESOURCE_TYPES:
                    return False
                cur = unit_by_id.get(unit_id)
                seen: set[str] = set()
                while cur is not None and cur.parent_id is not None:
                    if cur.parent_id in seen:
                        break
                    seen.add(cur.parent_id)
                    parent_grant = by_scope.get(("organization_unit", cur.parent_id))
                    if parent_grant is not None and parent_grant.include_descendants:
                        return True
                    cur = unit_by_id.get(cur.parent_id)
                return False

            nodes = [
                GrantTreeNode(
                    scope_type="tenant",
                    organization_unit_id="",
                    parent_id=None,
                    name=tenant.tenant_name or tenant.tenant_code,
                    code=tenant.tenant_code,
                    granted=tenant_grant is not None,
                    include_descendants=(
                        tenant_grant.include_descendants if tenant_grant is not None else False
                    ),
                    inherited=False,
                    version=tenant_grant.version if tenant_grant is not None else 0,
                )
            ]
            for unit in units:
                row = by_scope.get(("organization_unit", unit.id))
                nodes.append(
                    GrantTreeNode(
                        scope_type="organization_unit",
                        organization_unit_id=unit.id,
                        parent_id=unit.parent_id,
                        name=unit.name or unit.external_key,
                        code=unit.external_key,
                        granted=row is not None,
                        include_descendants=row.include_descendants if row is not None else False,
                        inherited=is_inherited_for_unit(unit.id),
                        version=row.version if row is not None else 0,
                    )
                )
            return {
                "tenant_id": tenant_id,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "can_edit": can_edit,
                "supports_descendants": resource_type not in EXACT_NODE_ONLY_RESOURCE_TYPES,
                "nodes": [node.model_dump() for node in nodes],
            }

    async def save_tree(
        self, user: AdminSessionUser, request: GrantTreeSaveRequest
    ) -> dict[str, Any]:
        try:
            async with self.sessions() as session, session.begin():
                target = await self._require_target_scope(session, request.tenant_id, "tenant", "")
                self._require_manage_scope(user, target)
                await self._require_resource_exists(
                    session,
                    request.tenant_id,
                    request.resource_type,
                    request.resource_id,
                    lock=True,
                )
                await self._require_non_super_org_resource_access(
                    session, user, target, request.resource_type, request.resource_id
                )
                seen_keys: set[tuple[str, str]] = set()
                org_ids_to_check: set[str] = set()
                for item in request.nodes:
                    key = (item.scope_type, item.organization_unit_id)
                    if key in seen_keys:
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT, "授权树节点不能重复。"
                        )
                    seen_keys.add(key)
                    if item.scope_type == "tenant" and item.organization_unit_id:
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT, "租户节点不能指定组织 ID。"
                        )
                    if item.scope_type == "organization_unit":
                        if not item.organization_unit_id:
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT, "组织节点缺少组织 ID。"
                            )
                        org_ids_to_check.add(item.organization_unit_id)
                if org_ids_to_check:
                    active_paths = await load_active_org_paths(session, request.tenant_id)
                    if org_ids_to_check - set(active_paths):
                        raise ApplicationError(
                            ApplicationErrorKind.NOT_FOUND, "存在无效或已停用的组织节点。"
                        )
                existing_rows = {
                    (row.scope_type, row.organization_unit_id): row
                    for row in await session.scalars(
                        select(ResourceGrantModel)
                        .where(
                            ResourceGrantModel.tenant_id == request.tenant_id,
                            ResourceGrantModel.resource_type == request.resource_type,
                            ResourceGrantModel.resource_id == request.resource_id,
                        )
                        .order_by(ResourceGrantModel.id.asc())
                        .with_for_update()
                    )
                }
                existing_tenant = existing_rows.get(("tenant", ""))
                tenant_active = existing_tenant is not None and existing_tenant.status == "active"
                tenant_node_req = next(
                    (item for item in request.nodes if item.scope_type == "tenant"), None
                )
                tenant_will_be_active = (
                    tenant_node_req.granted if tenant_node_req is not None else tenant_active
                )
                if request.resource_type in GLOBAL_RESOURCE_TYPES:
                    if not user.is_super:
                        for item in request.nodes:
                            if item.scope_type == "tenant":
                                if (
                                    existing_tenant is not None
                                    and existing_tenant.status != "active"
                                    and not item.granted
                                ):
                                    raise ApplicationError(
                                        ApplicationErrorKind.FORBIDDEN,
                                        "仅超级管理员可删除平台级全局资源的租户授权记录。",
                                    )
                                desired_desc = (
                                    False
                                    if request.resource_type in EXACT_NODE_ONLY_RESOURCE_TYPES
                                    else item.include_descendants
                                )
                                current_desc = (
                                    existing_tenant.include_descendants
                                    if existing_tenant is not None and tenant_active
                                    else False
                                )
                                if item.granted != tenant_active or (
                                    item.granted and desired_desc != current_desc
                                ):
                                    raise ApplicationError(
                                        ApplicationErrorKind.FORBIDDEN,
                                        "仅超级管理员可变更平台级全局资源的租户授权。",
                                    )
                            elif item.granted and not tenant_active:
                                raise ApplicationError(
                                    ApplicationErrorKind.FORBIDDEN,
                                    "该平台级全局资源尚未授予当前租户，不能向子组织转授。",
                                )
                    elif not tenant_will_be_active and not tenant_active:
                        if any(
                            item.scope_type == "organization_unit" and item.granted
                            for item in request.nodes
                        ):
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT,
                                "请先为租户授予该平台级全局资源，再向子组织转授。",
                            )
                cascade_revoke_org_grants = (
                    request.resource_type in GLOBAL_RESOURCE_TYPES and not tenant_will_be_active
                )
                for item in request.nodes:
                    node_key: tuple[str, str] = (item.scope_type, item.organization_unit_id)
                    existing = existing_rows.get(node_key)
                    if item.version is not None:
                        expected_version = existing.version if existing is not None else 0
                        if item.version != expected_version:
                            raise ApplicationError(
                                ApplicationErrorKind.CONFLICT,
                                "授权记录已变更，请刷新后重试。",
                            )
                    if cascade_revoke_org_grants and item.scope_type == "organization_unit":
                        if existing is not None:
                            await session.delete(existing)
                        continue
                    if item.granted:
                        validated = ResourceGrant(
                            resource_type=request.resource_type,
                            resource_id=request.resource_id,
                            tenant_id=request.tenant_id,
                            scope_type=item.scope_type,
                            organization_unit_id=item.organization_unit_id,
                            include_descendants=(
                                False
                                if request.resource_type in EXACT_NODE_ONLY_RESOURCE_TYPES
                                else item.include_descendants
                            ),
                        )
                        if existing is not None:
                            if (
                                existing.include_descendants != validated.include_descendants
                                or existing.status != "active"
                            ):
                                existing.include_descendants = validated.include_descendants
                                existing.status = "active"
                                existing.version += 1
                        else:
                            cls = GRANT_MODELS[request.resource_type]
                            session.add(
                                cls(
                                    resource_type=validated.resource_type,
                                    resource_id=validated.resource_id,
                                    tenant_id=validated.tenant_id,
                                    scope_type=validated.scope_type,
                                    organization_unit_id=validated.organization_unit_id,
                                    include_descendants=validated.include_descendants,
                                    status="active",
                                    version=1,
                                )
                            )
                    elif existing is not None:
                        await session.delete(existing)
                if cascade_revoke_org_grants:
                    requested_keys: set[tuple[str, str]] = {
                        (item.scope_type, item.organization_unit_id) for item in request.nodes
                    }
                    for existing_key, row in existing_rows.items():
                        if existing_key[0] == "organization_unit" and existing_key not in requested_keys:
                            await session.delete(row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "授权记录已变更，请刷新后重试。"
            ) from exc
        await self._audit(
            user,
            "resource_grant.save_tree",
            f"{request.resource_type}:{request.resource_id}",
        )
        return await self.tree(user, request.tenant_id, request.resource_type, request.resource_id)

    async def _cascade_revoke_descendant_org_grants(
        self,
        session: AsyncSession,
        locked_rows: tuple[ResourceGrantModel, ...],
        tenant_id: str,
        revoked_unit_id: str,
        *,
        delete_rows: bool,
        deleted_row_id: str = "",
    ) -> None:
        units = tuple(
            await session.scalars(
                select(OrganizationUnitModel).where(OrganizationUnitModel.tenant_id == tenant_id)
            )
        )
        parent_by_id = {u.id: u.parent_id for u in units}
        children_by_parent: dict[str | None, list[str]] = {}
        for u in units:
            children_by_parent.setdefault(u.parent_id, []).append(u.id)
        descendants: set[str] = set()
        stack = list(children_by_parent.get(revoked_unit_id, ()))
        while stack:
            current = stack.pop()
            if current in descendants:
                continue
            descendants.add(current)
            stack.extend(children_by_parent.get(current, ()))
        if not descendants:
            return
        active_inheritable_tenant = any(
            row.id != deleted_row_id
            and row.scope_type == "tenant"
            and row.status == "active"
            and row.include_descendants
            for row in locked_rows
        )
        if active_inheritable_tenant:
            return
        active_inheritable_units = {
            row.organization_unit_id
            for row in locked_rows
            if row.id != deleted_row_id
            and row.scope_type == "organization_unit"
            and row.status == "active"
            and row.include_descendants
            and row.organization_unit_id != revoked_unit_id
        }

        def has_other_inheritable_ancestor(unit_id: str) -> bool:
            cur = parent_by_id.get(unit_id)
            seen: set[str] = set()
            while cur is not None and cur not in seen:
                seen.add(cur)
                if cur in active_inheritable_units:
                    return True
                cur = parent_by_id.get(cur)
            return False

        for child in locked_rows:
            if (
                child.id == deleted_row_id
                or child.scope_type != "organization_unit"
                or child.organization_unit_id not in descendants
            ):
                continue
            if has_other_inheritable_ancestor(child.organization_unit_id):
                continue
            if delete_rows:
                await session.delete(child)
            elif child.status == "active":
                child.status = "inactive"
                child.version += 1

    async def _audit(self, user: AdminSessionUser, action: str, target_id: str) -> None:
        if self.audit is None:
            return
        await self.audit.write(
            actor=AdminAuditActor(
                admin_user_id=user.user.id,
                is_super=user.is_super,
            ),
            action=action,
            target_resource_type="resource_grant",
            target_resource_id=target_id,
        )
