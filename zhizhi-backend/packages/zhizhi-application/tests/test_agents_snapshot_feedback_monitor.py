"""Tests for Phase 3: multi-agent admin & snapshots, vision parsing, auto-title, feedback, config, monitor."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from gewu_core import ApplicationError
from zhizhi.title_generation import sanitize_generated_title
from zhizhi.vision import parse_vision_extraction, render_attached_images_for_model
from zhizhi_platform.agents.admin_service import AgentAdminService
from zhizhi_platform.agents.domain import (
    DefaultAgentUpdate,
    MainAgentConfig,
    ManagedAgentClone,
    ManagedAgentConfig,
    ManagedAgentCreate,
    SubAgentDefinition,
)
from zhizhi_platform.agents.repository import load_agent_snapshot, resolve_default_agent_id
from zhizhi_platform.agents.snapshot import AgentSnapshotStore
from zhizhi_platform.iam.adapters.mysql.models import OrganizationUnitModel, TenantModel
from zhizhi_platform.iam.models import AdminScopeRef, AdminScopeType, AdminSessionUser, AdminUser
from zhizhi_platform.llm.adapters.mysql.models import LLMConfigModel
from zhizhi_platform.platform_config import (
    PlatformConfigRepository,
    PlatformConfigSectionUpdate,
)
from zhizhi_platform.prompt_management.presets import (
    DEFAULT_ASSISTANT_PROMPT_ID,
    seed_prompt_presets,
)
from zhizhi_platform.resource_access.repository import ResourceAccessRepository
from zhizhi_platform.runtime_monitor.service import RuntimeMonitorReporter, RuntimeMonitorRepository
from zhizhi_platform.schema import ensure_schema
from zhizhi_platform.turn_feedback import (
    MysqlTurnFeedbackRepository,
    TurnFeedbackWrite,
    seed_turn_feedback_options,
)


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


async def _seed_org_and_model(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[str, str, str, str]:
    tenant_id = "tenant-1"
    dept_id = "dept-1"
    team_id = "team-1"
    model_id = "model-1"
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
                    id=team_id,
                    tenant_id=tenant_id,
                    parent_id=dept_id,
                    external_key="ai",
                    normalized_external_key="ai",
                    storage_key="ai",
                    name="智能体组",
                    unit_type="team",
                    status="active",
                    sort_order=1,
                ),
            ]
        )
        session.add(
            LLMConfigModel(
                id=model_id,
                alias="qwen-plus",
                display_name="Qwen Plus",
                provider="openai_compatible",
                protocol="openai_chat_completions",
                model_name="qwen-plus",
                endpoint_url="https://api.example.internal/v1",
                status="active",
            )
        )
    return tenant_id, dept_id, team_id, model_id


async def test_multi_agent_crud_snapshot_refresh_and_default_inheritance(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await seed_prompt_presets(sessions)
    tenant_id, dept_id, team_id, model_id = await _seed_org_and_model(sessions)

    admin = _super_admin()
    access = ResourceAccessRepository(sessions)
    service = AgentAdminService(sessions, access)

    # Read-only boundary: bash / write_file must be rejected by domain validation
    with pytest.raises(ValueError, match="只读安全工具"):
        MainAgentConfig(
            prompt_id=DEFAULT_ASSISTANT_PROMPT_ID,
            model_id=model_id,
            tools_mode="selected",
            tool_names=("bash",),
        )

    created = await service.create(
        admin,
        tenant_id,
        ManagedAgentCreate(
            scope_type="tenant",
            organization_unit_id="",
            agent_key="enterprise_assistant",
            name="企业通用助手",
            description="企业统一知识问答与业务协同智能体",
            config=ManagedAgentConfig(
                main=MainAgentConfig(
                    prompt_id=DEFAULT_ASSISTANT_PROMPT_ID,
                    model_id=model_id,
                    auto_title_enabled=True,
                ),
                subagents=(
                    SubAgentDefinition(
                        agent_key="doc_researcher",
                        name="文档调研子智能体",
                        description="负责深度检索并汇总多篇文档",
                        prompt_id=DEFAULT_ASSISTANT_PROMPT_ID,
                        model_id=model_id,
                    ),
                ),
                max_delegations=4,
            ),
        ),
    )
    assert created.agent_key == "enterprise_assistant"
    assert len(created.config.subagents) == 1

    # Set tenant-level default agent -> inherited by 2-level child team!
    await service.save_default(
        admin,
        tenant_id,
        DefaultAgentUpdate(
            scope_type="tenant",
            organization_unit_id="",
            mode="configured",
            agent_id=created.id,
            version=0,
        ),
    )
    assert await resolve_default_agent_id(sessions, tenant_id, (dept_id, team_id)) == created.id

    # Snapshot store loads and atomically refreshes when another agent is cloned
    initial = await load_agent_snapshot(sessions, validate=True)
    store = AgentSnapshotStore(
        initial,
        loader=lambda: load_agent_snapshot(sessions, validate=True),
        refresh_interval_seconds=300.0,
    )
    assert len(store.current.records) == 1

    cloned = await service.clone(
        admin,
        created.id,
        ManagedAgentClone(
            scope_type="organization_unit",
            organization_unit_id=dept_id,
            agent_key="eng_assistant",
            name="研发专属助手",
        ),
    )
    assert cloned.owner_organization_unit_id == dept_id
    changed = await store.refresh_once()
    assert changed is True
    assert len(store.current.records) == 2

    # Page view for dept_id shows both inherited tenant agent and dept-owned agent
    page = await service.page(
        admin,
        AdminScopeRef(
            scope_type=AdminScopeType.ORGANIZATION_UNIT,
            scope_tenant_id=tenant_id,
            scope_organization_unit_id=dept_id,
        ),
    )
    assert len(page["agents"]) == 2
    assert page["default_agent"]["effective_agent_id"] == created.id

    # Preview prompt with empty context populates safe preview defaults cleanly
    from zhizhi_platform.prompt_management.domain import PromptRenderContext

    preview = await service.preview_prompt(admin, cloned.id, PromptRenderContext())
    assert preview.errors == ()
    assert "研发专属助手" in preview.full

    # Tenant root cannot set an org-owned private agent as tenant default
    with pytest.raises(ApplicationError):
        await service.save_default(
            admin,
            tenant_id,
            DefaultAgentUpdate(
                scope_type="tenant",
                organization_unit_id="",
                mode="configured",
                agent_id=cloned.id,
                version=1,
            ),
        )


async def test_global_config_feedback_and_runtime_monitor(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await seed_turn_feedback_options(sessions)

    cfg_repo = PlatformConfigRepository(sessions)
    initial = await cfg_repo.load()
    assert initial.versions["sync_scheduler"] == 0
    assert initial.versions["conversation_runtime"] == 0
    saved_sync = await cfg_repo.save_section(
        "sync_scheduler",
        PlatformConfigSectionUpdate(
            config={
                "mcp_scan_interval_seconds": 30,
                "mcp_max_concurrency": 8,
                "mcp_validate_output_schema": True,
                "scene_git_dispatch_interval_seconds": 45,
                "scene_git_command_timeout_seconds": 180,
            },
            version=0,
        ),
        "admin-1",
    )
    assert saved_sync.version == 1
    assert saved_sync.config["mcp_scan_interval_seconds"] == 30
    assert saved_sync.config["mcp_max_concurrency"] == 8

    saved_runtime = await cfg_repo.save_section(
        "conversation_runtime",
        PlatformConfigSectionUpdate(
            config={
                **initial.conversation_runtime.model_dump(mode="json"),
                "snapshot_refresh_interval_seconds": 180,
                "sse_heartbeat_interval_seconds": 25,
            },
            version=0,
        ),
        "admin-1",
    )
    assert saved_runtime.version == 1
    assert saved_runtime.config["snapshot_refresh_interval_seconds"] == 180
    assert saved_runtime.config["sse_heartbeat_interval_seconds"] == 25

    fb_repo = MysqlTurnFeedbackRepository(sessions)
    options = await fb_repo.list_options()
    assert len(options.error_types) >= 4
    rec = await fb_repo.create(
        TurnFeedbackWrite(
            conversation_id="conv-1",
            run_id="run-1",
            tenant_id="tenant-1",
            principal_id="user-1",
            agent_key="enterprise_assistant",
            rating="down",
            error_types=("解决方案有误",),
            correction_text="步骤二缺少权限说明",
        )
    )
    assert rec.rating == "down"
    with pytest.raises(ApplicationError):
        await fb_repo.create(
            TurnFeedbackWrite(
                conversation_id="conv-1",
                run_id="run-1",
                tenant_id="tenant-1",
                principal_id="user-1",
                rating="up",
            )
        )

    reporter = RuntimeMonitorReporter(
        sessions,
        service_name="zhizhi-web-api",
        metrics_provider=lambda: {
            "status": "healthy",
            "active_turns": 2,
            "queued_turns": 1,
            "max_concurrent_turns": 32,
            "agent_snapshot_version": "abc123",
        },
        interval_seconds=0,
    )
    await reporter.report_once()
    monitor_repo = RuntimeMonitorRepository(sessions)
    overview = await monitor_repo.overview()
    assert overview.summary.total_instances == 1
    assert overview.summary.online_instances == 1
    assert overview.summary.ready_instances == 1
    assert overview.summary.total_active_turns == 2
    web_role = next(svc for svc in overview.services if svc.role == "web-api")
    assert web_role.online_instances == 1
    assert web_role.aggregated.agent_turns is not None
    assert web_role.aggregated.agent_turns.active == 2
    assert web_role.aggregated.snapshot_versions == ["abc123"]


def test_vision_extraction_and_title_sanitization() -> None:
    raw = """```json
    {
      "images": [
        {
          "index": 1,
          "image_type": "error_dialog",
          "location": "订单中心 / 结算页",
          "summary": "弹窗提示权限不足错误码 ERR-4031。",
          "verbatim_text": "ERR-4031: Access Denied",
          "key_fields": {"错误码": "ERR-4031"}
        }
      ]
    }
    ```"""
    parsed = parse_vision_extraction(
        raw, metadata_list=[{"attachment_id": "att-1", "file_name": "err.png"}]
    )
    rendered = render_attached_images_for_model(parsed)
    assert "ERR-4031" in rendered
    assert "报错弹窗" in rendered

    assert (
        sanitize_generated_title("标题：《订单结算 ERR-4031 排查》！") == "订单结算 ERR-4031 排查"
    )
    assert sanitize_generated_title("日常问候") == "日常问候"


async def test_grant_tree_can_edit_mcp_variables_and_strict_non_super_authz(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from gewu_core import ConfiguredJsonSecretCipher
    from zhizhi_platform.iam.models import AdminTenantMember, AdminTenantScope
    from zhizhi_platform.mcp import McpCatalogService, McpRemoteClient, McpRepository
    from zhizhi_platform.resource_access import ResourceGrantAdminService

    await seed_prompt_presets(sessions)
    tenant_id, _dept_id, _team_id, model_id = await _seed_org_and_model(sessions)
    super_admin = _super_admin()

    # 1. Grant tree returns can_edit=True
    grant_svc = ResourceGrantAdminService(sessions)
    tree = await grant_svc.tree(super_admin, tenant_id, "model", model_id)
    assert tree["can_edit"] is True
    assert tree["supports_descendants"] is True

    # 2. MCP page includes variables catalog
    mcp_svc = McpCatalogService(
        McpRepository(sessions),
        McpRemoteClient(
            ConfiguredJsonSecretCipher(
                "test-review-secret-key", setting_name="storage_encryption.key"
            )
        ),
    )
    mcp_page = await mcp_svc.page(super_admin)
    assert isinstance(mcp_page["variables"], list)
    assert any(item["key"] == "system.assistant_name" for item in mcp_page["variables"])

    # 3. Non-super tenant admin with zero grants cannot view or bind unauthorized model/prompt
    from zhizhi_platform.iam.models import AdminPermission, AdminTenantRole

    tenant_admin = AdminSessionUser(
        user=AdminUser(
            id="tenant-admin-1",
            username="tadmin",
            password_hash="hash",
            display_name="Tenant Admin",
            is_super=False,
        ),
        tenant_members=(
            AdminTenantMember(
                id="m-1",
                admin_user_id="tenant-admin-1",
                tenant_id=tenant_id,
                status="active",
                roles=(
                    AdminTenantRole(
                        id="tr-1",
                        tenant_member_id="m-1",
                        role_id="r-1",
                        permissions=(
                            AdminPermission(
                                id="p-1",
                                permission_code="llm.view",
                                permission_name="LLM view",
                            ),
                            AdminPermission(
                                id="p-2",
                                permission_code="llm.bindings.edit",
                                permission_name="LLM bindings edit",
                            ),
                        ),
                    ),
                ),
                scopes=(
                    AdminTenantScope(
                        id="s-1",
                        tenant_member_id="m-1",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.TENANT, scope_tenant_id=tenant_id
                        ),
                    ),
                ),
            ),
        ),
    )
    agent_svc = AgentAdminService(sessions, ResourceAccessRepository(sessions))
    page = await agent_svc.page(
        tenant_admin,
        AdminScopeRef(scope_type=AdminScopeType.TENANT, scope_tenant_id=tenant_id),
    )
    assert page["can_edit"] is True
    assert page["options"]["models"] == []
    assert page["options"]["prompts"] == []
    with pytest.raises(ApplicationError, match="未获授权"):
        await agent_svc.create(
            tenant_admin,
            tenant_id,
            ManagedAgentCreate(
                scope_type="tenant",
                organization_unit_id="",
                agent_key="unauth_agent",
                name="越权测试",
                config=ManagedAgentConfig(
                    main=MainAgentConfig(
                        prompt_id=DEFAULT_ASSISTANT_PROMPT_ID,
                        model_id=model_id,
                    )
                ),
            ),
        )


async def test_agent_rbac_clone_idor_preview_and_prompt_deactivation_guard(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from zhizhi_platform.agents.domain import ManagedAgentUpdate
    from zhizhi_platform.iam.models import (
        AdminPermission,
        AdminTenantMember,
        AdminTenantRole,
        AdminTenantScope,
    )
    from zhizhi_platform.prompt_management.domain import PromptRenderContext, PromptWrite
    from zhizhi_platform.prompt_management.repository import PromptRepository

    await seed_prompt_presets(sessions)
    tenant_id, dept_id, team_id, model_id = await _seed_org_and_model(sessions)
    dept_b_id = "dept-b"
    async with sessions() as session, session.begin():
        session.add(
            OrganizationUnitModel(
                id=dept_b_id,
                tenant_id=tenant_id,
                parent_id=None,
                external_key="sales",
                normalized_external_key="sales",
                storage_key="sales",
                name="销售中心",
                unit_type="department",
                status="active",
                sort_order=2,
            )
        )

    def _scoped_admin(
        uid: str,
        scope_type: AdminScopeType,
        org_id: str,
        perms: tuple[str, ...],
    ) -> AdminSessionUser:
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
                                for code in perms
                            ),
                        ),
                    ),
                    scopes=(
                        AdminTenantScope(
                            id=f"s-{uid}",
                            tenant_member_id=f"m-{uid}",
                            scope=AdminScopeRef(
                                scope_type=scope_type,
                                scope_tenant_id=tenant_id,
                                scope_organization_unit_id=org_id,
                            ),
                        ),
                    ),
                ),
            ),
        )

    super_admin = _super_admin()
    agent_svc = AgentAdminService(sessions, ResourceAccessRepository(sessions))

    # Create a tenant-level agent granted to descendants and a private dept-1 agent
    tenant_agent = await agent_svc.create(
        super_admin,
        tenant_id,
        ManagedAgentCreate(
            scope_type="tenant",
            organization_unit_id="",
            agent_key="tenant_shared",
            name="租户共享助手",
            config=ManagedAgentConfig(
                main=MainAgentConfig(prompt_id=DEFAULT_ASSISTANT_PROMPT_ID, model_id=model_id)
            ),
            grant_to_owner=True,
            include_descendants=True,
        ),
    )
    private_dept_agent = await agent_svc.create(
        super_admin,
        tenant_id,
        ManagedAgentCreate(
            scope_type="organization_unit",
            organization_unit_id=dept_id,
            agent_key="dept_private",
            name="研发私有助手",
            config=ManagedAgentConfig(
                main=MainAgentConfig(prompt_id=DEFAULT_ASSISTANT_PROMPT_ID, model_id=model_id)
            ),
            grant_to_owner=True,
            include_descendants=False,
        ),
    )

    # 1. Read-only llm.view admin can view page (can_edit=False) and preview granted ancestor agent, but cannot create
    team_viewer = _scoped_admin(
        "team-viewer", AdminScopeType.ORGANIZATION_UNIT, team_id, ("llm.view",)
    )
    team_page = await agent_svc.page(
        team_viewer,
        AdminScopeRef(
            scope_type=AdminScopeType.ORGANIZATION_UNIT,
            scope_tenant_id=tenant_id,
            scope_organization_unit_id=team_id,
        ),
    )
    assert team_page["can_edit"] is False
    preview = await agent_svc.preview_prompt(team_viewer, tenant_agent.id, PromptRenderContext())
    assert preview.full
    with pytest.raises(ApplicationError, match="没有管理"):
        await agent_svc.create(
            team_viewer,
            tenant_id,
            ManagedAgentCreate(
                scope_type="organization_unit",
                organization_unit_id=team_id,
                agent_key="forbidden_agent",
                name="越权创建",
                config=ManagedAgentConfig(
                    main=MainAgentConfig(prompt_id=DEFAULT_ASSISTANT_PROMPT_ID, model_id=model_id)
                ),
            ),
        )

    # 2. Cross-org IDOR: dept-b admin cannot clone dept-1's private agent
    dept_b_admin = _scoped_admin(
        "dept-b-admin",
        AdminScopeType.ORGANIZATION_UNIT,
        dept_b_id,
        ("llm.view", "llm.bindings.edit"),
    )
    with pytest.raises(ApplicationError, match="没有克隆源智能体"):
        await agent_svc.clone(
            dept_b_admin,
            private_dept_agent.id,
            ManagedAgentClone(
                scope_type="organization_unit",
                organization_unit_id=dept_b_id,
                agent_key="stolen_clone",
                name="窃取副本",
            ),
        )

    # 3. Updating agent with subagent name/key conflict returns ApplicationError (not ValidationError)
    with pytest.raises(ApplicationError, match="不能与主智能体重复"):
        await agent_svc.update(
            super_admin,
            tenant_agent.id,
            ManagedAgentUpdate(
                name="租户共享助手",
                description="",
                status="active",
                config=ManagedAgentConfig(
                    main=MainAgentConfig(prompt_id=DEFAULT_ASSISTANT_PROMPT_ID, model_id=model_id),
                    subagents=(
                        SubAgentDefinition(
                            agent_key="tenant_shared",
                            name="子助手",
                            description="冲突测试",
                            prompt_id=DEFAULT_ASSISTANT_PROMPT_ID,
                            model_id=model_id,
                        ),
                    ),
                ),
                version=tenant_agent.version,
            ),
        )

    # 4. Deactivating default agent is blocked
    await agent_svc.save_default(
        super_admin,
        tenant_id,
        DefaultAgentUpdate(
            scope_type="tenant",
            organization_unit_id="",
            mode="configured",
            agent_id=tenant_agent.id,
            version=0,
        ),
    )
    with pytest.raises(ApplicationError, match="仍被设为默认智能体"):
        await agent_svc.update(
            super_admin,
            tenant_agent.id,
            ManagedAgentUpdate(
                name=tenant_agent.name,
                description="",
                status="inactive",
                config=tenant_agent.config,
                version=tenant_agent.version,
            ),
        )

    # 5. Deactivating a system prompt still referenced by an agent is blocked
    prompt_repo = PromptRepository(sessions)
    lib = await prompt_repo.library()
    default_prompt = next(p for p in lib.prompts if p.id == DEFAULT_ASSISTANT_PROMPT_ID)
    with pytest.raises(ApplicationError, match="仍被 Agent 引用"):
        await prompt_repo.save_prompt(
            default_prompt.id,
            PromptWrite(
                name=default_prompt.name,
                description=default_prompt.description,
                status="inactive",
                static_items=default_prompt.static_items,
                dynamic_items=default_prompt.dynamic_items,
                version=default_prompt.version,
            ),
            "super-1",
        )


async def test_preview_prompt_supports_saved_subagent_and_rejects_unbound_prompt(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    from zhizhi_platform.iam.models import (
        AdminPermission,
        AdminTenantMember,
        AdminTenantRole,
        AdminTenantScope,
    )
    from zhizhi_platform.prompt_management.domain import (
        PromptItem,
        PromptRenderContext,
        PromptWrite,
    )
    from zhizhi_platform.prompt_management.repository import PromptRepository

    await seed_prompt_presets(sessions)
    tenant_id, _dept_id, team_id, model_id = await _seed_org_and_model(sessions)
    prompt_repo = PromptRepository(sessions)
    sub_prompt = await prompt_repo.save_prompt(
        None,
        PromptWrite(
            name="子智能体专属提示词",
            description="用于订单子智能体",
            status="active",
            static_items=(
                PromptItem(
                    key="sub-static-1",
                    content=(
                        "助手={{system.assistant_name}} "
                        "委派={{system.max_delegations}} "
                        "工具={{system.available_tool_names}}"
                    ),
                ),
            ),
            dynamic_items=(),
            version=0,
        ),
        "super-1",
    )
    other_prompt = await prompt_repo.save_prompt(
        None,
        PromptWrite(
            name="未绑定机密提示词",
            description="不可越权预览",
            status="active",
            static_items=(PromptItem(key="other-1", content="SECRET_PROMPT"),),
            dynamic_items=(),
            version=0,
        ),
        "super-1",
    )
    super_admin = _super_admin()
    agent_svc = AgentAdminService(sessions, ResourceAccessRepository(sessions))
    agent = await agent_svc.create(
        super_admin,
        tenant_id,
        ManagedAgentCreate(
            scope_type="tenant",
            organization_unit_id="",
            agent_key="preview_host",
            name="主控助手",
            config=ManagedAgentConfig(
                main=MainAgentConfig(prompt_id=DEFAULT_ASSISTANT_PROMPT_ID, model_id=model_id),
                subagents=(
                    SubAgentDefinition(
                        agent_key="orders_sub",
                        name="订单专家",
                        description="处理订单查询",
                        prompt_id=sub_prompt.id,
                        model_id=model_id,
                        tool_groups={
                            "workspace": True,
                            "skill": False,
                            "ask_user": False,
                            "business_data": False,
                            "subagent": False,
                        },
                    ),
                ),
                max_delegations=6,
            ),
            grant_to_owner=True,
            include_descendants=True,
        ),
    )
    team_viewer = AdminSessionUser(
        user=AdminUser(
            id="viewer-sub-preview",
            username="viewer_sub_preview",
            password_hash="hash",
            display_name="Viewer",
            is_super=False,
        ),
        tenant_members=(
            AdminTenantMember(
                id="m-viewer-sub",
                admin_user_id="viewer-sub-preview",
                tenant_id=tenant_id,
                status="active",
                roles=(
                    AdminTenantRole(
                        id="tr-viewer-sub",
                        tenant_member_id="m-viewer-sub",
                        role_id="r-viewer-sub",
                        permissions=(
                            AdminPermission(
                                id="p-viewer-sub",
                                permission_code="llm.view",
                                permission_name="llm.view",
                            ),
                        ),
                    ),
                ),
                scopes=(
                    AdminTenantScope(
                        id="s-viewer-sub",
                        tenant_member_id="m-viewer-sub",
                        scope=AdminScopeRef(
                            scope_type=AdminScopeType.ORGANIZATION_UNIT,
                            scope_tenant_id=tenant_id,
                            scope_organization_unit_id=team_id,
                        ),
                    ),
                ),
            ),
        ),
    )

    sub_preview = await agent_svc.preview_prompt(
        team_viewer, agent.id, PromptRenderContext(), prompt_id=sub_prompt.id
    )
    assert "助手=订单专家" in sub_preview.full
    assert "委派=0" in sub_preview.full
    assert "ask_user" not in sub_preview.full
    assert "delegate_agent" not in sub_preview.full

    with pytest.raises(ApplicationError, match="仅支持预览当前智能体已绑定"):
        await agent_svc.preview_prompt(
            team_viewer, agent.id, PromptRenderContext(), prompt_id=other_prompt.id
        )

