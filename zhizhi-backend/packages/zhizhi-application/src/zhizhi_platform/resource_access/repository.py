"""Portable, request-time authorization reads on Zhizhi's arbitrary-depth org tree."""

import hashlib
from collections.abc import Callable, Sequence
from contextlib import nullcontext

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zhizhi_platform.iam.adapters.mysql.models import OrganizationUnitModel, TenantModel
from zhizhi_platform.iam.errors import PermissionDeniedError
from zhizhi_platform.iam.identity import AccessScope, OrganizationUnitRef, ScopeType
from zhizhi_platform.iam.models import AdminScopeRef
from zhizhi_platform.resource_access.domain import ResourceGrant, ResourceType
from zhizhi_platform.resource_access.models import ResourceGrantModel


def shared_root_id(tenant_id: str, scope_type: str, organization_unit_id: str = "") -> str:
    return hashlib.sha256(f"{tenant_id}/{scope_type}/{organization_unit_id}".encode()).hexdigest()


def grant_record(row: ResourceGrantModel) -> ResourceGrant:
    return ResourceGrant(
        id=row.id,
        resource_type=row.resource_type,  # type: ignore[arg-type]
        resource_id=row.resource_id,
        tenant_id=row.tenant_id,
        scope_type=row.scope_type,  # type: ignore[arg-type]
        organization_unit_id=row.organization_unit_id,
        include_descendants=row.include_descendants,
        status=row.status,  # type: ignore[arg-type]
        version=row.version,
        created_at=row.create_time,
        updated_at=row.update_time,
    )


def _build_org_path(
    by_id: dict[str, OrganizationUnitModel],
    organization_unit_id: str,
    *,
    require_active: bool = True,
) -> tuple[OrganizationUnitRef, ...] | None:
    if not organization_unit_id:
        return ()
    chain: list[OrganizationUnitRef] = []
    seen: set[str] = set()
    current_id: str | None = organization_unit_id
    while current_id is not None:
        if current_id in seen:
            return None
        seen.add(current_id)
        node = by_id.get(current_id)
        if node is None or (require_active and node.status != "active"):
            return None
        chain.append(
            OrganizationUnitRef(
                id=node.id,
                external_key=node.external_key,
                name=node.name,
                unit_type=node.unit_type,
                storage_key=node.storage_key,
            )
        )
        current_id = node.parent_id
    chain.reverse()
    return tuple(chain)


async def load_active_org_paths(
    session: AsyncSession,
    tenant_id: str,
) -> dict[str, tuple[OrganizationUnitRef, ...]]:
    """Load all org units for tenant_id once and return active root->leaf paths by org ID."""
    rows = tuple(
        await session.scalars(
            select(OrganizationUnitModel).where(OrganizationUnitModel.tenant_id == tenant_id)
        )
    )
    by_id = {row.id: row for row in rows}
    paths: dict[str, tuple[OrganizationUnitRef, ...]] = {}
    for unit_id, row in by_id.items():
        if row.status != "active":
            continue
        path = _build_org_path(by_id, unit_id, require_active=True)
        if path:
            paths[unit_id] = path
    return paths


async def resolve_active_org_path(
    session: AsyncSession,
    tenant_id: str,
    organization_unit_id: str,
    *,
    require_active: bool = True,
) -> tuple[OrganizationUnitRef, ...] | None:
    """Resolve root->leaf organization path inside tenant_id, or None if invalid/inactive."""
    if not organization_unit_id:
        return ()
    rows = tuple(
        await session.scalars(
            select(OrganizationUnitModel).where(OrganizationUnitModel.tenant_id == tenant_id)
        )
    )
    by_id = {row.id: row for row in rows}
    return _build_org_path(by_id, organization_unit_id, require_active=require_active)


async def _effective_grant_scope(
    session: AsyncSession,
    tenant_id: str,
    scope_type: str,
    organization_unit_id: str,
) -> AccessScope | None:
    tenant = await session.get(TenantModel, tenant_id)
    if tenant is None or tenant.status != "active":
        return None
    if scope_type == "tenant":
        return AccessScope(
            tenant_id=tenant_id,
            tenant_storage_key=tenant.storage_key,
            scope_type=ScopeType.TENANT,
            tenant_name=tenant.tenant_name,
        )
    path = await resolve_active_org_path(session, tenant_id, organization_unit_id)
    if not path:
        return None
    return AccessScope(
        tenant_id=tenant_id,
        tenant_storage_key=tenant.storage_key,
        scope_type=ScopeType.ORGANIZATION_UNIT,
        organization_path=path,
        tenant_name=tenant.tenant_name,
    )


class ResourceAccessRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def is_scope_active(
        self, scope: AccessScope, *, session: AsyncSession | None = None
    ) -> bool:
        """Recheck trusted organization activation before an external tool call."""
        session_ctx = self.sessions() if session is None else nullcontext(session)
        async with session_ctx as active_session:
            tenant = await active_session.get(TenantModel, scope.tenant_id)
            if tenant is None or tenant.status != "active":
                return False
            if scope.scope_type is ScopeType.TENANT:
                return True
            path = await resolve_active_org_path(
                active_session, scope.tenant_id, scope.organization_unit_id
            )
            if not path:
                return False
            return tuple(unit.id for unit in path) == scope.organization_unit_ids

    async def effective_ids_for_scope(
        self,
        kind: ResourceType,
        scope: AdminScopeRef,
        *,
        session: AsyncSession | None = None,
    ) -> frozenset[str]:
        session_ctx = self.sessions() if session is None else nullcontext(session)
        async with session_ctx as active_session:
            actor = await _effective_grant_scope(
                active_session,
                scope.scope_tenant_id,
                scope.scope_type.value,
                scope.scope_organization_unit_id,
            )
            if actor is None:
                return frozenset()
            return await self.allowed_ids(kind, actor, session=active_session)

    async def available_for_scope(
        self,
        resource_type: ResourceType,
        tenant_id: str,
        scope_type: str,
        organization_unit_id: str = "",
    ) -> frozenset[str]:
        async with self.sessions() as session:
            actor = await _effective_grant_scope(
                session, tenant_id, scope_type, organization_unit_id
            )
            if actor is None:
                return frozenset()
            return await self.allowed_ids(resource_type, actor, session=session)

    async def effective_grant(
        self,
        resource_type: ResourceType,
        resource_id: str,
        tenant_id: str,
        scope_type: str,
        organization_unit_id: str = "",
        *,
        session: AsyncSession | None = None,
    ) -> ResourceGrantModel | None:
        session_context = self.sessions() if session is None else nullcontext(session)
        async with session_context as active_session:
            actor = await _effective_grant_scope(
                active_session, tenant_id, scope_type, organization_unit_id
            )
            if actor is None:
                return None
            rows = await active_session.scalars(
                select(ResourceGrantModel).where(
                    ResourceGrantModel.tenant_id == tenant_id,
                    ResourceGrantModel.resource_type == resource_type,
                    ResourceGrantModel.resource_id == resource_id,
                    ResourceGrantModel.status == "active",
                )
            )
            for row in rows:
                if grant_record(row).allows(actor):
                    return row
        return None

    async def effective_grant_ids(
        self,
        resource_type: ResourceType,
        resource_ids: Sequence[str],
        tenant_id: str,
        scope_type: str,
        organization_unit_id: str = "",
        *,
        session: AsyncSession,
    ) -> frozenset[str]:
        if not resource_ids:
            return frozenset()
        actor = await _effective_grant_scope(session, tenant_id, scope_type, organization_unit_id)
        if actor is None:
            return frozenset()
        model = ResourceGrantModel
        rows = await session.scalars(
            select(model).where(
                model.tenant_id == tenant_id,
                model.resource_type == resource_type,
                model.resource_id.in_(resource_ids),
                model.status == "active",
            )
        )
        granted_ids: set[str] = set()
        for row in rows:
            if grant_record(row).allows(actor):
                granted_ids.add(row.resource_id)
        return frozenset(granted_ids)

    async def allowed_ids(
        self,
        resource_type: ResourceType,
        scope: AccessScope,
        *,
        session: AsyncSession | None = None,
    ) -> frozenset[str]:
        return (await self.allowed_resources(scope, resource_type, session=session)).get(
            resource_type, frozenset()
        )

    async def allowed_resources(
        self,
        scope: AccessScope,
        resource_type: ResourceType | None = None,
        *,
        session: AsyncSession | None = None,
    ) -> dict[str, frozenset[str]]:
        model = ResourceGrantModel
        scope_clauses = [model.scope_type == "tenant"]
        if scope.organization_unit_ids:
            scope_clauses.append(
                and_(
                    model.scope_type == "organization_unit",
                    model.organization_unit_id.in_(scope.organization_unit_ids),
                )
            )
        statement = select(model).where(
            model.tenant_id == scope.tenant_id,
            model.status == "active",
            or_(*scope_clauses),
        )
        if resource_type is not None:
            statement = statement.where(model.resource_type == resource_type)
        if session is not None:
            rows = tuple(await session.scalars(statement))
        else:
            async with self.sessions() as own_session:
                rows = tuple(await own_session.scalars(statement))
        result: dict[str, set[str]] = {}
        for row in rows:
            if grant_record(row).allows(scope):
                result.setdefault(row.resource_type, set()).add(row.resource_id)
        return {kind: frozenset(ids) for kind, ids in result.items()}

    async def require(
        self, resource_type: ResourceType, resource_id: str, scope: AccessScope
    ) -> None:
        if resource_id not in await self.allowed_ids(resource_type, scope):
            raise PermissionDeniedError("Resource is not authorized for the current organization.")
