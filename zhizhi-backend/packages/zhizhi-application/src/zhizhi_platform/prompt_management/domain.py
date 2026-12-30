"""Validated editable prompt records and bounded simulation input."""

import re
from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from gewu_core.ids import new_entity_id
from zhizhi_platform.prompt import ZHIZHI_DYNAMIC_BOUNDARY
from zhizhi_platform.prompt_management.catalog import (
    CONDITIONS_BY_KEY,
    CUSTOM_KEY,
    VARIABLE_TOKEN,
    VARIABLES_BY_KEY,
)

MAX_RENDER_BYTES = 256 * 1024


def validate_content(value: str) -> str:
    if ZHIZHI_DYNAMIC_BOUNDARY in value:
        raise ValueError("静态／动态分隔标记由系统插入，请勿在正文中填写。")
    unknown = {
        key
        for key in VARIABLE_TOKEN.findall(value)
        if key not in VARIABLES_BY_KEY and not CUSTOM_KEY.fullmatch(key)
    }
    if unknown:
        raise ValueError("未知变量：" + ", ".join(sorted(unknown)))
    forbidden = {
        key
        for key in VARIABLE_TOKEN.findall(value)
        if (definition := VARIABLES_BY_KEY.get(key)) is not None and not definition.prompt_allowed
    }
    if forbidden:
        raise ValueError(
            "敏感会话变量仅可用于 MCP 配置，不可用于系统提示词：" + ", ".join(sorted(forbidden))
        )
    remainder = VARIABLE_TOKEN.sub("", value)
    if "{{" in remainder or "}}" in remainder:
        raise ValueError("变量仅支持 {{变量名}}，不支持表达式或脚本。")
    return value


class FragmentGroupWrite(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    parent_id: str | None = Field(default=None, min_length=1, max_length=64)
    sort_order: StrictInt = Field(default=0, ge=0, le=100000)
    version: StrictInt = Field(default=0, ge=0)

    @field_validator("name")
    @classmethod
    def require_nonblank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("分组名称不能为空。")
        return value.strip()

    @field_validator("parent_id", mode="before")
    @classmethod
    def normalize_parent_id(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class FragmentGroup(FragmentGroupWrite):
    id: str
    update_time: datetime | None = None


class FragmentWrite(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    group_id: str | None = Field(default=None, min_length=1, max_length=64)
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    content: str = Field(min_length=1, max_length=32768)
    status: Literal["active", "inactive"] = "active"
    version: StrictInt = Field(default=0, ge=0)

    @field_validator("group_id", mode="before")
    @classmethod
    def normalize_group_id(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("name", "content")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("名称和正文不能为空。")
        return value.strip()

    @field_validator("content")
    @classmethod
    def validate_template(cls, value: str) -> str:
        return validate_content(value)

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        result = tuple(dict.fromkeys(value.strip() for value in values if value.strip()))
        if any(len(value) > 32 for value in result):
            raise ValueError("单个标签最多 32 个字符。")
        return result


class PromptReference(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    name: str


class Fragment(FragmentWrite):
    id: str
    references: tuple[PromptReference, ...] = ()
    update_time: datetime | None = None


class PromptItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(default_factory=new_entity_id, min_length=1, max_length=64)
    label: str = Field(default="", max_length=128)
    fragment_id: str | None = Field(default=None, min_length=1, max_length=64)
    content: str = Field(default="", max_length=32768)
    condition_key: str = "always"
    negate: StrictBool = False

    @field_validator("condition_key")
    @classmethod
    def known_condition(cls, value: str) -> str:
        if value not in CONDITIONS_BY_KEY:
            raise ValueError("未知条件：" + value)
        return value

    @field_validator("content")
    @classmethod
    def validate_template(cls, value: str) -> str:
        return validate_content(value)

    @model_validator(mode="after")
    def require_one_source(self) -> "PromptItem":
        if bool(self.fragment_id) == bool(self.content.strip()):
            raise ValueError("组合项必须且只能引用片段或填写临时文本。")
        return self


class PromptWrite(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    status: Literal["active", "inactive"] = "active"
    static_items: tuple[PromptItem, ...] = Field(default=(), max_length=64)
    dynamic_items: tuple[PromptItem, ...] = Field(default=(), max_length=64)
    version: StrictInt = Field(default=0, ge=0)

    @field_validator("name")
    @classmethod
    def require_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("名称不能为空。")
        return value.strip()

    @model_validator(mode="after")
    def require_items(self) -> "PromptWrite":
        items = (*self.static_items, *self.dynamic_items)
        if not items:
            raise ValueError("至少添加一个提示词组合项。")
        if len({item.key for item in items}) != len(items):
            raise ValueError("组合项标识不能重复。")
        return self


class SystemPromptDefinition(PromptWrite):
    id: str
    update_time: datetime | None = None


class PromptRenderContext(BaseModel):
    """Validated rendering values; the host supplies the authorized tool collection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    variables: dict[str, str] = Field(default_factory=dict, max_length=64)
    tool_names: tuple[str, ...] = Field(default=(), max_length=128)
    query_config_changed: StrictBool = False
    scene_read_available: StrictBool | None = None

    @field_validator("variables")
    @classmethod
    def allowed_values(cls, values: dict[str, str]) -> dict[str, str]:
        for key, value in values.items():
            definition = VARIABLES_BY_KEY.get(key)
            if definition is None or definition.generated:
                raise ValueError("未知变量或不可手动填写的系统生成变量：" + key)
            if not definition.prompt_allowed:
                raise ValueError("敏感会话变量仅可用于 MCP 配置，不可用于系统提示词：" + key)
            limit = MAX_RENDER_BYTES if key == "system.available_subagents_text" else 8192
            if len(value) > limit or ZHIZHI_DYNAMIC_BOUNDARY in value:
                raise ValueError("模拟变量过长或包含保留分隔标记：" + key)
        return values

    @field_validator("tool_names")
    @classmethod
    def normalize_tools(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) for value in values):
            raise ValueError("模拟工具名称格式不正确。")
        return tuple(dict.fromkeys(values))


class SimulationContext(PromptRenderContext):
    tool_names: tuple[str, ...] = Field(default=(), max_length=128)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: PromptWrite
    context: SimulationContext


class VersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=1)
