"""Read-only Runtime capabilities for 致知."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from pydantic import BaseModel, ConfigDict, SkipValidation

from gewu_agent_runtime.builtins import ask_user_tool, skill
from gewu_agent_runtime.builtins.files import FileToolDescriptionProfile, build_file_tools
from gewu_agent_runtime.tools import Tool, ToolSet
from gewu_agent_runtime.workspace import (
    AccessMode,
    InMemoryWorkspaceBackend,
    WorkspaceBackend,
    WorkspaceMount,
    WorkspaceSession,
)


class ReadOnlyWorkspaceBackends(BaseModel):
    """Tenant backend followed by root-to-leaf organization backends."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    tenant: SkipValidation[WorkspaceBackend] | None = None
    organization: tuple[SkipValidation[WorkspaceBackend], ...] = ()


_FILE_TOOL_DESCRIPTION_PROFILE = FileToolDescriptionProfile(
    relative_root="the default active organization workspace",
    writable_root="no workspace roots",
    read_only_directories_subject="Directories in mounted tenant and organization roots",
    read_only_files="files in mounted tenant or organization roots",
    read_only_files_subject="Files in mounted tenant or organization roots",
    read_only_paths_subject="Mounted tenant and organization paths",
    default_root_name="active organization workspace root",
    glob_absolute_example="/workspace/tenant/**/*.md",
    mounted_path_pattern="/workspace/...",
    list_discovery_guidance=(
        "Use list to discover the read-only tenant and organization roots mounted for this turn."
    ),
)


def build_read_only_workspace(backends: ReadOnlyWorkspaceBackends) -> WorkspaceSession:
    """Expose authorized tenant knowledge plus every authorized ancestor on the active organization path."""

    mounts: list[WorkspaceMount] = []
    if backends.tenant is not None:
        mounts.append(
            WorkspaceMount(
                mount_id="tenant",
                mount_path="/workspace/tenant",
                access_mode=AccessMode.READ_ONLY,
                backend=backends.tenant,
            )
        )
    for index, backend in enumerate(backends.organization, start=1):
        mounts.append(
            WorkspaceMount(
                mount_id=f"organization-{index}",
                mount_path=f"/workspace/organization-{index}",
                access_mode=AccessMode.READ_ONLY,
                backend=backend,
            )
        )
    if not mounts:
        mounts.append(
            WorkspaceMount(
                mount_id="empty",
                mount_path="/workspace/empty",
                access_mode=AccessMode.READ_ONLY,
                backend=InMemoryWorkspaceBackend(),
            )
        )
    default_root = mounts[-1].mount_path
    return WorkspaceSession(tuple(mounts), default_root=default_root)


def build_read_only_tool_set(
    *,
    ask_timeout_seconds: int = 300,
    business_data: Tool | None = None,
    mcp_tools: Sequence[Tool] = (),
    delegate_agent: Tool | None = None,
    allowed_tool_names: Collection[str] | None = None,
) -> ToolSet:
    """Build the explicit server-safe read-only tool whitelist."""

    allowed = frozenset(allowed_tool_names) if allowed_tool_names is not None else None
    file_tools = {tool.name: tool for tool in build_file_tools(_FILE_TOOL_DESCRIPTION_PROFILE)}
    candidates: list[Tool] = [
        file_tools["list"],
        file_tools["read"],
        file_tools["glob"],
        file_tools["grep"],
        skill,
        ask_user_tool(timeout_seconds=ask_timeout_seconds),
    ]
    tools: list[Tool] = [tool for tool in candidates if allowed is None or tool.name in allowed]
    if business_data is not None and (allowed is None or "query_business_data" in allowed):
        if business_data.name != "query_business_data" or business_data.writes_workspace:
            raise ValueError("Only the read-only MCP query_business_data capability may be added.")
        tools.append(business_data)
    if delegate_agent is not None and (allowed is None or "delegate_agent" in allowed):
        if delegate_agent.name != "delegate_agent" or delegate_agent.writes_workspace:
            raise ValueError("delegate_agent must not write to the workspace.")
        tools.append(delegate_agent)
    seen_names = {tool.name for tool in tools}
    for mcp_tool in mcp_tools:
        if mcp_tool.writes_workspace:
            raise ValueError(f"MCP tool {mcp_tool.name} must not write to the workspace.")
        if mcp_tool.name in seen_names:
            continue
        seen_names.add(mcp_tool.name)
        tools.append(mcp_tool)
    return ToolSet(tuple(tools), name="zhizhi-read-only", version="v1")
