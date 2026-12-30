"""Per-turn answer feedback persistence and preset feedback option catalog."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator
from sqlalchemy import JSON, Index, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from gewu_core.errors import ApplicationError, ApplicationErrorKind
from gewu_core.ids import new_entity_id
from zhizhi_platform.database import ZhizhiBase

MAX_FEEDBACK_ERROR_TYPES = 20
MAX_FEEDBACK_ERROR_TYPE_LENGTH = 64
MAX_FEEDBACK_CORRECTION_LENGTH = 8192


class TurnFeedbackOption(BaseModel):
    """One active feedback error type label and explanation."""

    model_config = ConfigDict(frozen=True)

    label: str = Field(min_length=1, max_length=MAX_FEEDBACK_ERROR_TYPE_LENGTH)
    description: str = Field(default="", max_length=512)


class TurnFeedbackOptions(BaseModel):
    """Feedback display catalog and input bounds returned to clients."""

    model_config = ConfigDict(frozen=True)

    error_types: tuple[TurnFeedbackOption, ...]
    max_error_types: int = MAX_FEEDBACK_ERROR_TYPES
    max_error_type_length: int = MAX_FEEDBACK_ERROR_TYPE_LENGTH
    max_correction_length: int = MAX_FEEDBACK_CORRECTION_LENGTH


class PresetTurnFeedbackOption(BaseModel):
    """Seed definition for a default global feedback option row."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    description: str
    sort_order: int


PRESET_TURN_FEEDBACK_OPTIONS: tuple[PresetTurnFeedbackOption, ...] = (
    PresetTurnFeedbackOption(
        id="feedback-option-1",
        label="解决方案有误",
        description="回答给出的处理办法或操作步骤不准确，无法解决问题。",
        sort_order=10,
    ),
    PresetTurnFeedbackOption(
        id="feedback-option-2",
        label="总结归纳遗漏",
        description="参考内容正确，但模型总结归纳时遗漏了关键细节或理解偏差。",
        sort_order=20,
    ),
    PresetTurnFeedbackOption(
        id="feedback-option-3",
        label="引用来源不对",
        description="回答引用的文档或数据来源不是最新权威版本，或命中了错误资料。",
        sort_order=30,
    ),
    PresetTurnFeedbackOption(
        id="feedback-option-4",
        label="工具调用异常",
        description="MCP 工具或数据查询结果不符合预期或调用了不合适的工具。",
        sort_order=40,
    ),
    PresetTurnFeedbackOption(
        id="feedback-option-5",
        label="其他",
        description="以上类型均不符合时选择，请在下方补充说明具体情况。",
        sort_order=50,
    ),
)


class TurnFeedbackWrite(BaseModel):
    """Normalized payload persisted for one main-conversation run feedback."""

    model_config = ConfigDict(frozen=True)

    conversation_id: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=64)
    tenant_id: str = Field(min_length=1, max_length=64)
    organization_unit_id: str = Field(default="", max_length=64)
    principal_id: str = Field(min_length=1, max_length=128)
    agent_key: str = Field(default="", max_length=64)
    rating: Literal["up", "down"] = "down"
    error_types: tuple[str, ...] = Field(default=(), max_length=MAX_FEEDBACK_ERROR_TYPES)
    correction_text: str = Field(default="", max_length=MAX_FEEDBACK_CORRECTION_LENGTH)

    @field_validator("error_types")
    @classmethod
    def validate_error_types(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in values:
            stripped = item.strip()
            if not stripped:
                raise ValueError("error_types items must be non-empty.")
            if len(stripped) > MAX_FEEDBACK_ERROR_TYPE_LENGTH:
                raise ValueError(
                    f"error_types item exceeds {MAX_FEEDBACK_ERROR_TYPE_LENGTH} characters."
                )
            cleaned.append(stripped)
        return tuple(cleaned)


class TurnFeedbackRecord(TurnFeedbackWrite):
    """Persisted per-turn feedback returned to the workbench caller."""

    id: str
    create_time: datetime

    @field_serializer("create_time")
    def serialize_create_time(self, value: datetime) -> str:
        return (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        ).isoformat()


class TurnFeedbackStore(Protocol):
    async def create(self, value: TurnFeedbackWrite) -> TurnFeedbackRecord: ...

    async def list_by_runs(
        self, conversation_id: str, run_ids: Sequence[str]
    ) -> dict[str, TurnFeedbackRecord]: ...

    async def list_options(self) -> TurnFeedbackOptions: ...


class TurnFeedbackOptionModel(ZhizhiBase):
    __tablename__ = "zhizhi_turn_feedback_option"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class TurnFeedbackModel(ZhizhiBase):
    __tablename__ = "zhizhi_turn_feedback"
    __table_args__ = (
        UniqueConstraint("conversation_id", "run_id", name="uq_zhizhi_feedback_conv_run"),
        Index("ix_zhizhi_feedback_tenant_time", "tenant_id", "create_time"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_unit_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    principal_id: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    rating: Mapped[str] = mapped_column(String(16), nullable=False, default="down")
    error_types: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    correction_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    create_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


async def seed_turn_feedback_options(sessions: Callable[[], AsyncSession]) -> None:
    """Idempotently seed preset feedback options."""
    async with sessions() as session, session.begin():
        for preset in PRESET_TURN_FEEDBACK_OPTIONS:
            if await session.get(TurnFeedbackOptionModel, preset.id) is not None:
                continue
            try:
                async with session.begin_nested():
                    session.add(
                        TurnFeedbackOptionModel(
                            id=preset.id,
                            label=preset.label,
                            description=preset.description,
                            sort_order=preset.sort_order,
                            status="active",
                        )
                    )
                    await session.flush()
            except IntegrityError:
                continue


def _to_record(row: TurnFeedbackModel) -> TurnFeedbackRecord:
    return TurnFeedbackRecord(
        id=row.id,
        conversation_id=row.conversation_id,
        run_id=row.run_id,
        tenant_id=row.tenant_id,
        organization_unit_id=row.organization_unit_id,
        principal_id=row.principal_id,
        agent_key=row.agent_key,
        rating="up" if row.rating == "up" else "down",
        error_types=tuple(row.error_types or ()),
        correction_text=row.correction_text,
        create_time=row.create_time,
    )


class MysqlTurnFeedbackRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def create(self, value: TurnFeedbackWrite) -> TurnFeedbackRecord:
        try:
            async with self.sessions() as session, session.begin():
                existing = await session.scalar(
                    select(TurnFeedbackModel).where(
                        TurnFeedbackModel.conversation_id == value.conversation_id,
                        TurnFeedbackModel.run_id == value.run_id,
                    )
                )
                if existing is not None:
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT, "该轮回答已提交过反馈，无需重复提交。"
                    )
                row = TurnFeedbackModel(
                    id=new_entity_id(),
                    conversation_id=value.conversation_id,
                    run_id=value.run_id,
                    tenant_id=value.tenant_id,
                    organization_unit_id=value.organization_unit_id,
                    principal_id=value.principal_id,
                    agent_key=value.agent_key,
                    rating=value.rating,
                    error_types=list(value.error_types),
                    correction_text=value.correction_text,
                    create_time=db_now(),
                )
                session.add(row)
                await session.flush()
                return _to_record(row)
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "该轮回答已提交过反馈，无需重复提交。"
            ) from exc

    async def list_by_runs(
        self, conversation_id: str, run_ids: Sequence[str]
    ) -> dict[str, TurnFeedbackRecord]:
        if not run_ids:
            return {}
        async with self.sessions() as session:
            rows = await session.scalars(
                select(TurnFeedbackModel).where(
                    TurnFeedbackModel.conversation_id == conversation_id,
                    TurnFeedbackModel.run_id.in_(list(run_ids)),
                )
            )
            return {row.run_id: _to_record(row) for row in rows}

    async def list_options(self) -> TurnFeedbackOptions:
        async with self.sessions() as session:
            rows = list(
                await session.scalars(
                    select(TurnFeedbackOptionModel)
                    .where(TurnFeedbackOptionModel.status == "active")
                    .order_by(TurnFeedbackOptionModel.sort_order, TurnFeedbackOptionModel.id)
                )
            )
        options = tuple(
            TurnFeedbackOption(label=row.label, description=row.description) for row in rows
        )
        if not options:
            options = tuple(
                TurnFeedbackOption(label=p.label, description=p.description)
                for p in PRESET_TURN_FEEDBACK_OPTIONS
            )
        return TurnFeedbackOptions(error_types=options)
