"""One global platform configuration shared by administration and runtime processes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import Integer, String
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import TimezoneAwareDateTime, db_now
from zhizhi_platform.database import ZhizhiBase


class PlatformConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mcp_scan_interval_seconds: StrictInt = Field(default=60, ge=5, le=3600)
    mcp_max_concurrency: StrictInt = Field(default=4, ge=1, le=16)
    agent_snapshot_refresh_interval_seconds: StrictInt = Field(default=300, ge=10, le=3600)
    version: StrictInt = Field(ge=0)


class PlatformConfigSnapshot(PlatformConfigUpdate):
    update_time: datetime | None = None


class PlatformConfigModel(ZhizhiBase):
    __tablename__ = "zhizhi_platform_config"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    mcp_scan_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    mcp_max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    agent_snapshot_refresh_interval_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


def snapshot(row: PlatformConfigModel) -> PlatformConfigSnapshot:
    return PlatformConfigSnapshot.model_validate(row, from_attributes=True)


class PlatformConfigRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def load(self) -> PlatformConfigSnapshot:
        async with self.sessions() as session:
            row = await session.get(PlatformConfigModel, "global")
            return snapshot(row) if row is not None else PlatformConfigSnapshot(version=0)

    async def save(self, value: PlatformConfigUpdate, admin_id: str) -> PlatformConfigSnapshot:
        try:
            async with self.sessions() as session, session.begin():
                row = await session.get(PlatformConfigModel, "global", with_for_update=True)
                if (row is None and value.version != 0) or (
                    row is not None and row.version != value.version
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT, "全局配置已变更，请刷新后重试。"
                    )
                if row is None:
                    row = PlatformConfigModel(id="global", version=0)
                    session.add(row)
                row.mcp_scan_interval_seconds = value.mcp_scan_interval_seconds
                row.mcp_max_concurrency = value.mcp_max_concurrency
                row.agent_snapshot_refresh_interval_seconds = (
                    value.agent_snapshot_refresh_interval_seconds
                )
                row.version += 1
                row.updated_by_admin_user_id = admin_id
                row.update_time = db_now()
                await session.flush()
                return snapshot(row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "全局配置已变更，请刷新后重试。"
            ) from exc
