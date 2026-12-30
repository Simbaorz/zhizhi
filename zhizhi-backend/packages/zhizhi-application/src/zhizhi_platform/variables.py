"""Global custom values shared by prompt rendering and host-owned MCP arguments."""

import json
import re
from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from sqlalchemy import JSON, Integer, String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import TimezoneAwareDateTime, db_now
from zhizhi_platform.database import ZhizhiBase
from zhizhi_platform.prompt import ZHIZHI_DYNAMIC_BOUNDARY
from zhizhi_platform.prompt_management.catalog import (
    CUSTOM_KEY,
    SERVICE_KEY,
    VARIABLE_TOKEN,
    VARIABLES_BY_KEY,
    VariableDefinition,
)


def validate_value(value: JsonValue) -> JsonValue:
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(text.encode()) > 8192 or ZHIZHI_DYNAMIC_BOUNDARY in text:
        raise ValueError("变量值不能超过 8 KiB 或包含提示词保留分隔标记。")
    return value


def validate_service_variables(values: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if len(values) > 64 or any(not SERVICE_KEY.fullmatch(key) for key in values):
        raise ValueError("服务变量最多 64 项，Key 使用 mcp.小写字母数字下划线。")
    for value in values.values():
        validate_value(value)
    return values


OMIT_ARGUMENT = "__omit__"

HEADER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
FORBIDDEN_HEADER_NAMES = frozenset(
    {
        "accept",
        "connection",
        "content-length",
        "content-type",
        "cookie",
        "host",
        "keep-alive",
        "mcp-protocol-version",
        "mcp-session-id",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def validate_header_name(raw_name: str) -> str:
    name = raw_name.strip()
    lower = name.lower()
    if not name or len(name) > 128 or not HEADER_NAME_PATTERN.fullmatch(name):
        raise ValueError("请求头名称仅支持字母、数字和连字符，长度 1～128。")
    if lower in FORBIDDEN_HEADER_NAMES:
        raise ValueError(f"请求头 {name} 由协议或传输层保留，不能配置。")
    return name


def validate_header_variable_key(key: str) -> str:
    if not (key in VARIABLES_BY_KEY or CUSTOM_KEY.fullmatch(key) or SERVICE_KEY.fullmatch(key)):
        raise ValueError("请求头来源必须引用已定义的系统、会话、全局或服务变量。")
    return key


def validate_header_value(raw: str) -> str:
    cleaned = raw.strip(" \t")
    if not cleaned:
        raise ValueError("请求头固定值不能为空白。")
    if len(cleaned) > 16384 or any(ord(char) < 0x20 or ord(char) > 0x7E for char in cleaned):
        raise ValueError("请求头固定值仅支持可打印 ASCII 字符，长度不超过 16384。")
    return cleaned


def validate_bindings(values: dict[str, str]) -> dict[str, str]:
    if len(values) > 128:
        raise ValueError("参数绑定不能超过 128 项。")
    for parameter, key in values.items():
        if (
            not parameter
            or len(parameter) > 256
            or not (
                key == OMIT_ARGUMENT
                or key in VARIABLES_BY_KEY
                or CUSTOM_KEY.fullmatch(key)
                or SERVICE_KEY.fullmatch(key)
            )
        ):
            raise ValueError("参数来源必须引用已定义的系统、会话、全局或服务变量，或设为屏蔽。")
    return values


def prompt_text(value: JsonValue) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class VariableWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str
    name: str = Field(default="", max_length=128)
    description: str = Field(default="", max_length=1000)
    value: JsonValue
    version: int = Field(default=0, ge=0, strict=True)

    @field_validator("key")
    @classmethod
    def valid_key(cls, value: str) -> str:
        if not CUSTOM_KEY.fullmatch(value):
            raise ValueError("Key 使用 custom.小写字母数字下划线，后缀以字母开头。")
        return value

    @field_validator("name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        return value.strip()

    @field_validator("value")
    @classmethod
    def valid_value(cls, value: JsonValue) -> JsonValue:
        return validate_value(value)


class VariableRecord(VariableWrite):
    update_time: datetime | None = None

    def definition(self) -> VariableDefinition:
        return VariableDefinition(
            key=self.key,
            name=self.name,
            description=self.description,
            category="custom",
            example=prompt_text(self.value),
        )


class CustomVariableModel(ZhizhiBase):
    __tablename__ = "zhizhi_custom_variable"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[JsonValue] = mapped_column(JSON(none_as_null=False), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


def variable_record(row: CustomVariableModel) -> VariableRecord:
    return VariableRecord.model_validate(
        {key: getattr(row, key) for key in VariableRecord.model_fields}
    )


class VariableRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def list(self, *, session: AsyncSession | None = None) -> tuple[VariableRecord, ...]:
        if session is not None:
            return tuple(
                variable_record(row)
                for row in await session.scalars(
                    select(CustomVariableModel).order_by(CustomVariableModel.key)
                )
            )
        async with self.sessions() as own_session:
            return tuple(
                variable_record(row)
                for row in await own_session.scalars(
                    select(CustomVariableModel).order_by(CustomVariableModel.key)
                )
            )

    async def values(self, *, session: AsyncSession | None = None) -> dict[str, JsonValue]:
        return {row.key: row.value for row in await self.list(session=session)}

    async def save(self, key: str | None, value: VariableWrite) -> VariableRecord:
        try:
            async with self.sessions() as session, session.begin():
                row = (
                    await session.get(CustomVariableModel, key, with_for_update=True)
                    if key
                    else None
                )
                if (key and (row is None or key != value.key or row.version != value.version)) or (
                    not key and value.version
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT, "变量已变更，请刷新后重试。"
                    )
                if row is None:
                    row = CustomVariableModel(key=value.key, version=0)
                    session.add(row)
                row.name, row.description, row.value = (
                    value.name or value.key,
                    value.description,
                    value.value,
                )
                row.version += 1
                row.update_time = db_now()
                await session.flush()
                return variable_record(row)
        except IntegrityError as exc:
            raise ApplicationError(ApplicationErrorKind.CONFLICT, "变量 Key 已存在。") from exc

    async def delete(self, key: str, version: int) -> None:
        from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
        from zhizhi_platform.prompt_management.models import (
            PromptFragmentModel,
            SystemPromptItemModel,
        )

        async with self.sessions() as session, session.begin():
            row = await session.get(CustomVariableModel, key, with_for_update=True)
            if row is None or row.version != version:
                raise ApplicationError(ApplicationErrorKind.CONFLICT, "变量已变更，请刷新后重试。")
            contents = list(await session.scalars(select(PromptFragmentModel.content)))
            contents.extend(await session.scalars(select(SystemPromptItemModel.content)))
            bindings = await session.scalars(select(McpToolModel.argument_bindings))
            server_headers = await session.scalars(select(McpServerModel.headers))
            if (
                any(key in VARIABLE_TOKEN.findall(content) for content in contents)
                or any(key in binding.values() for binding in bindings)
                or any(
                    item.get("source") == "variable" and item.get("variable_key") == key
                    for items in server_headers
                    for item in (items or ())
                    if isinstance(item, dict)
                )
            ):
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "变量仍被提示词、MCP 请求头或工具参数引用，请先解除引用。",
                )
            await session.delete(row)


async def require_custom_keys(session: AsyncSession, keys: set[str]) -> None:
    keys = {key for key in keys if key.startswith("custom.")}
    if keys:
        found = set(
            await session.scalars(
                select(CustomVariableModel.key)
                .where(CustomVariableModel.key.in_(sorted(keys)))
                .order_by(CustomVariableModel.key)
                .with_for_update()
            )
        )
        if found != keys:
            raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "引用的全局变量不存在。")
