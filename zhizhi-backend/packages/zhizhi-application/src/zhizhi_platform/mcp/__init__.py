"""Generic MCP registry, argument/header injection, and runtime binding."""

from zhizhi_platform.mcp.arguments import inject_arguments, model_schema
from zhizhi_platform.mcp.client import McpCredentialCipher, McpRemoteClient, check_definitions
from zhizhi_platform.mcp.domain import (
    RESERVED_BUILTIN_TOOL_NAMES,
    McpHeaderInput,
    McpHeaderSpec,
    McpProfile,
    McpSelection,
    McpServerInput,
    McpServerRecord,
    McpServerVariablesUpdate,
    McpToolRecord,
    McpToolUpdate,
    public_tool_name,
)
from zhizhi_platform.mcp.images import (
    McpImageRequestContext,
    McpImageStore,
    McpToolError,
    McpToolResult,
)
from zhizhi_platform.mcp.models import McpServerModel, McpToolModel
from zhizhi_platform.mcp.repository import McpRepository
from zhizhi_platform.mcp.response_budget import McpResponseBudget
from zhizhi_platform.mcp.runtime import ManagedMcpRuntime, ManagedMcpTool, ToolImageAnalyzer
from zhizhi_platform.mcp.service import McpCatalogService

__all__ = [
    "ManagedMcpRuntime",
    "ManagedMcpTool",
    "McpCatalogService",
    "McpCredentialCipher",
    "McpHeaderInput",
    "McpHeaderSpec",
    "McpImageRequestContext",
    "McpImageStore",
    "McpProfile",
    "McpRemoteClient",
    "McpRepository",
    "McpResponseBudget",
    "McpSelection",
    "McpServerInput",
    "McpServerModel",
    "McpServerRecord",
    "McpServerVariablesUpdate",
    "McpToolError",
    "McpToolModel",
    "McpToolRecord",
    "McpToolResult",
    "McpToolUpdate",
    "RESERVED_BUILTIN_TOOL_NAMES",
    "ToolImageAnalyzer",
    "check_definitions",
    "inject_arguments",
    "model_schema",
    "public_tool_name",
]
