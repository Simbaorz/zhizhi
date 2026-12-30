"""Tests for Zhizhi dynamic prompt management, two-level groups, rendering, and presets."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from gewu_core import ApplicationError
from zhizhi_platform.prompt import ZHIZHI_DYNAMIC_BOUNDARY
from zhizhi_platform.prompt_management.domain import (
    FragmentGroupWrite,
    FragmentWrite,
    PromptItem,
    PromptRenderContext,
    PromptWrite,
)
from zhizhi_platform.prompt_management.presets import (
    DEFAULT_ASSISTANT_PROMPT_ID,
    seed_prompt_presets,
)
from zhizhi_platform.prompt_management.rendering import render
from zhizhi_platform.prompt_management.repository import PromptRepository
from zhizhi_platform.schema import ensure_schema
from zhizhi_platform.variables import VariableRepository, VariableWrite


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    await ensure_schema(engine, auto_create=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def test_prompt_presets_seed_and_render_cleanly(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await seed_prompt_presets(sessions)
    # Re-seeding is idempotent
    await seed_prompt_presets(sessions)

    repo = PromptRepository(sessions)
    library = await repo.library()
    assert len(library.groups) >= 2
    assert len(library.fragments) >= 5
    prompt_ids = {prompt.id for prompt in library.prompts}
    assert DEFAULT_ASSISTANT_PROMPT_ID in prompt_ids

    default_prompt = next(p for p in library.prompts if p.id == DEFAULT_ASSISTANT_PROMPT_ID)
    fragments_by_id = {f.id: f for f in library.fragments}
    preview = render(
        PromptWrite.model_validate(default_prompt.model_dump(exclude={"id", "update_time"})),
        fragments_by_id,
        PromptRenderContext(
            tool_names=("list", "read", "grep", "skill", "ask_user", "query_business_data"),
            variables={
                "session.tenant_name": "致知科技",
                "session.tenant_code": "zhizhi",
                "session.organization_path": "致知科技 / 研发部",
                "session.user_name": "张三",
            },
        ),
    )
    assert preview.errors == ()
    assert ZHIZHI_DYNAMIC_BOUNDARY in preview.full
    assert "致知科技" in preview.full


async def test_two_level_fragment_groups_and_delete_protection(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    repo = PromptRepository(sessions)

    top = await repo.save_group(None, FragmentGroupWrite(name="主智能体", sort_order=1), "admin-1")
    child = await repo.save_group(
        None,
        FragmentGroupWrite(name="通用规范", parent_id=top.id, sort_order=1),
        "admin-1",
    )

    # Third level must be rejected
    with pytest.raises(ApplicationError):
        await repo.save_group(
            None,
            FragmentGroupWrite(name="三级分组", parent_id=child.id),
            "admin-1",
        )

    # Duplicate sibling name rejected
    with pytest.raises(ApplicationError):
        await repo.save_group(
            None,
            FragmentGroupWrite(name="通用规范", parent_id=top.id),
            "admin-1",
        )

    # Top group cannot be deleted while it has child groups
    with pytest.raises(ApplicationError):
        await repo.delete_group(top.id, top.version)

    # Attach a fragment to child group -> child group cannot be deleted
    frag = await repo.save_fragment(
        None,
        FragmentWrite(
            name="角色设定",
            group_id=child.id,
            content="你是 {{system.assistant_name}}。",
        ),
        "admin-1",
    )
    with pytest.raises(ApplicationError):
        await repo.delete_group(child.id, child.version)

    # Unassign fragment from child group, then child and top can be deleted cleanly
    await repo.save_fragment(
        frag.id,
        FragmentWrite(
            name="角色设定",
            group_id=None,
            content="你是 {{system.assistant_name}}。",
            version=frag.version,
        ),
        "admin-1",
    )
    await repo.delete_group(child.id, child.version)
    await repo.delete_group(top.id, top.version)


async def test_sensitive_session_variable_blocked_in_prompt_and_custom_var_supported(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(ValueError, match="敏感会话变量"):
        FragmentWrite(name="非法片段", content="token={{session.authorization}}")

    var_repo = VariableRepository(sessions)
    await var_repo.save(
        None,
        VariableWrite(
            key="custom.company_brand",
            name="品牌名称",
            value="致知开源平台",
        ),
    )
    repo = PromptRepository(sessions)
    frag = await repo.save_fragment(
        None,
        FragmentWrite(name="品牌介绍", content="欢迎使用 {{custom.company_brand}}！"),
        "admin-1",
    )
    prompt = await repo.save_prompt(
        None,
        PromptWrite(
            name="测试提示词",
            static_items=(PromptItem(key="intro", fragment_id=frag.id),),
            dynamic_items=(),
        ),
        "admin-1",
    )
    assert prompt.id
    preview = render(
        PromptWrite.model_validate(prompt.model_dump(exclude={"id", "update_time"})),
        {frag.id: frag},
        PromptRenderContext(tool_names=()),
        custom_variables={"custom.company_brand": "致知开源平台"},
    )
    assert preview.errors == ()
    assert "致知开源平台" in preview.static_text

    # Referenced fragment cannot be deactivated while used by a prompt
    with pytest.raises(ApplicationError, match="解除引用"):
        await repo.save_fragment(
            frag.id,
            FragmentWrite(
                name="品牌介绍",
                content="欢迎使用 {{custom.company_brand}}！",
                status="inactive",
                version=frag.version,
            ),
            "admin-1",
        )
