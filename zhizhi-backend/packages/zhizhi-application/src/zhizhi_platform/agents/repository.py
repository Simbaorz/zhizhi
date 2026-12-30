"""Database queries for loading immutable agent snapshots and default agents."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zhizhi_platform.agents.domain import ManagedAgentConfig, ManagedAgentRecord
from zhizhi_platform.agents.models import AgentModel, DefaultAgentModel
from zhizhi_platform.agents.snapshot import AgentSnapshot
from zhizhi_platform.prompt_management.repository import PromptRepository
from zhizhi_platform.variables import VariableRepository


def agent_record(row: AgentModel) -> ManagedAgentRecord:
    return ManagedAgentRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        owner_scope_type=(
            "organization_unit" if row.owner_scope_type == "organization_unit" else "tenant"
        ),
        owner_organization_unit_id=row.owner_organization_unit_id,
        agent_key=row.agent_key,
        name=row.name,
        description=row.description,
        status="inactive" if row.status == "inactive" else "active",
        config=ManagedAgentConfig.model_validate(row.config),
        version=row.version,
        updated_by_admin_user_id=row.updated_by_admin_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def load_agent_snapshot(
    sessions: Callable[[], AsyncSession],
    *,
    validate: bool = False,
) -> AgentSnapshot:
    """Load prompts, custom variables, and all MainAgent records in one consistent DB snapshot."""
    async with sessions() as session:
        library = await PromptRepository(sessions).library(session=session)
        custom_vars = await VariableRepository(sessions).values(session=session)
        rows = await session.scalars(
            select(AgentModel).order_by(AgentModel.tenant_id, AgentModel.created_at, AgentModel.id)
        )
        records = tuple(agent_record(row) for row in rows)
    return AgentSnapshot(
        library,
        records,
        validate=validate,
        custom_variables=custom_vars,
    )


async def resolve_default_agent_id(
    sessions: Callable[[], AsyncSession],
    tenant_id: str,
    organization_unit_ids: Sequence[str] = (),
) -> str:
    """Walk leaf-to-root organization units then tenant to find the effective default agent ID."""
    async with sessions() as session:
        rows = list(
            await session.scalars(
                select(DefaultAgentModel).where(DefaultAgentModel.tenant_id == tenant_id)
            )
        )
    by_key = {(row.scope_type, row.organization_unit_id): row.agent_id for row in rows}
    for unit_id in reversed(organization_unit_ids):
        agent_id = by_key.get(("organization_unit", unit_id), "")
        if agent_id:
            return agent_id
    return by_key.get(("tenant", ""), "")
