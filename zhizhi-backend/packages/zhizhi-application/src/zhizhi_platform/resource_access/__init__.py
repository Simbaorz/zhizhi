"""Unified resource grant models, policies, and repository for Zhizhi."""

from zhizhi_platform.resource_access.domain import (
    GLOBAL_RESOURCE_TYPES,
    ORGANIZATION_RESOURCE_TYPES,
    ResourceGrant,
    ResourceScope,
    ResourceType,
)
from zhizhi_platform.resource_access.models import (
    GRANT_MODELS,
    AgentGrantModel,
    DataSourceGrantModel,
    FilesGrantModel,
    GitGrantModel,
    McpToolGrantModel,
    ModelGrantModel,
    ResourceGrantModel,
    SceneGrantModel,
    SkillGrantModel,
    SystemPromptGrantModel,
)
from zhizhi_platform.resource_access.repository import (
    ResourceAccessRepository,
    grant_record,
    resolve_active_org_path,
    shared_root_id,
)
from zhizhi_platform.resource_access.service import (
    GrantTreeNode,
    GrantTreeSaveItem,
    GrantTreeSaveRequest,
    ResourceEntry,
    ResourceGrantAdminService,
)

__all__ = [
    "AgentGrantModel",
    "DataSourceGrantModel",
    "FilesGrantModel",
    "GLOBAL_RESOURCE_TYPES",
    "GRANT_MODELS",
    "GitGrantModel",
    "GrantTreeNode",
    "GrantTreeSaveItem",
    "GrantTreeSaveRequest",
    "McpToolGrantModel",
    "ModelGrantModel",
    "ORGANIZATION_RESOURCE_TYPES",
    "ResourceAccessRepository",
    "ResourceEntry",
    "ResourceGrant",
    "ResourceGrantAdminService",
    "ResourceGrantModel",
    "ResourceScope",
    "ResourceType",
    "SceneGrantModel",
    "SkillGrantModel",
    "SystemPromptGrantModel",
    "grant_record",
    "resolve_active_org_path",
    "shared_root_id",
]
