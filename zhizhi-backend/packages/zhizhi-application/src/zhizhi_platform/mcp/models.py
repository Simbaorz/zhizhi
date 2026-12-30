"""MCP service definitions and tool snapshots; grants live in zhizhi_resource_grant."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core.database import TimezoneAwareDateTime, db_now
from gewu_core.ids import new_entity_id
from zhizhi_platform.database import ZhizhiBase


class McpServerModel(ZhizhiBase):
    __tablename__ = "zhizhi_mcp_server"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    endpoint_url: Mapped[str] = mapped_column(String(2048))
    profile: Mapped[str] = mapped_column(String(24), default="generic")
    host: Mapped[str] = mapped_column(String(255), default="")
    authorization_ciphertext: Mapped[str] = mapped_column(Text, default="")
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=60)
    refresh_interval_seconds: Mapped[int] = mapped_column(Integer, default=60)
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    discovery_error: Mapped[str] = mapped_column(String(255), default="")
    variables: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    headers: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    refreshed_at: Mapped[datetime | None] = mapped_column(TimezoneAwareDateTime(), nullable=True)
    create_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)
    update_time: Mapped[datetime] = mapped_column(
        TimezoneAwareDateTime(), default=db_now, onupdate=db_now
    )


class McpToolModel(ZhizhiBase):
    __tablename__ = "zhizhi_mcp_tool"
    __table_args__ = (
        UniqueConstraint("server_id", "remote_name", name="uk_zhizhi_mcp_tool_remote"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_entity_id)
    server_id: Mapped[str] = mapped_column(String(64), index=True)
    remote_name: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str] = mapped_column(String(128), default="")
    original_description: Mapped[str] = mapped_column(Text, default="")
    custom_description: Mapped[str] = mapped_column(Text, default="")
    custom_name: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    argument_bindings: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    input_schema: Mapped[dict[str, object]] = mapped_column(JSON)
    output_schema: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
