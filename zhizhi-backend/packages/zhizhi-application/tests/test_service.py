from typing import Any, cast

import pytest

from gewu_agent_runtime.domain import StoredAttachment
from gewu_agent_runtime.persistence import InMemoryRuntimeStore
from gewu_core.errors import ApplicationError
from zhizhi.contracts import (
    AgentContext,
    AgentTurnCommand,
    AgentUploadAttachmentCommand,
)
from zhizhi.provider import ZhizhiRuntimeProvider
from zhizhi.scope import AgentScope
from zhizhi.service import AgentWorkbenchService
from zhizhi_platform.iam import OrganizationUnitRef


class _Scopes:
    async def resolve(self, **context: str) -> AgentScope | None:
        code = context["tenant_code"].strip().upper()
        if code not in {"TENANT", "OTHER"}:
            return None
        return AgentScope(
            tenant_id=f"{code.lower()}-id",
            tenant_code=code,
            tenant_storage_key="tenant-key",
            organization_path=(
                OrganizationUnitRef(
                    id="division-id",
                    external_key="division",
                    storage_key="division-key",
                    name="Division",
                ),
                OrganizationUnitRef(
                    id="team-id",
                    external_key="team",
                    storage_key="team-key",
                    name="Team",
                ),
            ),
            principal_id="user-1",
            principal_type="user",
        )


class _UnusedCapabilities:
    support_vision = True

    async def resolve(self, _: AgentScope) -> Any:
        raise AssertionError("bindings must remain lazy in this test")

    async def supports_vision(self, _: AgentScope) -> bool:
        return self.support_vision


class _Media:
    storage_backend = "memory"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def save(self, resource_key: str, data: bytes, mime_type: str) -> None:
        del mime_type
        self.objects[resource_key] = data

    async def read(self, resource_key: str) -> bytes:
        return self.objects[resource_key]

    async def delete(self, resource_key: str) -> None:
        self.objects.pop(resource_key, None)

    async def close(self) -> None:
        pass


class _Runtime:
    async def start_prepared_turn(self, prepared: Any) -> str:
        return prepared.request.conversation_id


async def test_first_turn_persists_trusted_conversation_metadata() -> None:
    store = InMemoryRuntimeStore()
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=_UnusedCapabilities(),
    )
    service = AgentWorkbenchService(
        runtime=cast(Any, _Runtime()),
        store=store,
        provider=provider,
    )
    command = AgentTurnCommand(
        conversation_id="conversation-1",
        content="question",
        request_id="request-1",
        tenant_code="TENANT",
        active_organization_unit_id="team-id",
        principal_id="user-1",
        principal_type="user",
        metadata={"host_trace_id": "trace-1"},
    )

    conversation_id = await service.start_turn(command)
    conversation = await store.get_conversation(conversation_id)

    assert conversation is not None
    assert conversation.owner.principal_id == "user-1"
    assert conversation.metadata["host_trace_id"] == "trace-1"
    assert conversation.metadata["zhizhi"] == {
        "conversation_id": "conversation-1",
        "tenant_id": "tenant-id",
        "tenant_code": "TENANT",
        "active_organization_unit_id": "team-id",
        "principal_id": "user-1",
        "principal_type": "user",
    }


def _context() -> AgentContext:
    return AgentContext(
        conversation_id="conversation-1",
        tenant_code="TENANT",
        active_organization_unit_id="team-id",
        principal_id="user-1",
        principal_type="user",
    )


async def test_image_upload_creates_workbench_conversation_and_can_be_reused_by_turn() -> None:
    store = InMemoryRuntimeStore()
    capabilities = _UnusedCapabilities()
    media = _Media()
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=capabilities,
        attachment_loader=media,
    )
    runtime = _Runtime()
    service = AgentWorkbenchService(
        runtime=cast(Any, runtime),
        store=store,
        provider=provider,
        media=media,
        max_image_bytes=1024,
        max_images_per_message=4,
    )

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    attachment = await service.upload_attachment(
        AgentUploadAttachmentCommand(
            **_context().model_dump(),
            request_id="request-image-1",
            data=png_bytes,
        )
    )
    result = await service.start_turn(
        AgentTurnCommand(
            **_context().model_dump(),
            request_id="request-image-1",
            attachment_ids=(attachment.attachment_id,),
        )
    )

    assert result == provider.conversation_id("conversation-1", "user-1", tenant_code="TENANT")
    stored = await store.get_active_attachment(attachment.attachment_id, attachment.owner)
    assert isinstance(stored, StoredAttachment)
    assert await service.read_attachment_data(stored) == png_bytes


async def test_image_upload_rejects_model_without_vision_support() -> None:
    store = InMemoryRuntimeStore()
    capabilities = _UnusedCapabilities()
    capabilities.support_vision = False
    media = _Media()
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=capabilities,
        attachment_loader=media,
    )
    service = AgentWorkbenchService(
        runtime=cast(Any, _Runtime()),
        store=store,
        provider=provider,
        media=media,
    )

    with pytest.raises(ApplicationError, match="does not support image"):
        await service.upload_attachment(
            AgentUploadAttachmentCommand(
                **_context().model_dump(),
                request_id="request-image-1",
                data=(
                b"\x89PNG\r\n\x1a\n"
                b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
                b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
                b"\x00\x00\x00\x00IEND\xaeB`\x82"
            ),
            )
        )


async def test_unknown_tenant_does_not_create_a_conversation() -> None:
    store = InMemoryRuntimeStore()
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=_UnusedCapabilities(),
    )
    service = AgentWorkbenchService(runtime=cast(Any, _Runtime()), store=store, provider=provider)
    command = AgentTurnCommand(
        **_context().model_copy(update={"tenant_code": "MISSING"}).model_dump(),
        request_id="request-1",
        content="question",
    )
    with pytest.raises(ApplicationError, match="invalid or inactive"):
        await service.start_turn(command)
    assert (
        await store.get_conversation(
            provider.conversation_id("conversation-1", "user-1", tenant_code="MISSING")
        )
        is None
    )


async def test_attachment_cannot_be_reused_by_same_principal_in_another_tenant() -> None:
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=_UnusedCapabilities(),
    )
    service = AgentWorkbenchService(
        runtime=cast(Any, _Runtime()),
        store=InMemoryRuntimeStore(),
        provider=provider,
        media=_Media(),
    )
    attachment = await service.upload_attachment(
        AgentUploadAttachmentCommand(
            **_context().model_dump(),
            request_id="image-1",
            data=(
                b"\x89PNG\r\n\x1a\n"
                b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
                b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
                b"\x00\x00\x00\x00IEND\xaeB`\x82"
            ),
        )
    )
    with pytest.raises(ApplicationError, match="does not exist"):
        await service.resolve_attachment(
            _context().model_copy(update={"tenant_code": "OTHER"}),
            attachment.attachment_id,
        )


async def test_list_messages_and_subagent_messages_hide_system_and_meta_rows() -> None:
    from gewu_agent_runtime.domain import MessageKind, NewConversationMessage
    from gewu_agent_runtime.llm import MessageRole
    from gewu_agent_runtime.runtime import RuntimeConversationSnapshot

    store = InMemoryRuntimeStore()

    class _InspectRuntime(_Runtime):
        async def inspect_conversation(
            self,
            conversation_id: str,
            principal: Any,
            *,
            resolve_expired_ask: bool = False,
        ) -> RuntimeConversationSnapshot:
            del principal, resolve_expired_ask
            conv = await store.get_conversation(conversation_id)
            assert conv is not None
            return RuntimeConversationSnapshot(conversation=conv)

    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_Scopes(),
        capabilities=_UnusedCapabilities(),
    )
    service = AgentWorkbenchService(
        runtime=cast(Any, _InspectRuntime()),
        store=store,
        provider=provider,
        media=_Media(),
    )
    command = AgentTurnCommand(
        conversation_id="conversation-1",
        content="question",
        request_id="request-filter",
        tenant_code="TENANT",
        active_organization_unit_id="team-id",
        principal_id="user-1",
        principal_type="user",
    )
    runtime_conv_id = await service.start_turn(command)

    await store.append_messages(
        runtime_conv_id,
        [
            NewConversationMessage(
                role=MessageRole.SYSTEM,
                kind=MessageKind.SYSTEM,
                content="secret system prompt",
            ),
            NewConversationMessage(
                role=MessageRole.SYSTEM,
                kind=MessageKind.META,
                content="internal meta context",
            ),
            NewConversationMessage(
                role=MessageRole.USER,
                kind=MessageKind.INPUT,
                content="hello",
            ),
        ],
    )
    page = await service.list_messages(_context())
    assert [msg.content for msg in page.messages] == ["hello"]
    assert all(msg.kind not in {MessageKind.SYSTEM, MessageKind.META} for msg in page.messages)
