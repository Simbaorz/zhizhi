"""Unit tests for sectioned PlatformConfigRepository, validation, and PlatformConfigProvider."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from gewu_core import ApplicationError, ApplicationErrorKind
from zhizhi_platform.database import ZhizhiBase
from zhizhi_platform.platform_config import (
    ContextCompactionConfig,
    PlatformConfigProvider,
    PlatformConfigRepository,
    PlatformConfigSectionUpdate,
    PlatformConfigSnapshot,
    validate_section_config,
)


async def test_platform_config_sections_crud_and_optimistic_lock() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(ZhizhiBase.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        repo = PlatformConfigRepository(sessions)
        initial = await repo.load()
        assert set(initial.sections_response()) == {
            "context_compaction",
            "conversation_runtime",
            "sync_scheduler",
            "media_workspace",
            "security",
        }
        assert all(v == 0 for v in initial.versions.values())
        assert initial.conversation_runtime.sse_heartbeat_interval_seconds == 15

        saved = await repo.save_section(
            "context_compaction",
            PlatformConfigSectionUpdate(
                config={
                    **initial.context_compaction.model_dump(mode="json"),
                    "full_compaction_summary_max_chars": 3200,
                    "micro_compact_tool_mode": "selected",
                    "micro_compact_tool_names": ["read", "grep", "read"],
                },
                version=0,
            ),
            "admin-1",
        )
        assert saved.version == 1
        assert saved.config["full_compaction_summary_max_chars"] == 3200
        assert saved.config["micro_compact_tool_names"] == ["read", "grep"]

        # Stale version must fail with CONFLICT
        with pytest.raises(ApplicationError) as exc_info:
            await repo.save_section(
                "context_compaction",
                PlatformConfigSectionUpdate(config=saved.config, version=0),
                "admin-1",
            )
        assert exc_info.value.kind is ApplicationErrorKind.CONFLICT

        reloaded = await repo.load()
        assert reloaded.versions["context_compaction"] == 1
        assert reloaded.versions["security"] == 0
        policy = reloaded.context_compaction.to_compaction_policy()
        assert policy is not None
        assert policy.summary_max_chars == 3200
        assert policy.micro_compact.tool_mode == "selected"
        assert policy.micro_compact.tool_names == frozenset({"read", "grep"})
    finally:
        await engine.dispose()


def test_context_compaction_threshold_validation_and_disable() -> None:
    with pytest.raises(ValidationError):
        validate_section_config(
            "context_compaction",
            {
                "full_compaction_target_percent": 75,
                "full_compaction_trigger_percent": 75,
                "full_compaction_hard_limit_percent": 90,
            },
        )
    with pytest.raises(ValidationError):
        validate_section_config(
            "context_compaction",
            {
                "full_compaction_target_percent": 50,
                "full_compaction_trigger_percent": 95,
                "full_compaction_hard_limit_percent": 90,
            },
        )
    disabled = ContextCompactionConfig(
        full_compaction_enabled=False,
        full_compaction_hard_limit_percent=82,
    )
    disabled_policy = disabled.to_compaction_policy()
    assert disabled_policy.enabled is False
    assert disabled_policy.hard_limit_percent == 82
    assert disabled.to_micro_compact_policy().tool_mode == "all"

    # StrictInt rejects booleans for integer fields
    with pytest.raises(ValidationError):
        validate_section_config(
            "conversation_runtime",
            {"sse_heartbeat_interval_seconds": True},
        )


async def test_platform_config_provider_caches_and_tolerates_refresh_errors() -> None:
    now = 100.0
    calls = 0
    fail_next = False

    async def loader() -> PlatformConfigSnapshot:
        nonlocal calls
        calls += 1
        if fail_next:
            raise RuntimeError("db unavailable")
        return PlatformConfigSnapshot(
            versions={
                "context_compaction": calls,
                "conversation_runtime": 0,
                "sync_scheduler": 0,
                "media_workspace": 0,
                "security": 0,
            }
        )

    provider = PlatformConfigProvider(loader, cache_ttl_seconds=30.0, clock=lambda: now)
    first = await provider.get()
    assert calls == 1
    assert first.versions["context_compaction"] == 1

    # Within TTL -> cached
    now += 10.0
    second = await provider.get()
    assert calls == 1
    assert second is first

    # Expired TTL -> reload; failure preserves cached snapshot
    now += 30.0
    fail_next = True
    third = await provider.get()
    assert calls == 2
    assert third.versions["context_compaction"] == 1

    # Force refresh succeeds
    fail_next = False
    fourth = await provider.get(force_refresh=True)
    assert calls == 3
    assert fourth.versions["context_compaction"] == 3
    assert provider.cached().versions["context_compaction"] == 3


async def test_platform_config_provider_preserves_initial_for_unsaved_sections() -> None:
    from zhizhi_platform.platform_config import ConversationRuntimeConfig, PlatformConfigModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(ZhizhiBase.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        # Insert one corrupted section row to verify isolated fallback without crashing other sections
        async with sessions() as session, session.begin():
            session.add(
                PlatformConfigModel(
                    section="security",
                    config={"login_throttle_max_failures": "not-an-int"},
                    version=3,
                    updated_by_admin_user_id="admin-1",
                )
            )
        repo = PlatformConfigRepository(sessions)
        initial = PlatformConfigSnapshot(
            conversation_runtime=ConversationRuntimeConfig(ask_user_timeout_seconds=120),
        )
        provider = PlatformConfigProvider(repo.load, initial=initial)
        snapshot = await provider.get(force_refresh=True)
        # Unsaved section (version 0) preserves process YAML/initial setting
        assert snapshot.versions["conversation_runtime"] == 0
        assert snapshot.conversation_runtime.ask_user_timeout_seconds == 120
        # Corrupted section falls back safely while keeping its DB version for overwrite
        assert snapshot.versions["security"] == 3
        assert snapshot.security.login_throttle_max_failures == 5
    finally:
        await engine.dispose()


def test_business_data_truncation_always_respects_max_result_bytes() -> None:
    import json

    from zhizhi.business_data_tool import _truncate_result_to_bytes

    # Case 1: non-list rows payload exceeding limit must be strictly bounded
    non_list = {
        "data_source_tag": "SALES",
        "rows": "x" * 4000,
        "summary": "y" * 4000,
    }
    truncated_non_list = _truncate_result_to_bytes(non_list, 256)
    assert truncated_non_list["truncated"] is True
    assert (
        len(json.dumps(truncated_non_list, ensure_ascii=False, separators=(",", ":")).encode())
        <= 256
    )

    # Case 2: 0 rows with oversized columns/metadata still strictly bounded
    oversized_meta = {
        "data_source_tag": "SALES",
        "columns": [f"very_long_column_name_{i}" for i in range(200)],
        "rows": [{"a": 1}],
        "row_count": 1,
    }
    truncated_meta = _truncate_result_to_bytes(oversized_meta, 256)
    assert truncated_meta["truncated"] is True
    assert truncated_meta["row_count"] == 0
    assert (
        len(json.dumps(truncated_meta, ensure_ascii=False, separators=(",", ":")).encode()) <= 256
    )


async def test_compaction_max_output_tokens_applies_to_summary_client() -> None:
    from gewu_agent_runtime.llm import ModelRuntimeConfig
    from zhizhi_platform.llm.capability import (
        BoundCompactionModel,
        ZhizhiModelCapabilityBuilder,
        ZhizhiModelConfigRecord,
    )
    from zhizhi_platform.llm.resolution import ZhizhiModelBindingRecord

    built_configs: list[ModelRuntimeConfig] = []

    class _FakeRepo:
        async def get_config(self, config_id: str) -> ZhizhiModelConfigRecord | None:
            return ZhizhiModelConfigRecord(
                config_id=config_id,
                alias="main",
                provider="openai",
                protocol="openai",
                model_name="gpt-4.1",
                credentials_ciphertext="enc",
                credential_status="configured",
                provider_config={"context_window": 128_000},
            )

    class _FakeFactory:
        def create(self, config: ModelRuntimeConfig):
            built_configs.append(config)
            return object()

    class _FakeCipher:
        def decrypt(self, ciphertext: str) -> dict[str, object]:
            del ciphertext
            return {"api_key": "sk-test"}

    desired_tokens = {"value": 6144}
    builder = ZhizhiModelCapabilityBuilder(
        _FakeRepo(),
        _FakeFactory(),  # type: ignore[arg-type]
        _FakeCipher(),  # type: ignore[arg-type]
        compaction_max_output_tokens_provider=lambda: desired_tokens["value"],
    )
    resolved = await builder.create(
        ZhizhiModelBindingRecord(
            binding_id="b-1",
            tenant_id="t-1",
            scope_type="tenant",
            model_config_id="cfg-1",
        )
    )
    assert resolved is not None
    compaction_model = resolved.compaction_model
    assert isinstance(compaction_model, BoundCompactionModel)
    assert compaction_model.max_output_tokens == 6144
    assert built_configs[-1].generation_config["max_tokens"] == 6144

    # Rebinding with a new configured value updates both max_output_tokens and client generation_config
    rebound = compaction_model.with_max_output_tokens(2048)
    assert rebound.max_output_tokens == 2048
    assert built_configs[-1].generation_config["max_tokens"] == 2048


async def test_partial_migrated_section_json_merges_onto_yaml_fallback() -> None:
    from zhizhi_platform.platform_config import (
        ConversationRuntimeConfig,
        PlatformConfigModel,
        SyncSchedulerConfig,
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(ZhizhiBase.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as session, session.begin():
            session.add(
                PlatformConfigModel(
                    section="sync_scheduler",
                    config={"mcp_scan_interval_seconds": 90, "mcp_max_concurrency": 6},
                    version=2,
                    updated_by_admin_user_id="system",
                )
            )
            session.add(
                PlatformConfigModel(
                    section="conversation_runtime",
                    config={"snapshot_refresh_interval_seconds": 180},
                    version=1,
                    updated_by_admin_user_id="system",
                )
            )
        repo = PlatformConfigRepository(sessions)
        fallback = PlatformConfigSnapshot(
            sync_scheduler=SyncSchedulerConfig(
                scene_git_dispatch_interval_seconds=25,
                scene_git_command_timeout_seconds=300,
                mcp_validate_output_schema=True,
            ),
            conversation_runtime=ConversationRuntimeConfig(
                ask_user_timeout_seconds=120,
                run_lease_ttl_seconds=600,
            ),
        )
        loaded = await repo.load(fallback=fallback)
        # Migrated legacy fields come from DB
        assert loaded.sync_scheduler.mcp_scan_interval_seconds == 90
        assert loaded.sync_scheduler.mcp_max_concurrency == 6
        assert loaded.conversation_runtime.snapshot_refresh_interval_seconds == 180
        # Newly added fields absent in partial DB JSON inherit YAML fallback
        assert loaded.sync_scheduler.scene_git_dispatch_interval_seconds == 25
        assert loaded.sync_scheduler.scene_git_command_timeout_seconds == 300
        assert loaded.sync_scheduler.mcp_validate_output_schema is True
        assert loaded.conversation_runtime.ask_user_timeout_seconds == 120
        assert loaded.conversation_runtime.run_lease_ttl_seconds == 600
    finally:
        await engine.dispose()
