"""Unit tests for ZhizhiModelCapabilityBuilder."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

from gewu_agent_runtime.llm import ChatModel, Message, ModelRuntimeConfig, ModelStreamChunk
from gewu_agent_runtime.tools import Tool
from zhizhi_platform.llm.capability import (
    CONFIGURED_CREDENTIAL_STATUS,
    ZhizhiModelCapabilityBuilder,
    ZhizhiModelConfigRecord,
)
from zhizhi_platform.llm.resolution import ZhizhiModelBindingRecord


class _FakeChatModel:
    def __init__(self, config: ModelRuntimeConfig) -> None:
        self.config = config

    def stream_chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[Tool],
    ) -> AsyncIterator[ModelStreamChunk]:
        raise NotImplementedError


class _FakeConfigRepository:
    def __init__(self, config: ZhizhiModelConfigRecord | None) -> None:
        self._config = config

    async def get_config(self, config_id: str) -> ZhizhiModelConfigRecord | None:
        if self._config is not None and self._config.config_id == config_id:
            return self._config
        return None


class _FakeModelFactory:
    def __init__(self) -> None:
        self.created: list[ModelRuntimeConfig] = []

    def create(self, config: ModelRuntimeConfig) -> ChatModel:
        self.created.append(config)
        return _FakeChatModel(config)  # type: ignore[return-value]


class _FakeCipher:
    def encrypt(self, payload: dict[str, Any]) -> str:
        return "ciphertext"

    def decrypt(self, ciphertext: str) -> dict[str, Any]:
        return {"api_key": "sk-test-key"}


@pytest.mark.asyncio
async def test_capability_builder_returns_resolved_model_with_config_id() -> None:
    config = ZhizhiModelConfigRecord(
        config_id="cfg-123",
        alias="primary-llm",
        provider="openai",
        protocol="openai_compatible",
        model_name="gpt-4.1",
        endpoint_url="https://api.example.com/v1",
        status="active",
        credential_status=CONFIGURED_CREDENTIAL_STATUS,
        credentials_ciphertext="enc-payload",
        provider_config={"context_window": 64_000},
    )
    binding = ZhizhiModelBindingRecord(
        binding_id="bind-1",
        tenant_id="tenant-1",
        scope_type="tenant",
        organization_unit_id="",
        model_config_id=config.config_id,
    )
    factory = _FakeModelFactory()
    builder = ZhizhiModelCapabilityBuilder(
        repository=_FakeConfigRepository(config),
        factory=factory,
        cipher=_FakeCipher(),
    )

    resolved = await builder.create(binding)

    assert resolved is not None
    assert resolved.model_config_id == config.config_id
    assert len(factory.created) == 2
    assert factory.created[0].support_tools is True
    assert factory.created[1].support_tools is False
    assert resolved.compaction_model is not None
    assert resolved.compaction_model.model_ref == config.config_id
