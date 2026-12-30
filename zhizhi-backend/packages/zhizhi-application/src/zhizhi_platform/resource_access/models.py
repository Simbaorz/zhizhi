"""Single-table resource grants on Zhizhi's arbitrary-depth organization tree."""

from datetime import datetime

from sqlalchemy import Boolean, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from gewu_core.ids import new_entity_id
from zhizhi_platform.database import ZhizhiBase


class ResourceGrantModel(ZhizhiBase):
    __tablename__ = "zhizhi_resource_grant"
    __table_args__ = (
        UniqueConstraint(
            "resource_type",
            "tenant_id",
            "scope_type",
            "organization_unit_id",
            "resource_id",
            name="uk_zhizhi_resource_grant_target",
        ),
        Index(
            "idx_zhizhi_resource_grant_scope",
            "tenant_id",
            "status",
            "scope_type",
            "organization_unit_id",
            "resource_type",
        ),
        Index("idx_zhizhi_resource_grant_resource", "resource_type", "resource_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False)
    organization_unit_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    include_descendants: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    create_time: Mapped[datetime] = mapped_column(
        TimezoneAwareDateTime(), nullable=False, default=db_now
    )
    update_time: Mapped[datetime] = mapped_column(
        TimezoneAwareDateTime(), nullable=False, default=db_now, onupdate=db_now
    )

    __mapper_args__ = {"polymorphic_on": resource_type, "polymorphic_identity": "resource"}


class ModelGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "model"}


class DataSourceGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "data_source"}


class GitGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "git"}


class SkillGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "skill"}


class SceneGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "scene"}


class FilesGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "files"}


class McpToolGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "mcp_tool"}


class SystemPromptGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "system_prompt"}


class AgentGrantModel(ResourceGrantModel):
    __mapper_args__ = {"polymorphic_identity": "agent"}


GRANT_MODELS = {
    "model": ModelGrantModel,
    "data_source": DataSourceGrantModel,
    "git": GitGrantModel,
    "skill": SkillGrantModel,
    "scene": SceneGrantModel,
    "files": FilesGrantModel,
    "mcp_tool": McpToolGrantModel,
    "system_prompt": SystemPromptGrantModel,
    "agent": AgentGrantModel,
}
