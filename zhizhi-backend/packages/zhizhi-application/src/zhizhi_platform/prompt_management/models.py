"""Prompt library persistence; references are foreign keys, not embedded copies."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from gewu_core.ids import new_entity_id
from zhizhi_platform.database import ZhizhiBase


class PromptFragmentGroupModel(ZhizhiBase):
    __tablename__ = "zhizhi_prompt_fragment_group"
    __table_args__ = (
        UniqueConstraint("parent_key", "name", name="uk_zhizhi_prompt_group_parent_name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    name: Mapped[str] = mapped_column(String(128))
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("zhizhi_prompt_fragment_group.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    parent_key: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), default="")
    create_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


class PromptFragmentModel(ZhizhiBase):
    __tablename__ = "zhizhi_prompt_fragment"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str] = mapped_column(String(1000), default="")
    group_id: Mapped[str | None] = mapped_column(
        ForeignKey("zhizhi_prompt_fragment_group.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    content: Mapped[str] = mapped_column(MEDIUMTEXT().with_variant(Text(), "sqlite"))
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), default="")
    create_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


class SystemPromptModel(ZhizhiBase):
    __tablename__ = "zhizhi_system_prompt"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), default="")
    create_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


class SystemPromptItemModel(ZhizhiBase):
    __tablename__ = "zhizhi_system_prompt_item"

    prompt_id: Mapped[str] = mapped_column(
        ForeignKey("zhizhi_system_prompt.id", ondelete="CASCADE"), primary_key=True
    )
    item_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    section: Mapped[str] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(128), default="")
    fragment_id: Mapped[str | None] = mapped_column(
        ForeignKey("zhizhi_prompt_fragment.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    content: Mapped[str] = mapped_column(MEDIUMTEXT().with_variant(Text(), "sqlite"), default="")
    condition_key: Mapped[str] = mapped_column(String(64), default="always")
    negate: Mapped[bool] = mapped_column(Boolean, default=False)
