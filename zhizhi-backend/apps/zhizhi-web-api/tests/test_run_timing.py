"""Tests for per-run timing exposure on SSE frames and message history APIs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import ASGITransport, AsyncClient

from gewu_agent_runtime import AgentRuntime, PrincipalRef, PrincipalType
from gewu_agent_runtime.domain import AgentRun, AgentRunStatus, MessageKind, NewConversationMessage
from gewu_agent_runtime.llm import Message, MessageRole, ModelStreamChunk, ModelTool
from gewu_agent_runtime.persistence import InMemoryRuntimeStore
from gewu_agent_runtime.prompts import SystemPrompt
from zhizhi import (
    AgentWorkbenchService,
    ResolvedTurnCapabilities,
    ZhizhiRuntimeProvider,
    resolve_run_duration_ms,
    resolve_run_timing,
)
from zhizhi.capabilities import ReadOnlyWorkspaceBackends
from zhizhi.scope import AgentScope
from zhizhi_web_api.app import create_app


class _StubScopes:
    async def resolve(
        self,
        *,
        tenant_code: str,
        active_organization_unit_id: str,
        principal_id: str,
        principal_type: str,
    ) -> AgentScope:
        return AgentScope(
            tenant_id="tenant-1",
            tenant_code=tenant_code,
            tenant_storage_key="tenant-1",
            organization_unit_ids=(active_organization_unit_id,) if active_organization_unit_id else (),
            organization_path=(),
            principal_id=principal_id,
            principal_type=principal_type,
        )


class _EmptyCatalog:
    async def list_skills(self, *, limit: int | None = None) -> Sequence[Any]:
        del limit
        return ()

    async def get_skill(self, name: str) -> Any:
        del name
        return None

    async def get_skill_by_asset_key(self, asset_key: str) -> Any:
        del asset_key
        return None

    async def get_scene(self, asset_key: str) -> Any:
        del asset_key
        return None


class _DelayedModel:
    model_ref = "test:delayed"
    model_name = "delayed"
    provider = "test"
    context_window = 32768
    support_vision = False

    async def stream_chat(
        self, messages: Sequence[Message], tools: Sequence[ModelTool]
    ) -> AsyncIterator[ModelStreamChunk]:
        del messages, tools
        await asyncio.sleep(0.025)
        yield ModelStreamChunk(content_delta="Answer with timing.")


class _StubCapabilities:
    async def resolve(self, scope: AgentScope) -> ResolvedTurnCapabilities:
        del scope
        return ResolvedTurnCapabilities(
            model=_DelayedModel(),
            prompt=SystemPrompt(full="Helpful."),
            workspace_backends=ReadOnlyWorkspaceBackends(),
            skill_catalog=_EmptyCatalog(),
            scene_catalog=_EmptyCatalog(),
            allowed_tool_names=frozenset(),
        )

    async def supports_vision(self, scope: AgentScope) -> bool:
        del scope
        return False


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    result: list[tuple[str, dict[str, Any]]] = []
    for block in body.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        event_name = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        if event_name and data:
            result.append((event_name, json.loads(data)))
    return result


async def test_sse_done_and_history_api_expose_run_timing() -> None:
    store = InMemoryRuntimeStore()
    runtime = AgentRuntime(store=store)
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_StubScopes(),
        capabilities=_StubCapabilities(),
    )
    service = AgentWorkbenchService(runtime=runtime, store=store, provider=provider)
    app = create_app(service=service, catalog=_EmptyCatalog())  # type: ignore[arg-type]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/agent/chat/stream",
            json={
                "conversation_id": "conv-timing-1",
                "tenant_code": "demo",
                "active_organization_unit_id": "",
                "principal_id": "user-1",
                "principal_type": "user",
                "request_id": "req-timing-1",
                "content": "measure me",
            },
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        done_payload = next(payload for name, payload in events if name == "done")
        run_id = done_payload["run_id"]
        assert done_payload["run_state"] == "completed"
        assert isinstance(done_payload["duration_ms"], int)
        assert done_payload["duration_ms"] >= 15
        assert done_payload["timing"]["llm_calls"] == 1
        assert done_payload["timing"]["llm_ms"] >= 15
        assert done_payload["timing"]["ttft_ms"] is not None

        hist = await client.get(
            "/api/agent/conversations/conv-timing-1/messages",
            params={
                "tenant_code": "demo",
                "principal_id": "user-1",
                "principal_type": "user",
            },
        )
        assert hist.status_code == 200
        page = hist.json()
        assert run_id in page["run_timings"]
        entry = page["run_timings"][run_id]
        assert entry["status"] == "completed"
        assert entry["duration_ms"] == done_payload["duration_ms"]
        assert entry["approximate"] is False
        assert entry["timing"]["llm_calls"] == 1


def test_legacy_run_timing_falls_back_to_timestamp_approximation() -> None:
    started = datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC)
    finished = started + timedelta(seconds=2, milliseconds=350)
    legacy_run = AgentRun(
        run_id="run-legacy",
        conversation_id="conv-legacy",
        invoker=PrincipalRef(
            subscriber_id="zhizhi",
            principal_id="u1",
            principal_type=PrincipalType.USER,
        ),
        status=AgentRunStatus.COMPLETED,
        started_at=started,
        finished_at=finished,
    )
    duration_ms, approximate = resolve_run_duration_ms(legacy_run)
    assert duration_ms == 2350
    assert approximate is True
    view = resolve_run_timing(legacy_run)
    assert view.duration_ms == 2350
    assert view.approximate is True
    assert view.timing is None
    assert view.started_at is not None
    assert view.finished_at is not None


async def test_history_api_includes_legacy_approximate_timing_for_historical_runs() -> None:
    store = InMemoryRuntimeStore()
    runtime = AgentRuntime(store=store)
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_StubScopes(),
        capabilities=_StubCapabilities(),
    )
    service = AgentWorkbenchService(runtime=runtime, store=store, provider=provider)
    conv_id = provider.conversation_id("conv-legacy-hist", "user-1", tenant_code="demo")
    principal = provider.principal_for("user-1", "user")
    from gewu_agent_runtime.domain import Conversation

    await store.create_conversation(
        Conversation(
            conversation_id=conv_id,
            owner=principal,
            title="Legacy",
            metadata={
                "zhizhi": {
                    "conversation_id": "conv-legacy-hist",
                    "tenant_id": "tenant-1",
                    "tenant_code": "demo",
                    "active_organization_unit_id": "",
                    "principal_id": "user-1",
                    "principal_type": "user",
                }
            },
        )
    )
    started = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    legacy_run = await store.create_run(
        AgentRun(
            run_id="run-old-1",
            conversation_id=conv_id,
            invoker=principal,
            status=AgentRunStatus.COMPLETED,
            started_at=started,
            finished_at=started + timedelta(seconds=3),
        )
    )
    await store.append_messages(
        conv_id,
        [
            NewConversationMessage(
                role=MessageRole.ASSISTANT,
                kind=MessageKind.ASSISTANT,
                content="Old reply",
                run_id=legacy_run.run_id,
                request_id="req-old",
            )
        ],
    )
    from zhizhi import AgentContext

    page = await service.list_messages(
        AgentContext(
            conversation_id="conv-legacy-hist",
            conversation_scoped=True,
            tenant_code="demo",
            principal_id="user-1",
            principal_type="user",
        )
    )
    assert "run-old-1" in page.run_timings
    assert page.run_timings["run-old-1"].duration_ms == 3000
    assert page.run_timings["run-old-1"].approximate is True
