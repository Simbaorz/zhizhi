"""One grant contract for models, sources, repositories, tools, prompts, assets, and agents."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from zhizhi_platform.iam.identity import AccessScope, ScopeType

ResourceType = Literal[
    "model", "data_source", "git", "skill", "scene", "files", "mcp_tool", "system_prompt", "agent"
]
ResourceScope = Literal["tenant", "organization_unit"]
ORGANIZATION_RESOURCE_TYPES = frozenset({"skill", "scene", "files", "agent"})
EXACT_NODE_ONLY_RESOURCE_TYPES = frozenset({"files"})
GLOBAL_RESOURCE_TYPES = frozenset({"model", "data_source", "git", "mcp_tool", "system_prompt"})


class ResourceGrant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = ""
    resource_type: ResourceType
    resource_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1)
    scope_type: ResourceScope
    organization_unit_id: str = ""
    include_descendants: StrictBool = False
    status: Literal["active", "inactive"] = "active"
    version: int = Field(default=0, ge=0)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @model_validator(mode="after")
    def validate_grant(self) -> "ResourceGrant":
        if self.scope_type == "tenant" and self.organization_unit_id:
            raise ValueError("Tenant grants cannot specify an organization_unit_id.")
        if self.scope_type == "organization_unit" and not self.organization_unit_id:
            raise ValueError("Organization-unit grants require organization_unit_id.")
        if self.include_descendants and self.resource_type in EXACT_NODE_ONLY_RESOURCE_TYPES:
            raise ValueError(
                "File workspace resources use exact-node grants and cannot share to descendants."
            )
        return self

    def allows(self, actor: AccessScope) -> bool:
        if self.status != "active" or self.tenant_id != actor.tenant_id:
            return False
        if self.resource_type in EXACT_NODE_ONLY_RESOURCE_TYPES:
            return (
                self.scope_type == actor.scope_type.value
                and self.organization_unit_id == actor.organization_unit_id
            )
        if self.scope_type == "tenant":
            return actor.scope_type is ScopeType.TENANT or self.include_descendants
        # organization_unit grant
        if actor.organization_unit_id == self.organization_unit_id:
            return True
        return self.include_descendants and self.organization_unit_id in actor.organization_unit_ids
