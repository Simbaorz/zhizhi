"""SQLAlchemy models for Zhizhi multi-MainAgent and organization default agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from gewu_core.ids import new_entity_id
from zhizhi_platform.database import ZhizhiBase


class AgentModel(ZhizhiBase):
    """Organization-owned MainAgent with embedded SubAgent definitions."""

    __tablename__ = "zhizhi_agent"
    __table_args__ = (
        UniqueConstraint("tenant_id", "agent_key", name="uq_zhizhi_agent_tenant_key"),
        Index(
            "ix_zhizhi_agent_owner",
            "tenant_id",
            "owner_scope_type",
            "owner_organization_unit_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_scope_type: Mapped[str] = mapped_column(String(32), nullable=False, default="tenant")
    owner_organization_unit_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    agent_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    updated_at: Mapped[datetime] = mapped_column(
        TimezoneAwareDateTime(), default=db_now, onupdate=db_now
    )


class DefaultAgentModel(ZhizhiBase):
    """Default MainAgent configured for a tenant or organization unit."""

    __tablename__ = "zhizhi_default_agent"
    __table_args__ = (Index("ix_zhizhi_default_agent_agent_id", "agent_id"),)

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    organization_unit_id: Mapped[str] = mapped_column(String(64), primary_key=True, default="")
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        TimezoneAwareDateTime(), default=db_now, onupdate=db_now
    )
