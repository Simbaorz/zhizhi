"""SQLAlchemy model for persisted runtime instance heartbeat snapshots."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from zhizhi_platform.database import ZhizhiBase
from zhizhi_platform.runtime_monitor.contracts import (
    RuntimeInstanceMetrics,
    RuntimeInstanceView,
    RuntimeMonitorOverview,
    RuntimeMonitorSummary,
    ServiceRoleSummary,
)

__all__ = [
    "RuntimeInstanceMetrics",
    "RuntimeInstanceSnapshotModel",
    "RuntimeInstanceView",
    "RuntimeMonitorOverview",
    "RuntimeMonitorSummary",
    "ServiceRoleSummary",
]


class RuntimeInstanceSnapshotModel(ZhizhiBase):
    __tablename__ = "zhizhi_runtime_instance_snapshot"

    instance_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    service_name: Mapped[str] = mapped_column(String(64), nullable=False, default="web-api")
    hostname: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    pid: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="healthy")
    active_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    queued_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_concurrent_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_snapshot_version: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    rss_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    extra: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    started_at: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    heartbeat_at: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
