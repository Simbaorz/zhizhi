"""Code-owned variable and condition keys shared by administration and execution."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

CUSTOM_KEY = re.compile(r"custom\.[a-z][a-z0-9_]{0,63}\Z")
SERVICE_KEY = re.compile(r"mcp\.[a-z][a-z0-9_]{0,63}\Z")
VARIABLE_TOKEN = re.compile(r"\{\{\s*([a-z][a-z0-9_.]*)\s*\}\}")


class VariableDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    description: str
    category: Literal["system", "session", "custom"]
    example: str = ""
    generated: bool = False
    quoted: bool = False
    prompt_allowed: bool = True


class ConditionDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    description: str


def _system(
    key: str, name: str, description: str, example: str, *, generated: bool = False
) -> VariableDefinition:
    return VariableDefinition(
        key=f"system.{key}",
        name=name,
        description=description,
        category="system",
        example=example,
        generated=generated,
    )


def _session(
    key: str,
    name: str,
    description: str,
    example: str,
    *,
    quoted: bool = True,
    prompt_allowed: bool = True,
    generated: bool = False,
) -> VariableDefinition:
    return VariableDefinition(
        key=f"session.{key}",
        name=name,
        description=description,
        category="session",
        example=example,
        generated=generated,
        quoted=quoted,
        prompt_allowed=prompt_allowed,
    )


VARIABLES = (
    _system(
        "assistant_name",
        "助手名称",
        "当前 Agent 配置中的名称；主、子智能体分别使用各自名称。预览值为模拟值。",
        "致知",
    ),
    _system("language", "回复语言", "服务端 agent.language 配置。", "zh-CN"),
    _system(
        "available_tool_names",
        "当前工具列表",
        "由本轮实际工具集合生成，使用逗号分隔；无工具时为 none。",
        "list, read, glob, grep, skill, ask_user",
        generated=True,
    ),
    _system(
        "available_subagents_text",
        "可委派子智能体",
        "委派工具可用时，由当前智能体配置生成已启用子智能体的调用标识 agent_key、名称和职责 JSON 列表；不包含内部 agent_id。否则为 []。预览可模拟。",
        '[{"agent_key":"orders","name":"订单专员","description":"核实订单状态"}]',
    ),
    _system(
        "max_delegations",
        "每轮最多委派次数",
        "当前智能体的每轮委派总上限，不是剩余次数；委派不可用时为 0。预览可模拟。",
        "8",
    ),
    _system(
        "workspace.readable_roots_text",
        "可读目录列表",
        "Workspace 存在时生成 Markdown 格式的只读逻辑根目录列表。",
        "- `/workspace/tenant`",
        generated=True,
    ),
    _system(
        "workspace.relative_root",
        "相对路径根目录",
        "当前 Workspace 的相对路径根目录。",
        "/workspace/tenant",
        generated=True,
    ),
    _session("group_id", "业务会话标识", "可信对话请求中的会话分组 ID。", "example-conversation"),
    _session("user_id", "用户标识", "经可信接入校验的当前用户 ID。", "example-user"),
    _session("user_name", "用户姓名", "当前提问人的姓名。", "示例用户"),
    _session("email", "用户邮箱", "当前身份的邮箱，可能为空。", ""),
    _session("tenant_id", "租户标识", "服务端组织解析后的租户 ID。", "example-tenant"),
    _session("tenant_code", "租户编码", "当前会话归属租户编码。", "ACME"),
    _session("tenant_name", "租户名称", "数据库中解析的租户名称。", "示例企业"),
    _session(
        "organization_id",
        "组织节点标识",
        "当前会话所处最底层组织节点 ID；租户级会话为空。",
        "example-org-unit",
    ),
    _session(
        "organization_code",
        "组织节点编码",
        "当前会话所处最底层组织节点外部编码；租户级会话为空。",
        "DEPT-RD",
    ),
    _session(
        "organization_name",
        "组织节点名称",
        "当前会话所处最底层组织节点名称；租户级会话为空。",
        "研发中心",
    ),
    _session(
        "organization_path",
        "组织路径",
        "从根到叶的组织节点名称路径，使用 / 分隔。",
        "总部 / 研发中心",
    ),
    _session(
        "default_scene_name",
        "默认场景名称",
        "当前组织可用的默认场景（当前运行时暂未自动填充默认场景，默认为空字符串）。",
        "知识排查",
        quoted=False,
    ),
    _session(
        "default_scene_path",
        "默认场景入口",
        "默认场景的 Workspace 逻辑路径（当前运行时暂未自动填充默认场景，默认为空字符串）。",
        "/workspace/tenant/.scenes/知识排查",
        quoted=False,
    ),
    _session(
        "default_scene_skill_name",
        "默认场景绑定技能",
        "默认场景绑定的技能名称（当前运行时暂未自动填充默认场景，默认为空字符串）。",
        "knowledge-check",
        quoted=False,
    ),
    _session(
        "authorization",
        "会话鉴权（含 Bearer 前缀）",
        "来自对话请求头 Authorization，自动保证带 Bearer 前缀（未传时为空；仅当前请求内存生效、仅供 MCP 使用，不可用于系统提示词）。",
        "Bearer example-token",
        quoted=False,
        prompt_allowed=False,
    ),
    _session(
        "authorization_token",
        "会话鉴权令牌（无 Bearer 前缀）",
        "来自对话请求头 Authorization，自动去除 Bearer 前缀后的令牌值（未传时为空；仅当前请求内存生效、仅供 MCP 使用，不可用于系统提示词）。",
        "example-token",
        quoted=False,
        prompt_allowed=False,
    ),
    _session(
        "uuid",
        "工具调用 UUID",
        "每次调用 MCP 工具时实时生成的 UUID v4，用于工具请求头或参数绑定；同一次工具调用内复用，下一次调用重新生成。",
        "550e8400-e29b-41d4-a716-446655440000",
        quoted=False,
        prompt_allowed=False,
        generated=True,
    ),
)
VARIABLES_BY_KEY = {value.key: value for value in VARIABLES}

CONDITIONS = tuple(
    ConditionDefinition(key=key, name=name, description=description)
    for key, name, description in (
        ("always", "始终出现", "不依赖运行时条件。"),
        (
            "workspace_available",
            "只读工作空间可用",
            "存在只读文件浏览或读取工具；执行接入时应使用已装配的只读 Workspace。",
        ),
        (
            "file_read_available",
            "文件读能力可用",
            "list、read、glob、grep 中至少一个进入本轮工具集合。",
        ),
        ("ask_user_available", "追问用户工具可用", "ask_user 进入本轮工具集合。"),
        (
            "delegate_agent_available",
            "子智能体委派可用",
            "delegate_agent 进入当前主智能体的实际工具集合；须满足 Agent 工具选择、启用子智能体和委派额度。子智能体不具备此能力。",
        ),
        (
            "skill_available",
            "技能加载工具可用",
            "skill 进入本轮工具集合，不等于目录中一定存在技能。",
        ),
        ("business_data_available", "业务数据查询可用", "query_business_data 进入本轮工具集合。"),
        (
            "scene_available",
            "场景读取能力可用",
            "当前工具包含 read；实际场景目录仍由服务端按读取能力和资源权限筛选。",
        ),
        ("default_scene_available", "默认场景可用", "当前会话有可用的默认场景。"),
        (
            "default_scene_skill_available",
            "默认场景绑定技能可用",
            "当前会话的默认场景有可用的绑定技能。",
        ),
        ("query_config_changed", "会话查询配置已变化", "当前业务查询配置与会话快照不一致。"),
    )
)
CONDITIONS_BY_KEY = {value.key: value for value in CONDITIONS}
