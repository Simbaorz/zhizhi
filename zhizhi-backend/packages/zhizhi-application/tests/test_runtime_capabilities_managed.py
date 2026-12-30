"""Regression tests for managed-agent runtime capabilities, prompt rendering, skills, and subagent context."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from gewu_agent_runtime.builtins import SkillDocument
from zhizhi.contracts import AgentContext
from zhizhi.runtime_capabilities import (
    ZhizhiCapabilityResolver,
    _session_variables,
    agent_access_scope,
)
from zhizhi.scope import AgentScope
from zhizhi.subagents import delegate_tool
from zhizhi_platform.agents.domain import (
    DEFAULT_TOOL_GROUPS,
    AgentDefinition,
    MainAgentConfig,
    ManagedAgentConfig,
    ManagedAgentRecord,
    SubAgentDefinition,
)
from zhizhi_platform.agents.snapshot import AgentSnapshot
from zhizhi_platform.iam import OrganizationUnitRef
from zhizhi_platform.prompt_management.domain import (
    Fragment,
    PromptItem,
    SystemPromptDefinition,
)
from zhizhi_platform.prompt_management.repository import PromptLibrary


class _StubModel:
    def __init__(self, *, support_vision: bool = False) -> None:
        self.support_vision = support_vision


class _StubResolvedModel:
    def __init__(self, *, support_vision: bool = False) -> None:
        self.model = _StubModel(support_vision=support_vision)
        self.compaction_model = None


class _StubModelResolver:
    def __init__(self, models_by_id: dict[str, bool], default_vision: bool = False) -> None:
        self._models = {k: _StubResolvedModel(support_vision=v) for k, v in models_by_id.items()}
        self._default = _StubResolvedModel(support_vision=default_vision)

    async def resolve(self, _access: object) -> _StubResolvedModel:
        return self._default

    async def resolve_by_id(self, _access: object, model_id: str) -> _StubResolvedModel | None:
        return self._models.get(model_id)


class _StubSkillCatalog:
    def __init__(self, skills: Sequence[SkillDocument]) -> None:
        self._skills = list(skills)

    async def list_skills(self, *, limit: int | None = None) -> Sequence[SkillDocument]:
        return self._skills[:limit] if limit is not None else list(self._skills)

    async def get_skill(self, name: str) -> SkillDocument | None:
        return next((item for item in self._skills if item.name == name), None)

    async def get_skill_by_asset_key(self, asset_key: str) -> SkillDocument | None:
        return next((item for item in self._skills if item.asset_key == asset_key), None)


class _StubSceneCatalog:
    async def get_scene(self, _asset_key: str) -> None:
        return None


class _StubCatalogResolver:
    def __init__(self, skills: Sequence[SkillDocument] = ()) -> None:
        self._skills = skills

    async def resolve(self, _scope: AgentScope) -> tuple[_StubSkillCatalog, _StubSceneCatalog]:
        return _StubSkillCatalog(self._skills), _StubSceneCatalog()


def _scope() -> AgentScope:
    return AgentScope(
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        tenant_code="acme",
        tenant_storage_key="acme",
        organization_path=(
            OrganizationUnitRef(id="ou-1", external_key="RD", name="研发中心", storage_key="rd"),
        ),
        principal_id="user-42",
        principal_type="user",
    )


def _snapshot_with_prompt(
    *,
    prompt_id: str = "prompt-main",
    records: tuple[ManagedAgentRecord, ...],
) -> AgentSnapshot:
    frag_intro = Fragment(
        id="frag-intro",
        name="角色说明",
        content=(
            "助手={{system.assistant_name}} "
            "用户={{session.user_name}}({{session.user_id}}) "
            "租户={{session.tenant_code}} "
            "组织={{session.organization_path}}({{session.organization_code}}) "
            "会话={{session.group_id}} "
            "工具={{system.available_tool_names}}"
        ),
        status="active",
    )
    frag_files = Fragment(
        id="frag-files",
        name="文件工具说明",
        content="FILE_TOOLS_ENABLED",
        status="active",
    )
    prompt_def = SystemPromptDefinition(
        id=prompt_id,
        name="主提示词",
        static_items=(PromptItem(key="s1", fragment_id="frag-intro"),),
        dynamic_items=(
            PromptItem(
                key="d1",
                fragment_id="frag-files",
                condition_key="file_read_available",
            ),
        ),
        status="active",
    )
    return AgentSnapshot(
        PromptLibrary(fragments=(frag_intro, frag_files), prompts=(prompt_def,)),
        records,
        custom_variables={},
    )


async def test_managed_prompt_renders_with_sensitive_auth_and_catalog_session_vars() -> None:
    record = ManagedAgentRecord(
        id="agent-1",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="assistant",
        name="致知专员",
        config=ManagedAgentConfig(
            main=MainAgentConfig(prompt_id="prompt-main", model_id="model-text")
        ),
    )
    snapshot = _snapshot_with_prompt(records=(record,))
    resolver = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False}),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        agent_snapshots=snapshot,
    )
    context = AgentContext(
        conversation_id="conv-99",
        tenant_code="acme",
        active_organization_unit_id="ou-1",
        principal_id="user-42",
        user_name="张三",
        authorization="raw-secret-token",
    )

    resolved = await resolver.resolve_for_turn(_scope(), record=record, context=context)

    static_text = "\n\n".join(resolved.prompt.static_sections)
    dynamic_text = "\n\n".join(resolved.prompt.dynamic_sections)
    assert "助手=致知专员" in static_text
    assert '用户="张三"("user-42")' in static_text
    assert '组织="研发中心"("RD")' in static_text
    assert '会话="conv-99"' in static_text
    assert "raw-secret-token" not in resolved.prompt.full
    assert "FILE_TOOLS_ENABLED" in dynamic_text
    assert "助手=致知专员" in resolved.prompt.full
    assert "FILE_TOOLS_ENABLED" in resolved.prompt.full

    session_vars = _session_variables(_scope(), agent_access_scope(_scope()), context)
    assert session_vars["session.authorization"] == "Bearer raw-secret-token"
    assert session_vars["session.authorization_token"] == "raw-secret-token"
    assert "session.uuid" not in session_vars


async def test_empty_builtin_tools_does_not_fallback_to_default_tools_in_prompt() -> None:
    record = ManagedAgentRecord(
        id="agent-empty-tools",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="pure_chat",
        name="纯对话助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-text",
                tool_groups={k: False for k in DEFAULT_TOOL_GROUPS},
                tools_mode="selected",
                tool_names=(),
            )
        ),
    )
    snapshot = _snapshot_with_prompt(records=(record,))
    resolver = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False}),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        agent_snapshots=snapshot,
    )

    resolved = await resolver.resolve_for_turn(_scope(), record=record)

    assert resolved.allowed_tool_names == frozenset()
    assert "工具=none" in "\n\n".join(resolved.prompt.static_sections)
    assert "工具=none" in resolved.prompt.full
    assert "FILE_TOOLS_ENABLED" not in "\n\n".join(resolved.prompt.dynamic_sections)
    assert "FILE_TOOLS_ENABLED" not in resolved.prompt.full


async def test_skills_mode_selected_filters_catalog_and_loads_startup_skill() -> None:
    skill_a = SkillDocument(
        name="order-check",
        description="核实订单",
        asset_key="skill-a",
        content="SOP A",
    )
    skill_b = SkillDocument(
        name="billing-check",
        description="核实账单",
        asset_key="skill-b",
        content="SOP B",
    )
    record = ManagedAgentRecord(
        id="agent-skills",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="order_bot",
        name="订单助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-text",
                skills_mode="selected",
                skill_asset_keys=("skill-a",),
                startup_skill_asset_key="skill-a",
            )
        ),
    )
    snapshot = _snapshot_with_prompt(records=(record,))
    resolver = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False}),
        catalogs=_StubCatalogResolver([skill_a, skill_b]),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        agent_snapshots=snapshot,
    )

    resolved = await resolver.resolve_for_turn(_scope(), record=record)

    listed = await resolved.skill_catalog.list_skills()
    assert [item.asset_key for item in listed] == ["skill-a"]
    assert await resolved.skill_catalog.get_skill_by_asset_key("skill-b") is None
    assert await resolved.skill_catalog.get_skill("billing-check") is None
    assert resolved.required_skill is not None
    assert resolved.required_skill.asset_key == "skill-a"


async def test_supports_vision_for_context_respects_agent_key_and_main_agent_id() -> None:
    default_agent = ManagedAgentRecord(
        id="agent-default",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="default_bot",
        name="默认助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(prompt_id="prompt-main", model_id="model-text")
        ),
    )
    vision_agent = ManagedAgentRecord(
        id="agent-vision",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="vision_bot",
        name="识图助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-text",
                vision_model_id="model-vl",
            )
        ),
    )
    snapshot = _snapshot_with_prompt(records=(default_agent, vision_agent))

    async def default_id(_tenant_id: str, _ous: Sequence[str]) -> str:
        return "agent-default"

    resolver = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False, "model-vl": True}, default_vision=False),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        agent_snapshots=snapshot,
        default_agent_resolver=default_id,
    )

    assert await resolver.supports_vision_for_context(_scope()) is False
    assert await resolver.supports_vision_for_context(_scope(), agent_key="vision_bot") is True
    assert await resolver.supports_vision_for_context(_scope(), main_agent_id="agent-vision") is True


async def test_delegate_tool_forwards_parent_context_to_subagent_resolver() -> None:
    captured_contexts: list[AgentContext | None] = []

    class _CapturingResolver:
        async def resolve(
            self,
            _scope: AgentScope,
            *,
            agent: AgentDefinition | None = None,
            record: ManagedAgentRecord | None = None,
            context: AgentContext | None = None,
        ) -> Any:
            captured_contexts.append(context)
            raise RuntimeError("stop-after-capture")

    class _ImmediateExecutor:
        async def execute(self, prepare: Any, **_kwargs: Any) -> Any:
            class _FakeRun:
                conversation_id = "child-conv"
                run_id = "child-run"

            async with prepare(_FakeRun()):
                return None

    record = ManagedAgentRecord(
        id="agent-1",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="main",
        name="主助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(prompt_id="prompt-main", model_id="model-text"),
            subagents=(
                SubAgentDefinition(
                    agent_key="orders",
                    name="订单子助手",
                    description="查订单",
                    prompt_id="prompt-main",
                    model_id="model-text",
                ),
            ),
        ),
    )
    parent_ctx = AgentContext(
        conversation_id="conv-1",
        tenant_code="acme",
        principal_id="user-42",
        user_name="李四",
        authorization="Bearer sub-token",
    )
    tool = delegate_tool(
        _CapturingResolver(),
        _scope(),
        record,
        _ImmediateExecutor(),  # type: ignore[arg-type]
        context=parent_ctx,
    )

    try:
        await tool.function({"agent_key": "orders", "task": "查一下订单"}, None)  # type: ignore[arg-type]
    except RuntimeError as exc:
        assert str(exc) == "stop-after-capture"

    assert len(captured_contexts) == 1
    assert captured_contexts[0] is parent_ctx


async def test_resolve_model_enforces_resource_access_grants() -> None:
    import pytest

    from zhizhi_platform.runtime_contracts import ZhizhiModelNotConfiguredError

    class _StubResourceAccess:
        def __init__(self, allowed_models: frozenset[str], allowed_agents: frozenset[str]) -> None:
            self._models = allowed_models
            self._agents = allowed_agents

        async def allowed_ids(self, resource_type: str, _scope: object) -> frozenset[str]:
            if resource_type == "model":
                return self._models
            if resource_type == "agent":
                return self._agents
            return frozenset()

    class _NoDefaultModelResolver(_StubModelResolver):
        async def resolve(self, _access: object) -> None:  # type: ignore[override]
            return None

    record = ManagedAgentRecord(
        id="agent-revoked-model",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="assistant",
        name="受限助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-text",
                vision_model_id="model-vl",
            )
        ),
    )
    snapshot = _snapshot_with_prompt(records=(record,))
    # Main model revoked and no authorized default binding -> must fail closed.
    resolver = ZhizhiCapabilityResolver(
        models=_NoDefaultModelResolver({"model-text": False, "model-vl": True}),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        resource_access=_StubResourceAccess(frozenset(), frozenset({"agent-revoked-model"})),  # type: ignore[arg-type]
        agent_snapshots=snapshot,
    )
    with pytest.raises(ZhizhiModelNotConfiguredError):
        await resolver.resolve_for_turn(_scope(), record=record)

    # Even if a vision model or default tenant model is allowed, revoked main model fails closed in supports_vision_for_context.
    resolver_main_revoked_vl_allowed = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False, "model-vl": True}, default_vision=True),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        resource_access=_StubResourceAccess(
            frozenset({"model-vl"}), frozenset({"agent-revoked-model"})
        ),  # type: ignore[arg-type]
        agent_snapshots=snapshot,
    )
    with pytest.raises(ZhizhiModelNotConfiguredError):
        await resolver_main_revoked_vl_allowed.supports_vision_for_context(
            _scope(), agent_key="assistant"
        )

    # Main model allowed, vision model revoked -> vision check returns False (does not use revoked VL).
    resolver_vl_revoked = ZhizhiCapabilityResolver(
        models=_NoDefaultModelResolver({"model-text": False, "model-vl": True}),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        resource_access=_StubResourceAccess(
            frozenset({"model-text"}), frozenset({"agent-revoked-model"})
        ),  # type: ignore[arg-type]
        agent_snapshots=snapshot,
    )
    assert await resolver_vl_revoked.supports_vision_for_context(_scope(), agent_key="assistant") is False


async def test_native_vision_model_passes_no_vision_analyzer_to_mcp_bind() -> None:
    captured_analyzers: list[object | None] = []

    class _FakeServer:
        profile = "generic"

    class _FakeToolRef:
        id = "tool-1"

    class _FakeEntry:
        server = _FakeServer()
        tool = _FakeToolRef()

    class _FakeBoundTool:
        name = "mcp_demo"

    class _StubMcpRuntime:
        async def resolve(self, _access: object) -> list[_FakeEntry]:
            return [_FakeEntry()]

        def bind(
            self,
            _entry: _FakeEntry,
            _access: object,
            _image_store: object,
            *,
            support_vision: bool = False,
            vision_analyzer: object | None = None,
            variables: dict[str, object] | None = None,
        ) -> Any:
            _ = (support_vision, variables)
            captured_analyzers.append(vision_analyzer)
            return _FakeBoundTool()

    native_vl_record = ManagedAgentRecord(
        id="agent-native-vl",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="vl_main",
        name="原生视觉助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-vl",
                vision_model_id="model-vl",
            )
        ),
    )
    text_with_vl_record = ManagedAgentRecord(
        id="agent-text-vl",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="text_vl",
        name="文本加识图助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(
                prompt_id="prompt-main",
                model_id="model-text",
                vision_model_id="model-vl",
            )
        ),
    )
    snapshot = _snapshot_with_prompt(records=(native_vl_record, text_with_vl_record))
    resolver = ZhizhiCapabilityResolver(
        models=_StubModelResolver({"model-text": False, "model-vl": True}),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        mcp_runtime=_StubMcpRuntime(),  # type: ignore[arg-type]
        agent_snapshots=snapshot,
    )

    resolved_native = await resolver.resolve_for_turn(_scope(), record=native_vl_record)
    assert resolved_native.image_analyzer is None
    assert captured_analyzers[-1] is None

    resolved_text = await resolver.resolve_for_turn(_scope(), record=text_with_vl_record)
    assert resolved_text.image_analyzer is not None
    assert captured_analyzers[-1] is not None


async def test_explicit_model_id_does_not_fallback_to_unauthorized_default() -> None:
    import pytest

    from zhizhi_platform.prompt import ZHIZHI_DYNAMIC_BOUNDARY
    from zhizhi_platform.prompt_management.domain import PromptRenderContext, PromptWrite
    from zhizhi_platform.prompt_management.rendering import render
    from zhizhi_platform.runtime_contracts import ZhizhiModelNotConfiguredError

    class _MissingByIdResolver(_StubModelResolver):
        async def resolve_by_id(self, _access: object, _model_id: str) -> None:  # type: ignore[override]
            return None

    class _StubResourceAccess:
        async def allowed_ids(self, resource_type: str, _scope: object) -> frozenset[str]:
            if resource_type == "model":
                return frozenset({"model-disabled"})
            if resource_type == "agent":
                return frozenset({"agent-1"})
            return frozenset()

    record = ManagedAgentRecord(
        id="agent-1",
        tenant_id="tenant-1",
        owner_scope_type="tenant",
        agent_key="assistant",
        name="受限助手",
        config=ManagedAgentConfig(
            main=MainAgentConfig(prompt_id="prompt-main", model_id="model-disabled")
        ),
    )
    resolver = ZhizhiCapabilityResolver(
        models=_MissingByIdResolver({"model-disabled": False}, default_vision=True),
        catalogs=_StubCatalogResolver(),
        workspace_backends=lambda _s: object(),  # type: ignore[arg-type,return-value]
        resource_access=_StubResourceAccess(),  # type: ignore[arg-type]
        agent_snapshots=_snapshot_with_prompt(records=(record,)),
    )
    with pytest.raises(ZhizhiModelNotConfiguredError):
        await resolver.resolve_for_turn(_scope(), record=record)
    assert await resolver.resolve_title_model(_scope(), record) is None

    # Concatenating split boundary marker across literal + custom variable must fail render
    half = ZHIZHI_DYNAMIC_BOUNDARY[:16]
    rest = ZHIZHI_DYNAMIC_BOUNDARY[16:]
    preview = render(
        PromptWrite(
            name="split-boundary",
            static_items=(PromptItem(key="s1", content=f"{half}{{{{custom.rest}}}}"),),
            dynamic_items=(),
        ),
        {},
        PromptRenderContext(),
        custom_variables={"custom.rest": rest},
    )
    assert preview.errors
    assert preview.full == ""

