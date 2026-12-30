"""Validated organization-level MainAgent and embedded single-level SubAgent models."""

from __future__ import annotations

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

AGENT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
AGENT_KEY_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"

# Zhizhi enforces a strictly read-only runtime workspace: NO bash, NO file mutation tools.
TOOL_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("workspace", "知识与文件只读检索", ("list", "read", "glob", "grep")),
    ("skill", "技能按需加载", ("skill",)),
    ("ask_user", "向用户追问澄清", ("ask_user",)),
    ("business_data", "结构化业务数据查询", ("query_business_data",)),
    ("subagent", "子智能体委派协作", ("delegate_agent",)),
)
TOOL_GROUP_KEYS = frozenset(key for key, _, _ in TOOL_GROUPS)
DEFAULT_TOOL_GROUPS: dict[str, bool] = {key: True for key, _, _ in TOOL_GROUPS}
KNOWN_BUILTIN_TOOLS = frozenset(name for _, _, names in TOOL_GROUPS for name in names)
SUBAGENT_FORBIDDEN_GROUPS = frozenset({"ask_user", "subagent"})
SUBAGENT_FORBIDDEN_TOOLS = frozenset({"ask_user", "delegate_agent"})
DEFAULT_SUBAGENT_TOOL_GROUPS: dict[str, bool] = {
    key: (False if key in SUBAGENT_FORBIDDEN_GROUPS else value)
    for key, value in DEFAULT_TOOL_GROUPS.items()
}


class SlashMenuSettings(BaseModel):
    """Frontend slash-command menu visibility switches for one MainAgent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    show_scene: StrictBool = True
    show_skill: StrictBool = True
    show_subagent: StrictBool = True


def _normalize_tool_groups(value: dict[str, bool], *, is_subagent: bool) -> dict[str, bool]:
    unknown = set(value) - TOOL_GROUP_KEYS
    if unknown:
        raise ValueError(f"包含未知的工具组：{', '.join(sorted(unknown))}")
    normalized = {key: bool(value.get(key, False)) for key, _, _ in TOOL_GROUPS}
    if is_subagent and any(normalized.get(group, False) for group in SUBAGENT_FORBIDDEN_GROUPS):
        raise ValueError("子智能体不能开启追问用户或子智能体委派工具组。")
    return normalized


def _validate_resource_lists(
    tool_names: tuple[str, ...],
    mcp_tool_ids: tuple[str, ...],
    skills_mode: str,
    skill_asset_keys: tuple[str, ...],
    startup_skill_asset_key: str,
    *,
    is_subagent: bool,
) -> None:
    if not set(tool_names) <= KNOWN_BUILTIN_TOOLS:
        raise ValueError("包含未知或不允许的内置工具（致知仅允许只读安全工具）。")
    if is_subagent and set(tool_names) & SUBAGENT_FORBIDDEN_TOOLS:
        raise ValueError("子智能体不能选择 ask_user 或 delegate_agent 工具。")
    if (
        startup_skill_asset_key
        and skills_mode == "selected"
        and startup_skill_asset_key not in skill_asset_keys
    ):
        raise ValueError("默认加载技能必须包含在可用技能中。")
    for values in (tool_names, mcp_tool_ids, skill_asset_keys):
        if len(values) != len(set(values)) or any(not value.strip() for value in values):
            raise ValueError("资源选择不能重复或包含空值。")


class AgentDefinition(BaseModel):
    """Unified runtime execution view shared by MainAgent and SubAgent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(default_factory=new_entity_id, pattern=AGENT_ID_PATTERN)
    agent_key: str = Field(pattern=AGENT_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    prompt_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=64)
    vision_model_id: str = Field(default="", max_length=64)
    auto_title_enabled: StrictBool = False
    title_model_id: str = Field(default="", max_length=64)
    enabled: StrictBool = True
    tool_groups: dict[str, StrictBool] = Field(default_factory=lambda: dict(DEFAULT_TOOL_GROUPS))
    tools_mode: Literal["all", "selected"] = "all"
    tool_names: tuple[str, ...] = Field(default=(), max_length=32)
    mcp_mode: Literal["all", "selected"] = "all"
    mcp_tool_ids: tuple[str, ...] = Field(default=(), max_length=128)
    skills_mode: Literal["all", "selected"] = "all"
    skill_asset_keys: tuple[str, ...] = Field(default=(), max_length=256)
    startup_skill_asset_key: str = Field(default="", max_length=128)
    max_iterations: StrictInt = Field(default=50, ge=1, le=100)
    timeout_seconds: StrictInt = Field(default=300, ge=5, le=1800)
    slash_menu: SlashMenuSettings = Field(default_factory=SlashMenuSettings)

    @field_validator("tool_groups")
    @classmethod
    def check_tool_groups(cls, value: dict[str, bool]) -> dict[str, bool]:
        return _normalize_tool_groups(value, is_subagent=False)

    @model_validator(mode="after")
    def validate_selection(self) -> AgentDefinition:
        if not self.name.strip():
            raise ValueError("智能体名称不能为空。")
        _validate_resource_lists(
            self.tool_names,
            self.mcp_tool_ids,
            self.skills_mode,
            self.skill_asset_keys,
            self.startup_skill_asset_key,
            is_subagent=False,
        )
        return self

    def effective_builtin_tools(self, *, is_subagent: bool = False) -> frozenset[str]:
        """Return enabled read-only built-in tool names allowed for this agent."""
        allowed: set[str] = set()
        for group_key, _, names in TOOL_GROUPS:
            if is_subagent and group_key in SUBAGENT_FORBIDDEN_GROUPS:
                continue
            if not self.tool_groups.get(group_key, False):
                continue
            for name in names:
                if self.tools_mode == "all" or name in self.tool_names:
                    allowed.add(name)
        return frozenset(allowed)


class MainAgentConfig(BaseModel):
    """Per-MainAgent capability and presentation settings stored inside zhizhi_agent.config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=64)
    vision_model_id: str = Field(default="", max_length=64)
    auto_title_enabled: StrictBool = False
    title_model_id: str = Field(default="", max_length=64)
    tool_groups: dict[str, StrictBool] = Field(default_factory=lambda: dict(DEFAULT_TOOL_GROUPS))
    tools_mode: Literal["all", "selected"] = "all"
    tool_names: tuple[str, ...] = Field(default=(), max_length=32)
    mcp_mode: Literal["all", "selected"] = "all"
    mcp_tool_ids: tuple[str, ...] = Field(default=(), max_length=128)
    skills_mode: Literal["all", "selected"] = "all"
    skill_asset_keys: tuple[str, ...] = Field(default=(), max_length=256)
    startup_skill_asset_key: str = Field(default="", max_length=128)
    max_iterations: StrictInt = Field(default=50, ge=1, le=100)
    slash_menu: SlashMenuSettings = Field(default_factory=SlashMenuSettings)

    @field_validator("vision_model_id", "title_model_id", mode="before")
    @classmethod
    def normalize_optional_model_ids(cls, value: object) -> object:
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("tool_groups")
    @classmethod
    def check_tool_groups(cls, value: dict[str, bool]) -> dict[str, bool]:
        return _normalize_tool_groups(value, is_subagent=False)

    @model_validator(mode="after")
    def validate_selection(self) -> MainAgentConfig:
        _validate_resource_lists(
            self.tool_names,
            self.mcp_tool_ids,
            self.skills_mode,
            self.skill_asset_keys,
            self.startup_skill_asset_key,
            is_subagent=False,
        )
        return self


class SubAgentDefinition(BaseModel):
    """Private SubAgent embedded inside one MainAgent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(default_factory=new_entity_id, pattern=AGENT_ID_PATTERN)
    agent_key: str = Field(pattern=AGENT_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    prompt_id: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=64)
    enabled: StrictBool = True
    tool_groups: dict[str, StrictBool] = Field(
        default_factory=lambda: dict(DEFAULT_SUBAGENT_TOOL_GROUPS)
    )
    tools_mode: Literal["all", "selected"] = "all"
    tool_names: tuple[str, ...] = Field(default=(), max_length=32)
    mcp_mode: Literal["all", "selected"] = "all"
    mcp_tool_ids: tuple[str, ...] = Field(default=(), max_length=128)
    skills_mode: Literal["all", "selected"] = "all"
    skill_asset_keys: tuple[str, ...] = Field(default=(), max_length=256)
    startup_skill_asset_key: str = Field(default="", max_length=128)
    max_iterations: StrictInt = Field(default=50, ge=1, le=100)
    timeout_seconds: StrictInt = Field(default=300, ge=5, le=1800)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("tool_groups")
    @classmethod
    def check_tool_groups(cls, value: dict[str, bool]) -> dict[str, bool]:
        return _normalize_tool_groups(value, is_subagent=True)

    @model_validator(mode="after")
    def validate_selection(self) -> SubAgentDefinition:
        if not self.name.strip():
            raise ValueError("子智能体名称不能为空。")
        if (
            ZHIZHI_DYNAMIC_BOUNDARY in self.agent_key
            or ZHIZHI_DYNAMIC_BOUNDARY in self.name
            or ZHIZHI_DYNAMIC_BOUNDARY in self.description
        ):
            raise ValueError("子智能体标识、名称或说明不能包含提示词保留分隔标记。")
        _validate_resource_lists(
            self.tool_names,
            self.mcp_tool_ids,
            self.skills_mode,
            self.skill_asset_keys,
            self.startup_skill_asset_key,
            is_subagent=True,
        )
        return self

    def to_definition(self) -> AgentDefinition:
        return AgentDefinition(
            agent_id=self.agent_id,
            agent_key=self.agent_key,
            name=self.name,
            description=self.description,
            prompt_id=self.prompt_id,
            model_id=self.model_id,
            enabled=self.enabled,
            tool_groups=dict(self.tool_groups),
            tools_mode=self.tools_mode,
            tool_names=self.tool_names,
            mcp_mode=self.mcp_mode,
            mcp_tool_ids=self.mcp_tool_ids,
            skills_mode=self.skills_mode,
            skill_asset_keys=self.skill_asset_keys,
            startup_skill_asset_key=self.startup_skill_asset_key,
            max_iterations=self.max_iterations,
            timeout_seconds=self.timeout_seconds,
        )


class ManagedAgentConfig(BaseModel):
    """JSON payload stored in zhizhi_agent.config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    main: MainAgentConfig
    subagents: tuple[SubAgentDefinition, ...] = Field(default=(), max_length=16)
    max_delegations: StrictInt = Field(default=8, ge=0, le=32)

    @model_validator(mode="after")
    def unique_subagents(self) -> ManagedAgentConfig:
        if len({child.agent_id for child in self.subagents}) != len(self.subagents):
            raise ValueError("同一智能体内子智能体 ID 不能重复。")
        if len({child.agent_key for child in self.subagents}) != len(self.subagents):
            raise ValueError("同一智能体内子智能体调用标识不能重复。")
        if len({child.name for child in self.subagents}) != len(self.subagents):
            raise ValueError("同一智能体内子智能体名称不能重复。")
        if any(child.enabled and not child.description.strip() for child in self.subagents):
            raise ValueError("启用的子智能体必须填写用途说明。")
        return self


def _validate_main_vs_subagents(
    *,
    main_id: str,
    main_key: str,
    main_name: str,
    subagents: tuple[SubAgentDefinition, ...],
) -> None:
    normalized_main = main_name.strip()
    if not normalized_main:
        raise ValueError("主智能体名称不能为空。")
    if main_id and any(child.agent_id == main_id for child in subagents):
        raise ValueError("子智能体 ID 不能与主智能体重复。")
    if any(child.agent_key == main_key for child in subagents):
        raise ValueError("子智能体调用标识不能与主智能体重复。")
    if any(child.name.strip() == normalized_main for child in subagents):
        raise ValueError("子智能体名称不能与主智能体重复。")


class ManagedAgentRecord(BaseModel):
    """Complete organization-owned MainAgent record persisted in zhizhi_agent."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=AGENT_ID_PATTERN)
    tenant_id: str = Field(min_length=1, max_length=64)
    owner_scope_type: Literal["tenant", "organization_unit"]
    owner_organization_unit_id: str = ""
    agent_key: str = Field(pattern=AGENT_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    status: Literal["active", "inactive"] = "active"
    config: ManagedAgentConfig
    version: int = Field(default=1, ge=1)
    updated_by_admin_user_id: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @model_validator(mode="after")
    def check_consistency(self) -> ManagedAgentRecord:
        if (self.owner_scope_type == "tenant") == bool(self.owner_organization_unit_id):
            raise ValueError("组织范围不正确。")
        if (
            ZHIZHI_DYNAMIC_BOUNDARY in self.agent_key
            or ZHIZHI_DYNAMIC_BOUNDARY in self.name
            or ZHIZHI_DYNAMIC_BOUNDARY in self.description
        ):
            raise ValueError("智能体标识、名称或说明不能包含提示词保留分隔标记。")
        _validate_main_vs_subagents(
            main_id=self.id,
            main_key=self.agent_key,
            main_name=self.name,
            subagents=self.config.subagents,
        )
        return self

    def main_definition(self) -> AgentDefinition:
        main = self.config.main
        return AgentDefinition(
            agent_id=self.id,
            agent_key=self.agent_key,
            name=self.name,
            description=self.description,
            prompt_id=main.prompt_id,
            model_id=main.model_id,
            vision_model_id=main.vision_model_id,
            auto_title_enabled=main.auto_title_enabled,
            title_model_id=main.title_model_id,
            enabled=self.status == "active",
            tool_groups=dict(main.tool_groups),
            tools_mode=main.tools_mode,
            tool_names=main.tool_names,
            mcp_mode=main.mcp_mode,
            mcp_tool_ids=main.mcp_tool_ids,
            skills_mode=main.skills_mode,
            skill_asset_keys=main.skill_asset_keys,
            startup_skill_asset_key=main.startup_skill_asset_key,
            max_iterations=main.max_iterations,
            slash_menu=main.slash_menu,
        )

    def subagent_definitions(self) -> tuple[AgentDefinition, ...]:
        return tuple(child.to_definition() for child in self.config.subagents)

    def all_definitions(self) -> tuple[AgentDefinition, ...]:
        return (self.main_definition(), *self.subagent_definitions())

    def enabled_definitions(self) -> tuple[AgentDefinition, ...]:
        if self.status != "active":
            return ()
        return (
            self.main_definition(),
            *(child.to_definition() for child in self.config.subagents if child.enabled),
        )


class ManagedAgentCreate(BaseModel):
    """Create one organization-owned MainAgent with an immutable agent_key."""

    model_config = ConfigDict(extra="forbid")

    scope_type: Literal["tenant", "organization_unit"] = "tenant"
    organization_unit_id: str = ""
    agent_key: str = Field(pattern=AGENT_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    status: Literal["active", "inactive"] = "active"
    config: ManagedAgentConfig
    grant_to_owner: StrictBool = True
    include_descendants: StrictBool = True

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_create(self) -> ManagedAgentCreate:
        if (self.scope_type == "tenant") == bool(self.organization_unit_id):
            raise ValueError("组织范围不正确。")
        if self.status == "inactive" and self.grant_to_owner:
            raise ValueError("停用状态的智能体不能同时授予当前组织。")
        if (
            ZHIZHI_DYNAMIC_BOUNDARY in self.agent_key
            or ZHIZHI_DYNAMIC_BOUNDARY in self.name
            or ZHIZHI_DYNAMIC_BOUNDARY in self.description
        ):
            raise ValueError("智能体标识、名称或说明不能包含提示词保留分隔标记。")
        _validate_main_vs_subagents(
            main_id="",
            main_key=self.agent_key,
            main_name=self.name,
            subagents=self.config.subagents,
        )
        return self


class ManagedAgentUpdate(BaseModel):
    """Update one organization-owned MainAgent; agent_key is immutable after creation."""

    model_config = ConfigDict(extra="forbid")

    agent_key: str | None = Field(default=None, pattern=AGENT_KEY_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    status: Literal["active", "inactive"] = "active"
    config: ManagedAgentConfig
    version: StrictInt = Field(ge=1)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_update(self) -> ManagedAgentUpdate:
        if not self.name.strip():
            raise ValueError("主智能体名称不能为空。")
        if (
            (self.agent_key is not None and ZHIZHI_DYNAMIC_BOUNDARY in self.agent_key)
            or ZHIZHI_DYNAMIC_BOUNDARY in self.name
            or ZHIZHI_DYNAMIC_BOUNDARY in self.description
        ):
            raise ValueError("智能体标识、名称或说明不能包含提示词保留分隔标记。")
        return self


class ManagedAgentClone(BaseModel):
    """Clone an existing visible MainAgent into the caller's organization with a new agent_key."""

    model_config = ConfigDict(extra="forbid")

    scope_type: Literal["tenant", "organization_unit"] = "tenant"
    organization_unit_id: str = ""
    agent_key: str = Field(pattern=AGENT_KEY_PATTERN)
    name: str = Field(default="", max_length=128)
    grant_to_owner: StrictBool = True
    include_descendants: StrictBool = True

    @model_validator(mode="after")
    def validate_clone(self) -> ManagedAgentClone:
        if (self.scope_type == "tenant") == bool(self.organization_unit_id):
            raise ValueError("组织范围不正确。")
        if ZHIZHI_DYNAMIC_BOUNDARY in self.agent_key or ZHIZHI_DYNAMIC_BOUNDARY in self.name:
            raise ValueError("智能体标识或名称不能包含提示词保留分隔标记。")
        return self


class DefaultAgentUpdate(BaseModel):
    """Set or inherit the default MainAgent for one organization scope."""

    model_config = ConfigDict(extra="forbid")

    scope_type: Literal["tenant", "organization_unit"] = "tenant"
    organization_unit_id: str = ""
    mode: Literal["inherit", "configured"] = "configured"
    agent_id: str = Field(default="", max_length=64)
    version: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def validate_default(self) -> DefaultAgentUpdate:
        if (self.scope_type == "tenant") == bool(self.organization_unit_id):
            raise ValueError("组织范围不正确。")
        if self.scope_type == "tenant" and self.mode == "inherit":
            raise ValueError("租户顶层没有上级配置可继承。")
        if self.scope_type != "tenant" and self.mode == "configured" and not self.agent_id.strip():
            raise ValueError(
                "组织单元选择本级指定时，必须选择一个默认主智能体；如需跟随上级请选择继承上级。"
            )
        return self
