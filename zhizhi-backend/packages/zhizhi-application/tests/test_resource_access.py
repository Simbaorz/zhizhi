"""Tests for unified resource authorization on Zhizhi's arbitrary-depth organization tree."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from zhizhi_platform.iam.adapters.mysql.models import OrganizationUnitModel, TenantModel
from zhizhi_platform.iam.identity import AccessScope, OrganizationUnitRef, ScopeType
from zhizhi_platform.iam.models import (
    AdminPermission,
    AdminScopeRef,
    AdminScopeType,
    AdminSessionUser,
    AdminTenantMember,
    AdminTenantRole,
    AdminTenantScope,
    AdminUser,
)
from zhizhi_platform.prompt_management.presets import (
    DEFAULT_ASSISTANT_PROMPT_ID,
    seed_prompt_presets,
)
from zhizhi_platform.resource_access.domain import ResourceGrant
from zhizhi_platform.resource_access.repository import ResourceAccessRepository
from zhizhi_platform.resource_access.service import (
    GrantTreeSaveItem,
    GrantTreeSaveRequest,
    ResourceGrantAdminService,
)
from zhizhi_platform.schema import ensure_schema


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    await ensure_schema(engine, auto_create=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _super_admin() -> AdminSessionUser:
    return AdminSessionUser(
        user=AdminUser(
            id="super-1",
            username="root",
            password_hash="hash",
            display_name="Root",
            is_super=True,
        )
    )


async def _seed_three_level_org(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[str, str, str, str]:
    tenant_id = "tenant-1"
    dept_id = "org-dept-1"
    sub_dept_id = "org-subdept-1"
    team_id = "org-team-1"
    async with sessions() as session, session.begin():
        session.add(
            TenantModel(
                id=tenant_id,
                tenant_code="acme",
                normalized_tenant_code="acme",
                storage_key="acme",
                tenant_name="Acme Corp",
                status="active",
            )
        )
        session.add_all(
            [
                OrganizationUnitModel(
                    id=dept_id,
                    tenant_id=tenant_id,
                    parent_id=None,
                    external_key="eng",
                    normalized_external_key="eng",
                    storage_key="eng",
                    name="研发中心",
                    unit_type="department",
                    status="active",
                    sort_order=1,
                ),
                OrganizationUnitModel(
                    id=sub_dept_id,
                    tenant_id=tenant_id,
                    parent_id=dept_id,
                    external_key="platform",
                    normalized_external_key="platform",
                    storage_key="platform",
                    name="平台工程部",
                    unit_type="department",
                    status="active",
                    sort_order=1,
                ),
                OrganizationUnitModel(
                    id=team_id,
                    tenant_id=tenant_id,
                    parent_id=sub_dept_id,
                    external_key="ai-team",
                    normalized_external_key="ai-team",
                    storage_key="ai-team",
                    name="智能体小组",
                    unit_type="team",
                    status="active",
                    sort_order=1,
                ),
            ]
        )
    return tenant_id, dept_id, sub_dept_id, team_id


async def test_arbitrary_depth_org_tree_grants_exact_vs_descendants(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await seed_prompt_presets(sessions)
    tenant_id, dept_id, sub_dept_id, team_id = await _seed_three_level_org(sessions)

    repo = ResourceAccessRepository(sessions)
    service = ResourceGrantAdminService(sessions, repo)
    admin = _super_admin()

    # Grant preset prompt ONLY to dept_id without descendants
    saved = await service.save(
        admin,
        ResourceGrant(
            tenant_id=tenant_id,
            scope_type="organization_unit",
            organization_unit_id=dept_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            include_descendants=False,
        ),
    )
    assert saved.version == 1

    dept_scope = AccessScope(
        tenant_id=tenant_id,
        scope_type=ScopeType.ORGANIZATION_UNIT,
        organization_path=(OrganizationUnitRef(id=dept_id, external_key="eng", name="研发中心"),),
    )
    team_scope = AccessScope(
        tenant_id=tenant_id,
        scope_type=ScopeType.ORGANIZATION_UNIT,
        organization_path=(
            OrganizationUnitRef(id=dept_id, external_key="eng", name="研发中心"),
            OrganizationUnitRef(id=sub_dept_id, external_key="platform", name="平台工程部"),
            OrganizationUnitRef(id=team_id, external_key="ai-team", name="智能体小组"),
        ),
    )

    assert await repo.allowed_ids("system_prompt", dept_scope) == {DEFAULT_ASSISTANT_PROMPT_ID}
    assert await repo.allowed_ids("system_prompt", team_scope) == set()

    # Now enable include_descendants on dept_id -> 3-level leaf team inherits it!
    await service.save(
        admin,
        ResourceGrant(
            tenant_id=tenant_id,
            scope_type="organization_unit",
            organization_unit_id=dept_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            include_descendants=True,
            version=saved.version,
        ),
    )
    assert await repo.allowed_ids("system_prompt", team_scope) == {DEFAULT_ASSISTANT_PROMPT_ID}

    # Tree view reflects inheritance across all 3 levels
    tree = await service.tree(admin, tenant_id, "system_prompt", DEFAULT_ASSISTANT_PROMPT_ID)
    nodes_by_unit = {n["organization_unit_id"]: n for n in tree["nodes"]}
    assert nodes_by_unit[dept_id]["granted"] is True
    assert nodes_by_unit[dept_id]["include_descendants"] is True
    assert nodes_by_unit[sub_dept_id]["inherited"] is True
    assert nodes_by_unit[team_id]["inherited"] is True

    # Batch save_tree switches grant to tenant-wide
    updated_tree = await service.save_tree(
        admin,
        GrantTreeSaveRequest(
            tenant_id=tenant_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            nodes=[
                GrantTreeSaveItem(
                    scope_type="tenant",
                    organization_unit_id="",
                    granted=True,
                    include_descendants=True,
                )
            ],
        ),
    )
    tenant_node = next(n for n in updated_tree["nodes"] if n["scope_type"] == "tenant")
    assert tenant_node["granted"] is True

    # Page view for leaf team shows inherited tenant grant
    page = await service.page(
        admin,
        AdminScopeRef(
            scope_type=AdminScopeType.ORGANIZATION_UNIT,
            scope_tenant_id=tenant_id,
            scope_organization_unit_id=team_id,
        ),
        "system_prompt",
    )
    assert page["can_edit"] is True
    assert any(g.resource_id == DEFAULT_ASSISTANT_PROMPT_ID for g in page["grants"])


async def test_grant_tree_supports_descendants_for_agents_and_validates_nodes(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ApplicationError
    from zhizhi.assets import SharedAssetModel
    from zhizhi_platform.agents.models import AgentModel
    from zhizhi_platform.resource_access.repository import shared_root_id

    tenant_id, dept_id, sub_dept_id, _team_id = await _seed_three_level_org(sessions)
    async with sessions() as session, session.begin():
        session.add_all(
            [
                AgentModel(
                    id="agent-1",
                    tenant_id=tenant_id,
                    owner_scope_type="tenant",
                    owner_organization_unit_id="",
                    agent_key="assistant_main",
                    name="主助手",
                    description="",
                    status="active",
                    config={
                        "main": {"prompt_id": DEFAULT_ASSISTANT_PROMPT_ID, "model_id": "m-1"},
                        "subagents": [],
                        "max_delegations": 4,
                    },
                    version=1,
                    updated_by_admin_user_id="super-1",
                ),
                SharedAssetModel(
                    id="asset-skill-1",
                    asset_key="skill-1",
                    kind="skill",
                    scope_type="tenant",
                    tenant_id=tenant_id,
                    name="技能一",
                    normalized_name="技能一",
                    description="",
                    status="enabled",
                    content_hash="h1",
                    source="manual",
                    created_by_admin_user_id="super-1",
                    updated_by_admin_user_id="super-1",
                ),
                SharedAssetModel(
                    id="asset-scene-1",
                    asset_key="scene-1",
                    kind="scene",
                    scope_type="tenant",
                    tenant_id=tenant_id,
                    name="场景一",
                    normalized_name="场景一",
                    description="",
                    status="enabled",
                    content_hash="h2",
                    source="manual",
                    created_by_admin_user_id="super-1",
                    updated_by_admin_user_id="super-1",
                ),
            ]
        )
    service = ResourceGrantAdminService(sessions, ResourceAccessRepository(sessions))
    admin = _super_admin()

    # Agent, skill, scene all support descendant inheritance; only files is exact-node-only.
    for resource_type, resource_id in (
        ("agent", "agent-1"),
        ("skill", "skill-1"),
        ("scene", "scene-1"),
    ):
        tree = await service.tree(admin, tenant_id, resource_type, resource_id)
        assert tree["supports_descendants"] is True
    files_tree = await service.tree(
        admin, tenant_id, "files", shared_root_id(tenant_id, "tenant", "")
    )
    assert files_tree["supports_descendants"] is False

    # Saving agent grant tree preserves include_descendants=True and computes inheritance.
    saved_agent_tree = await service.save_tree(
        admin,
        GrantTreeSaveRequest(
            tenant_id=tenant_id,
            resource_type="agent",
            resource_id="agent-1",
            nodes=[
                GrantTreeSaveItem(
                    scope_type="organization_unit",
                    organization_unit_id=dept_id,
                    granted=True,
                    include_descendants=True,
                )
            ],
        ),
    )
    by_unit = {n["organization_unit_id"]: n for n in saved_agent_tree["nodes"]}
    assert by_unit[dept_id]["include_descendants"] is True
    assert by_unit[sub_dept_id]["inherited"] is True

    # Non-existent or cross-tenant resource rejected
    with pytest.raises(ApplicationError, match="不存在或不属于当前租户"):
        await service.save_tree(
            admin,
            GrantTreeSaveRequest(
                tenant_id=tenant_id,
                resource_type="agent",
                resource_id="missing-agent",
                nodes=[
                    GrantTreeSaveItem(
                        scope_type="organization_unit",
                        organization_unit_id=dept_id,
                        granted=True,
                    )
                ],
            ),
        )

    # Invalid org unit rejected
    with pytest.raises(ApplicationError):
        await service.save_tree(
            admin,
            GrantTreeSaveRequest(
                tenant_id=tenant_id,
                resource_type="agent",
                resource_id="agent-1",
                nodes=[
                    GrantTreeSaveItem(
                        scope_type="organization_unit",
                        organization_unit_id="non-existent-ou",
                        granted=True,
                    )
                ],
            ),
        )

    # Duplicate nodes rejected
    with pytest.raises(ApplicationError):
        await service.save_tree(
            admin,
            GrantTreeSaveRequest(
                tenant_id=tenant_id,
                resource_type="agent",
                resource_id="agent-1",
                nodes=[
                    GrantTreeSaveItem(
                        scope_type="organization_unit",
                        organization_unit_id=dept_id,
                        granted=True,
                    ),
                    GrantTreeSaveItem(
                        scope_type="organization_unit",
                        organization_unit_id=dept_id,
                        granted=False,
                    ),
                ],
            ),
        )


async def test_resource_grant_rbac_and_global_resource_guard(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ApplicationError
    from zhizhi_platform.iam.models import (
        AdminPermission,
        AdminTenantMember,
        AdminTenantRole,
        AdminTenantScope,
    )
    from zhizhi_platform.llm.adapters.mysql.models import LLMConfigModel

    tenant_id, dept_id, _sub_dept_id, _team_id = await _seed_three_level_org(sessions)
    async with sessions() as session, session.begin():
        session.add(
            LLMConfigModel(
                id="model-global-1",
                alias="qwen-max",
                display_name="Qwen Max",
                provider="openai_compatible",
                protocol="openai_chat_completions",
                model_name="qwen-max",
                endpoint_url="https://api.example.internal/v1",
                status="active",
            )
        )

    def _tenant_user(uid: str, perm_codes: tuple[str, ...]) -> AdminSessionUser:
        return AdminSessionUser(
            user=AdminUser(
                id=uid,
                username=uid,
                password_hash="hash",
                display_name=uid,
                is_super=False,
            ),
            tenant_members=(
                AdminTenantMember(
                    id=f"m-{uid}",
                    admin_user_id=uid,
                    tenant_id=tenant_id,
                    status="active",
                    roles=(
                        AdminTenantRole(
                            id=f"tr-{uid}",
                            tenant_member_id=f"m-{uid}",
                            role_id=f"r-{uid}",
                            permissions=tuple(
                                AdminPermission(
                                    id=f"p-{uid}-{code}",
                                    permission_code=code,
                                    permission_name=code,
                                )
                                for code in perm_codes
                            ),
                        ),
                    ),
                    scopes=(
                        AdminTenantScope(
                            id=f"s-{uid}",
                            tenant_member_id=f"m-{uid}",
                            scope=AdminScopeRef(
                                scope_type=AdminScopeType.TENANT,
                                scope_tenant_id=tenant_id,
                            ),
                        ),
                    ),
                ),
            ),
        )

    service = ResourceGrantAdminService(sessions, ResourceAccessRepository(sessions))
    super_admin = _super_admin()
    viewer = _tenant_user("org-viewer", ("org.view",))
    manager = _tenant_user("org-manager", ("org.view", "org.manage"))
    unrelated = _tenant_user("scene-viewer", ("scenes.view",))
    tenant_scope = AdminScopeRef(scope_type=AdminScopeType.TENANT, scope_tenant_id=tenant_id)

    # Unrelated permission cannot read or write grants
    with pytest.raises(ApplicationError, match="没有查看"):
        await service.page(unrelated, tenant_scope, "model")

    # Read-only org.view admin gets can_edit=False and cannot mutate
    page_readonly = await service.page(viewer, tenant_scope, "model")
    assert page_readonly["can_edit"] is False
    assert page_readonly["resources"] == []
    with pytest.raises(ApplicationError, match="没有管理"):
        await service.save(
            viewer,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=dept_id,
                resource_type="model",
                resource_id="model-global-1",
            ),
        )

    # Non-super org.manage admin CANNOT self-grant unallocated global models to tenant or org unit
    with pytest.raises(ApplicationError, match="仅超级管理员"):
        await service.save(
            manager,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="tenant",
                organization_unit_id="",
                resource_type="model",
                resource_id="model-global-1",
            ),
        )
    with pytest.raises(ApplicationError, match="尚未授予当前租户"):
        await service.save_tree(
            manager,
            GrantTreeSaveRequest(
                tenant_id=tenant_id,
                resource_type="model",
                resource_id="model-global-1",
                nodes=[
                    GrantTreeSaveItem(
                        scope_type="organization_unit",
                        organization_unit_id=dept_id,
                        granted=True,
                    )
                ],
            ),
        )

    # Once super admin grants model to tenant, org.manage can delegate to sub-org but cannot alter tenant node
    await service.save(
        super_admin,
        ResourceGrant(
            tenant_id=tenant_id,
            scope_type="tenant",
            organization_unit_id="",
            resource_type="model",
            resource_id="model-global-1",
            include_descendants=False,
        ),
    )
    delegated = await service.save_tree(
        manager,
        GrantTreeSaveRequest(
            tenant_id=tenant_id,
            resource_type="model",
            resource_id="model-global-1",
            nodes=[
                GrantTreeSaveItem(
                    scope_type="tenant",
                    organization_unit_id="",
                    granted=True,
                    include_descendants=False,
                ),
                GrantTreeSaveItem(
                    scope_type="organization_unit",
                    organization_unit_id=dept_id,
                    granted=True,
                    include_descendants=True,
                ),
            ],
        ),
    )
    assert any(
        n["organization_unit_id"] == dept_id and n["granted"] is True for n in delegated["nodes"]
    )
    with pytest.raises(ApplicationError, match="仅超级管理员"):
        await service.save_tree(
            manager,
            GrantTreeSaveRequest(
                tenant_id=tenant_id,
                resource_type="model",
                resource_id="model-global-1",
                nodes=[
                    GrantTreeSaveItem(
                        scope_type="tenant",
                        organization_unit_id="",
                        granted=False,
                        include_descendants=False,
                    )
                ],
            ),
        )


async def test_org_admin_cannot_grant_unowned_agent_files_or_git_entitlement(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ApplicationError
    from zhizhi_platform.agents.models import AgentModel
    from zhizhi_platform.git.adapters.mysql.models import GitRepositoryModel
    from zhizhi_platform.git.adapters.mysql.repository import MysqlAdminGitRepository
    from zhizhi_platform.git.service import ZhizhiGitAdminService
    from zhizhi_platform.iam.models import (
        AdminPermission,
        AdminTenantMember,
        AdminTenantRole,
        AdminTenantScope,
    )
    from zhizhi_platform.resource_access.repository import shared_root_id

    tenant_id, dept_id, sub_dept_id, _team_id = await _seed_three_level_org(sessions)
    async with sessions() as session, session.begin():
        session.add(
            AgentModel(
                id="tenant-secret-agent",
                tenant_id=tenant_id,
                owner_scope_type="tenant",
                owner_organization_unit_id="",
                agent_key="tenant_secret",
                name="租户机密助手",
                description="",
                status="active",
                config={
                    "main": {"prompt_id": DEFAULT_ASSISTANT_PROMPT_ID, "model_id": "m-1"},
                    "subagents": [],
                    "max_delegations": 2,
                },
                version=1,
                updated_by_admin_user_id="super-1",
            )
        )
        session.add(
            GitRepositoryModel(
                id="git-repo-other",
                alias="other_tenant_repo",
                display_name="Other Repo",
                repo_url="https://git.example/private/repo.git",
                default_branch="main",
                status="active",
                credential_status="missing",
            )
        )

    org_admin = AdminSessionUser(
        user=AdminUser(
            id="sub-org-admin",
            username="sub_org_admin",
            password_hash="hash",
            display_name="Sub Org Admin",
            is_super=False,
        ),
        tenant_members=(
            AdminTenantMember(
                id="m-sub",
                admin_user_id="sub-org-admin",
                tenant_id=tenant_id,
                status="active",
                roles=(
                    AdminTenantRole(
                        id="tr-sub",
                        tenant_member_id="m-sub",
                        role_id="r-sub",
                        permissions=(
                            AdminPermission(
                                id="p1", permission_code="org.view", permission_name="org.view"
                            ),
                            AdminPermission(
                                id="p2", permission_code="org.manage", permission_name="org.manage"
                            ),
                            AdminPermission(
                                id="p3",
                                permission_code="scene_git.view",
                                permission_name="scene_git.view",
                            ),
                            AdminPermission(
                                id="p4",
                                permission_code="scene_git.entitlements.edit",
                                permission_name="scene_git.entitlements.edit",
                            ),
                        ),
                    ),
                ),
                scopes=(
                    AdminTenantScope(
                        id="s-sub",
                        tenant_member_id="m-sub",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.ORGANIZATION_UNIT,
                            scope_tenant_id=tenant_id,
                            scope_organization_unit_id=sub_dept_id,
                        ),
                    ),
                ),
            ),
        ),
    )

    service = ResourceGrantAdminService(sessions, ResourceAccessRepository(sessions))
    with pytest.raises(ApplicationError, match="无权授权未归属或未获授权的智能体"):
        await service.save(
            org_admin,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=sub_dept_id,
                resource_type="agent",
                resource_id="tenant-secret-agent",
            ),
        )
    with pytest.raises(ApplicationError, match="无权授权超出当前管理范围的知识目录"):
        await service.save(
            org_admin,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=sub_dept_id,
                resource_type="files",
                resource_id=shared_root_id(tenant_id, "organization_unit", dept_id),
            ),
        )

    tenant_git_admin = AdminSessionUser(
        user=AdminUser(
            id="t-git",
            username="t_git",
            password_hash="hash",
            display_name="Tenant Git Admin",
            is_super=False,
        ),
        tenant_members=(
            AdminTenantMember(
                id="m-git",
                admin_user_id="t-git",
                tenant_id=tenant_id,
                status="active",
                roles=(
                    AdminTenantRole(
                        id="tr-git",
                        tenant_member_id="m-git",
                        role_id="r-git",
                        permissions=(
                            AdminPermission(
                                id="pg1",
                                permission_code="scene_git.view",
                                permission_name="scene_git.view",
                            ),
                            AdminPermission(
                                id="pg2",
                                permission_code="scene_git.entitlements.edit",
                                permission_name="scene_git.entitlements.edit",
                            ),
                        ),
                    ),
                ),
                scopes=(
                    AdminTenantScope(
                        id="s-git",
                        tenant_member_id="m-git",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.TENANT,
                            scope_tenant_id=tenant_id,
                        ),
                    ),
                ),
            ),
        ),
    )

    class _NoopCipher:
        def encrypt(self, _value: dict[str, object]) -> str:
            return ""

        def decrypt(self, _token: str) -> dict[str, object]:
            return {}

    class _NoopGitClient:
        def validate_url(self, url: str) -> str:
            return url

        def probe(self, _url: str, username: str = "", password: str = "") -> int:
            _ = (username, password)
            return 0

    class _FakeOrgDir:
        async def get_tenant(self, tid: str) -> object | None:
            return type("T", (), {"id": tid, "status": "active"})()

    git_svc = ZhizhiGitAdminService(
        repository=MysqlAdminGitRepository(sessions),
        org_repository=_FakeOrgDir(),  # type: ignore[arg-type]
        client=_NoopGitClient(),  # type: ignore[arg-type]
        cipher=_NoopCipher(),
    )
    ent_page = await git_svc.list_entitlements_for(
        tenant_git_admin, tenant_id, search="", status="", page=1, page_size=20
    )
    assert ent_page.assignable_repositories == ()
    with pytest.raises(ApplicationError):
        await git_svc.create_entitlements_for(
            tenant_git_admin,
            tenant_id=tenant_id,
            scope_type="tenant",
            organization_unit_id="",
            git_repository_ids=["git-repo-other"],
            status="active",
        )


async def test_org_admin_cannot_escalate_non_inheritable_grant_and_tenant_revoke_cascades(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ApplicationError
    from zhizhi_platform.iam.models import (
        AdminPermission,
        AdminTenantMember,
        AdminTenantRole,
        AdminTenantScope,
    )

    await seed_prompt_presets(sessions)
    tenant_id, dept_id, sub_dept_id, _team_id = await _seed_three_level_org(sessions)
    super_admin = _super_admin()
    repo = ResourceAccessRepository(sessions)
    service = ResourceGrantAdminService(sessions, repo)

    # Super admin grants global system_prompt to tenant AND dept_id, both with include_descendants=False
    tenant_grant = await service.save(
        super_admin,
        ResourceGrant(
            tenant_id=tenant_id,
            scope_type="tenant",
            organization_unit_id="",
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            include_descendants=False,
        ),
    )
    dept_grant = await service.save(
        super_admin,
        ResourceGrant(
            tenant_id=tenant_id,
            scope_type="organization_unit",
            organization_unit_id=dept_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            include_descendants=False,
        ),
    )

    dept_admin = AdminSessionUser(
        user=AdminUser(
            id="dept-admin-1",
            username="dept-admin",
            password_hash="hash",
            display_name="Dept Admin",
            is_super=False,
        ),
        tenant_members=(
            AdminTenantMember(
                id="m-dept",
                admin_user_id="dept-admin-1",
                tenant_id=tenant_id,
                roles=(
                    AdminTenantRole(
                        id="r-dept",
                        tenant_member_id="m-dept",
                        role_id="r-dept",
                        permissions=(
                            AdminPermission(
                                id="pd1",
                                permission_code="org.view",
                                permission_name="org.view",
                            ),
                            AdminPermission(
                                id="pd2",
                                permission_code="org.manage",
                                permission_name="org.manage",
                            ),
                        ),
                    ),
                ),
                scopes=(
                    AdminTenantScope(
                        id="s-dept",
                        tenant_member_id="m-dept",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.ORGANIZATION_UNIT,
                            scope_tenant_id=tenant_id,
                            scope_organization_unit_id=dept_id,
                            scope_organization_path=(
                                OrganizationUnitRef(
                                    id=dept_id, external_key="eng", name="研发中心"
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )

    # Dept admin MUST NOT escalate include_descendants=False -> True when tenant grant is non-inheritable
    with pytest.raises(ApplicationError, match="不能将不可向下继承的授权扩大为向下共享"):
        await service.save(
            dept_admin,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=dept_id,
                resource_type="system_prompt",
                resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
                include_descendants=True,
                version=dept_grant.version,
            ),
        )

    # Dept admin MUST NOT deactivate a non-removable pushed global grant
    with pytest.raises(ApplicationError, match="无权停用上级下发的平台全局资源授权"):
        await service.save(
            dept_admin,
            ResourceGrant(
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=dept_id,
                resource_type="system_prompt",
                resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
                include_descendants=False,
                status="inactive",
                version=dept_grant.version,
            ),
        )

    # Revoking tenant-level global grant cascades and removes child org-unit grants
    await service.remove(super_admin, tenant_grant)
    dept_scope = AccessScope(
        tenant_id=tenant_id,
        scope_type=ScopeType.ORGANIZATION_UNIT,
        organization_path=(
            OrganizationUnitRef(id=dept_id, external_key="eng", name="研发中心"),
        ),
    )
    assert await repo.allowed_ids("system_prompt", dept_scope) == set()

    # save_tree() revoking tenant grant MUST also remove child org-unit grants even if present in nodes
    from zhizhi_platform.resource_access.service import GrantTreeSaveItem, GrantTreeSaveRequest

    await service.save_tree(
        super_admin,
        GrantTreeSaveRequest(
            tenant_id=tenant_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            nodes=[
                GrantTreeSaveItem(
                    scope_type="tenant",
                    organization_unit_id="",
                    granted=True,
                    include_descendants=False,
                ),
                GrantTreeSaveItem(
                    scope_type="organization_unit",
                    organization_unit_id=dept_id,
                    granted=True,
                    include_descendants=False,
                ),
            ],
        ),
    )
    assert await repo.allowed_ids("system_prompt", dept_scope) == {DEFAULT_ASSISTANT_PROMPT_ID}
    await service.save_tree(
        super_admin,
        GrantTreeSaveRequest(
            tenant_id=tenant_id,
            resource_type="system_prompt",
            resource_id=DEFAULT_ASSISTANT_PROMPT_ID,
            nodes=[
                GrantTreeSaveItem(
                    scope_type="tenant",
                    organization_unit_id="",
                    granted=False,
                    include_descendants=False,
                ),
                GrantTreeSaveItem(
                    scope_type="organization_unit",
                    organization_unit_id=dept_id,
                    granted=True,
                    include_descendants=False,
                ),
            ],
        ),
    )
    assert await repo.allowed_ids("system_prompt", dept_scope) == set()

    # Leading-slash path must NOT bypass require_skill_asset_child_path
    from zhizhi_platform.workspace.policy import require_skill_asset_child_path

    with pytest.raises(ApplicationError):
        require_skill_asset_child_path("/.skills/demo-skill")
    _ = sub_dept_id


@pytest.mark.asyncio
async def test_readonly_tenant_viewer_cannot_grant_private_agent_to_managed_org(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ApplicationError, ApplicationErrorKind
    from zhizhi_platform.agents.models import AgentModel

    tenant_id, dept_id, _sub_dept_id, _team_id = await _seed_three_level_org(sessions)
    async with sessions() as session, session.begin():
        session.add(
            AgentModel(
                id="private-tenant-agent",
                tenant_id=tenant_id,
                owner_scope_type="tenant",
                owner_organization_unit_id="",
                agent_key="private_agent",
                name="租户私有智能体",
                description="",
                status="active",
                config={
                    "main": {"prompt_id": DEFAULT_ASSISTANT_PROMPT_ID, "model_id": "m-1"},
                    "subagents": [],
                    "max_delegations": 4,
                },
                version=1,
                updated_by_admin_user_id="super-1",
            )
        )

    # Admin with org.view on tenant + org.manage on dept_id only (no org.manage on tenant)
    tenant_view_role = AdminTenantRole(
        id="tr-view",
        tenant_member_id="m-mixed",
        role_id="r-view",
        permissions=(
            AdminPermission(id="p-view", permission_code="org.view", permission_name="org.view"),
        ),
    )
    dept_manage_role = AdminTenantRole(
        id="tr-manage",
        tenant_member_id="m-dept",
        role_id="r-manage",
        permissions=(
            AdminPermission(
                id="p-manage", permission_code="org.manage", permission_name="org.manage"
            ),
        ),
    )
    dept_path = (
        OrganizationUnitRef(id=dept_id, external_key="D1", name="部门1", storage_key="D1"),
    )
    mixed_admin = AdminSessionUser(
        user=AdminUser(
            id="mixed-admin",
            username="mixed",
            password_hash="x",
            display_name="Mixed",
            status="active",
            is_super=False,
        ),
        members=(
            AdminTenantMember(
                id="m-mixed",
                admin_user_id="mixed-admin",
                tenant_id=tenant_id,
                status="active",
                scope_mode="tenant",
                roles=(tenant_view_role,),
                scopes=(
                    AdminTenantScope(
                        id="s-tenant",
                        tenant_member_id="m-mixed",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.TENANT,
                            scope_tenant_id=tenant_id,
                        ),
                    ),
                ),
            ),
            AdminTenantMember(
                id="m-dept",
                admin_user_id="mixed-admin",
                tenant_id=tenant_id,
                status="active",
                scope_mode="organization_unit",
                roles=(dept_manage_role,),
                scopes=(
                    AdminTenantScope(
                        id="s-dept",
                        tenant_member_id="m-dept",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.ORGANIZATION_UNIT,
                            scope_tenant_id=tenant_id,
                            scope_organization_unit_id=dept_id,
                            scope_organization_path=dept_path,
                        ),
                    ),
                ),
            ),
        ),
    )

    service = ResourceGrantAdminService(sessions, ResourceAccessRepository(sessions))
    with pytest.raises(ApplicationError) as exc_info:
        await service.save(
            mixed_admin,
            ResourceGrant(
                resource_type="agent",
                resource_id="private-tenant-agent",
                tenant_id=tenant_id,
                scope_type="organization_unit",
                organization_unit_id=dept_id,
                include_descendants=True,
                status="active",
                version=0,
            ),
        )
    assert exc_info.value.kind is ApplicationErrorKind.FORBIDDEN
