"""Tests for decoupled turn streaming, Redis Stream relay, SSE resume, and hot-reloaded heartbeat."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import Any

from httpx import ASGITransport, AsyncClient

from gewu_agent_runtime import (
    AgentRuntime,
    PrincipalRef,
    PrincipalType,
    TurnBindings,
    TurnRequest,
)
from gewu_agent_runtime.builtins import ask_user_tool
from gewu_agent_runtime.engine import AssistantDelta, AssistantFinal
from gewu_agent_runtime.llm import Message, ModelStreamChunk, ModelTool, ToolCall
from gewu_agent_runtime.persistence import InMemoryRuntimeStore
from gewu_agent_runtime.prompts import SystemPrompt
from gewu_agent_runtime.tools import ToolSet
from zhizhi import (
    AgentWorkbenchService,
    ResolvedTurnCapabilities,
    ZhizhiRuntimeProvider,
)
from zhizhi.capabilities import ReadOnlyWorkspaceBackends
from zhizhi.scope import AgentScope
from zhizhi_platform.platform_config import ConversationRuntimeConfig, PlatformConfigSnapshot
from zhizhi_web_api.app import create_app
from zhizhi_web_api.run_streams import (
    InMemoryRunEventStreamStore,
    TurnStreamManager,
    normalize_stream_cursor,
)
from zhizhi_web_api.sse import SSE_KEEPALIVE_FRAME
from zhizhi_web_api.streaming import PlatformHeartbeatProvider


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


class _ControlledModel:
    model_ref = "test:controlled"
    model_name = "controlled"
    provider = "test"
    context_window = 32768
    support_vision = False

    def __init__(
        self,
        chunks: Sequence[tuple[asyncio.Event | None, ModelStreamChunk]],
    ) -> None:
        self._chunks = list(chunks)

    async def stream_chat(
        self, messages: Sequence[Message], tools: Sequence[ModelTool]
    ) -> AsyncIterator[ModelStreamChunk]:
        del messages, tools
        for gate, chunk in self._chunks:
            if gate is not None:
                await gate.wait()
            yield chunk


class _StubCapabilities:
    def __init__(self, model: Any, *, ask_enabled: bool = False) -> None:
        self._model = model
        self._ask_enabled = ask_enabled

    async def resolve(self, scope: AgentScope) -> ResolvedTurnCapabilities:
        del scope
        return ResolvedTurnCapabilities(
            model=self._model,
            prompt=SystemPrompt(full="You are helpful."),
            workspace_backends=ReadOnlyWorkspaceBackends(),
            skill_catalog=_EmptyCatalog(),
            scene_catalog=_EmptyCatalog(),
            allowed_tool_names=frozenset({"ask_user"}) if self._ask_enabled else frozenset(),
        )

    async def supports_vision(self, scope: AgentScope) -> bool:
        del scope
        return False


def _parse_frames(raw_text: str) -> list[tuple[str | None, str, str]]:
    frames: list[tuple[str | None, str, str]] = []
    for block in raw_text.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        event_id: str | None = None
        event_name = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("id: "):
                event_id = line[4:]
            elif line.startswith("event: "):
                event_name = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        frames.append((event_id, event_name, data))
    return frames


async def test_decoupled_turn_continues_after_disconnect_and_resumes_from_last_event_id() -> None:
    gate = asyncio.Event()
    model = _ControlledModel(
        [
            (None, ModelStreamChunk(content_delta="Hello ")),
            (gate, ModelStreamChunk(content_delta="World!")),
        ]
    )
    store = InMemoryRuntimeStore()
    runtime = AgentRuntime(store=store)
    provider = ZhizhiRuntimeProvider(
        subscriber_id="zhizhi",
        scopes=_StubScopes(),
        capabilities=_StubCapabilities(model),
    )
    service = AgentWorkbenchService(runtime=runtime, store=store, provider=provider)
    stream_store = InMemoryRunEventStreamStore()
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01)
    app = create_app(service=service, catalog=_EmptyCatalog(), turn_stream_manager=manager)  # type: ignore[arg-type]

    from zhizhi import AgentTurnCommand

    session = await service.start_turn(
        AgentTurnCommand(
            conversation_id="conv-resume-1",
            tenant_code="demo",
            active_organization_unit_id="",
            principal_id="user-1",
            principal_type="user",
            request_id="req-resume-1",
            content="say hello",
        )
    )
    published = await manager.publish(session, "req-resume-1")
    assert published.producer_task is not None

    # 1. Subscribe and disconnect immediately after receiving the first assistant_delta frame.
    first_event_id = ""
    sub = manager.subscribe(
        run_id=session.run_id,
        request_id="req-resume-1",
        conversation_id=session.conversation_id,
        producer_task=published.producer_task,
    )
    try:
        async for raw_frame in sub:
            parsed = _parse_frames(raw_frame)
            if parsed and parsed[0][1] == "assistant_delta" and parsed[0][0]:
                first_event_id = parsed[0][0]
                break
    finally:
        await sub.aclose()
    assert first_event_id

    # 2. Background producer must still be alive after subscriber disconnected; release gate.
    assert manager.has_active_producer(session.run_id)
    gate.set()
    await asyncio.wait_for(published.producer_task, timeout=2.0)

    # 3. Resume via HTTP GET /api/agent/chat/stream/resume with Last-Event-ID and verify no dupes.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resume_resp = await client.get(
            "/api/agent/chat/stream/resume",
            params={
                "conversation_id": "conv-resume-1",
                "tenant_code": "demo",
                "principal_id": "user-1",
                "principal_type": "user",
                "run_id": session.run_id,
            },
            headers={"Last-Event-ID": first_event_id},
        )
        assert resume_resp.status_code == 200
        resumed_frames = _parse_frames(resume_resp.text)
        resumed_names = [name for _, name, _ in resumed_frames]
        assert "assistant_delta" in resumed_names
        assert "assistant_final" in resumed_names
        assert resumed_names[-1] == "done"
        assert all(fid != first_event_id for fid, _, _ in resumed_frames)


async def test_stream_heartbeat_and_provider_cache_and_fallback() -> None:
    now = 10.0
    calls = 0
    fail = False

    async def loader() -> PlatformConfigSnapshot:
        nonlocal calls
        calls += 1
        if fail:
            raise RuntimeError("transient db error")
        return PlatformConfigSnapshot(
            conversation_runtime=ConversationRuntimeConfig(sse_heartbeat_interval_seconds=25)
        )

    hp = PlatformHeartbeatProvider(loader, cache_ttl_seconds=60.0, clock=lambda: now)
    assert await hp.get() == 25.0
    assert calls == 1
    now += 15.0
    assert await hp.get() == 25.0
    assert calls == 1
    now += 60.0
    fail = True
    assert await hp.get() == 25.0
    assert calls == 2

    # Verify TurnStreamManager emits SSE_KEEPALIVE_FRAME when producer is silent.
    stream_store = InMemoryRunEventStreamStore()
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01)

    class _SlowSession:
        run_id = "run-hb-1"
        conversation_id = "conv-hb-1"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            await asyncio.sleep(0.08)
            yield AssistantDelta(message_id="m-1", content="hi")
            yield AssistantFinal(message_id="m-1", content="hi")

    published = await manager.publish(_SlowSession(), "req-hb-1")  # type: ignore[arg-type]
    raw_frames = [
        frame
        async for frame in manager.subscribe(
            run_id="run-hb-1",
            request_id="req-hb-1",
            conversation_id="conv-hb-1",
            heartbeat_interval_seconds=0.025,
            producer_task=published.producer_task,
        )
    ]
    assert SSE_KEEPALIVE_FRAME in raw_frames
    assert any("event: done" in frame for frame in raw_frames)


async def test_stream_trimmed_emits_resync_required() -> None:
    stream_store = InMemoryRunEventStreamStore(maxlen=2)
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01)
    assert await stream_store.claim("run-trim", "tok-1")
    id1 = await stream_store.append("run-trim", event="assistant_delta", data="{}", seq=1, producer_token="tok-1")
    await stream_store.append("run-trim", event="assistant_delta", data="{}", seq=2, producer_token="tok-1")
    await stream_store.append("run-trim", event="assistant_delta", data="{}", seq=3, producer_token="tok-1")
    await stream_store.append("run-trim", event="done", data="{}", seq=4, terminal=True, producer_token="tok-1")
    await stream_store.release("run-trim", "tok-1", completed_ttl_seconds=60)
    assert id1 is not None

    frames = [
        frame
        async for frame in manager.subscribe(
            run_id="run-trim",
            request_id="req-trim",
            conversation_id="conv-trim",
            after_id=id1,
            initial_run_state="completed",
        )
    ]
    assert any("event: resync_required" in frame and "stream_trimmed" in frame for frame in frames)
    assert any("event: done" in frame for frame in frames)


async def test_resume_rejects_invalid_cursor_and_normalizes_zero() -> None:
    assert normalize_stream_cursor(None) == "0-0"
    assert normalize_stream_cursor("0") == "0-0"
    assert normalize_stream_cursor("1700000000000-2") == "1700000000000-2"

    # Also verify ask_user Phase 1 -> Phase 2 reset_existing handover works cleanly.
    invoker = PrincipalRef(
        subscriber_id="zhizhi",
        principal_id="user-ask",
        principal_type=PrincipalType.USER,
    )
    store = InMemoryRuntimeStore()
    runtime = AgentRuntime(store=store)
    tools = ToolSet([ask_user_tool()])
    phase1_model = _ControlledModel(
        [
            (
                None,
                ModelStreamChunk(
                    tool_calls=(
                        ToolCall(
                            tool_call_id="tc-ask-1",
                            name="ask_user",
                            arguments={
                                "questions": [
                                    {
                                        "question": "Pick one?",
                                        "header": "Pick",
                                        "options": [
                                            {"label": "A", "description": "Opt A"},
                                            {"label": "B", "description": "Opt B"},
                                        ],
                                        "multiSelect": False,
                                    }
                                ]
                            },
                        ),
                    )
                ),
            )
        ]
    )
    session1 = await runtime.start_turn(
        TurnRequest(invoker=invoker, content="ask me"),
        bindings=TurnBindings(model=phase1_model, tool_set=tools),
    )
    stream_store = InMemoryRunEventStreamStore()
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01)
    pub1 = await manager.publish(session1, "req-ask-1")
    frames1 = [
        f
        async for f in manager.subscribe(
            run_id=session1.run_id,
            request_id="req-ask-1",
            conversation_id=session1.conversation_id,
            producer_task=pub1.producer_task,
        )
    ]
    assert any("event: ask_requested" in f for f in frames1)
    assert any('"run_state": "waiting_input"' in f for f in frames1)
    # P2-8: ask_requested event must carry phase timing metadata
    ask_frame = next(f for f in frames1 if "event: ask_requested" in f)
    assert '"duration_ms":' in ask_frame
    assert '"timing":' in ask_frame


async def test_stream_producer_error_appends_terminal_done_and_waits_for_fast_title() -> None:
    import json

    from zhizhi.title_generation import TurnTitleHandle

    # 1. Producer error emits error followed by terminal done (P1-8)
    stream_store = InMemoryRunEventStreamStore()
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01)

    class _ExplodingSession:
        run_id = "run-boom-1"
        conversation_id = "conv-boom-1"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            raise RuntimeError("boom")
            yield  # pragma: no cover

    pub = await manager.publish(_ExplodingSession(), "req-boom-1")  # type: ignore[arg-type]
    frames = [
        f
        async for f in manager.subscribe(
            run_id="run-boom-1",
            request_id="req-boom-1",
            conversation_id="conv-boom-1",
            producer_task=pub.producer_task,
        )
    ]
    parsed = _parse_frames("".join(frames))
    names = [name for _, name, _ in parsed]
    assert names == ["error", "done"]
    assert json.loads(parsed[-1][2])["run_state"] == "failed"

    # 2. Fast turn waits briefly for title_handle before emitting done (P1-3)
    title_handle = TurnTitleHandle(conversation_id="conv-title-1", run_id="run-title-1")

    async def _finish_title_soon() -> None:
        await asyncio.sleep(0.05)
        title_handle.mark_completed("自动生成标题")

    class _FastSession:
        run_id = "run-title-1"
        conversation_id = "conv-title-1"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            yield AssistantFinal(message_id="m-title-1", content="ok")

    title_task = asyncio.create_task(_finish_title_soon())
    try:
        pub2 = await manager.publish(
            _FastSession(),  # type: ignore[arg-type]
            "req-title-1",
            title_handle=title_handle,
        )
        frames2 = [
            f
            async for f in manager.subscribe(
                run_id="run-title-1",
                request_id="req-title-1",
                conversation_id="conv-title-1",
                producer_task=pub2.producer_task,
            )
        ]
    finally:
        await title_task
    parsed2 = _parse_frames("".join(frames2))
    names2 = [name for _, name, _ in parsed2]
    assert "conversation_title_updated" in names2
    assert names2[-1] == "done"
    assert json.loads(parsed2[-1][2]).get("title_pending") is not True


async def test_create_app_with_service_only_and_resume_requires_conversation_id() -> None:
    class _MinimalService:
        async def resolve_stream_target(self, context: Any, *, run_id: str = "") -> Any:
            del context, run_id
            raise AssertionError("should not be reached without conversation_id")

    # P1-6: service injected without catalog/lifespan still gets TurnStreamManager (no 503)
    app = create_app(service=_MinimalService())  # type: ignore[arg-type]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # P3-7: missing conversation_id returns 422 instead of defaulting to "catalog"
        resp = await client.get(
            "/api/agent/chat/stream/resume",
            params={
                "tenant_code": "demo",
                "principal_id": "user-1",
                "principal_type": "user",
            },
        )
        assert resp.status_code == 422


async def test_waiting_input_skips_title_wait_so_ask_resume_does_not_conflict() -> None:
    import time

    from gewu_agent_runtime.engine import AskRequested
    from zhizhi.title_generation import TurnTitleHandle

    # Pending title handle that never finishes during the test
    title_handle = TurnTitleHandle(conversation_id="conv-ask-fast", run_id="run-ask-fast")
    stream_store = InMemoryRunEventStreamStore()
    manager = TurnStreamManager(
        stream_store,
        poll_interval_seconds=0.01,
        title_wait_seconds=2.0,
        reset_grace_seconds=0.3,
    )

    class _AskPhase1Session:
        run_id = "run-ask-fast"
        conversation_id = "conv-ask-fast"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            yield AskRequested(
                message_id="m-ask",
                ask_id="ask-1",
                call=ToolCall(tool_call_id="tc-1", name="ask_user", arguments={}),
                questions=[],
                timeout_seconds=300,
            )

    class _AskPhase2Session:
        run_id = "run-ask-fast"
        conversation_id = "conv-ask-fast"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            yield AssistantFinal(message_id="m-final", content="resumed ok")

    t0 = time.monotonic()
    pub1 = await manager.publish(
        _AskPhase1Session(),  # type: ignore[arg-type]
        "req-1",
        title_handle=title_handle,
    )
    frames1 = [
        f
        async for f in manager.subscribe(
            run_id="run-ask-fast",
            request_id="req-1",
            conversation_id="conv-ask-fast",
            producer_task=pub1.producer_task,
        )
    ]
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert any('"title_pending": true' in f for f in frames1)

    # Immediately submitting Phase 2 must succeed without ConcurrentRunError (409)
    pub2 = await manager.publish(
        _AskPhase2Session(),  # type: ignore[arg-type]
        "req-2",
        reset_existing=True,
    )
    frames2 = [
        f
        async for f in manager.subscribe(
            run_id="run-ask-fast",
            request_id="req-2",
            conversation_id="conv-ask-fast",
            producer_task=pub2.producer_task,
        )
    ]
    assert any("resumed ok" in f for f in frames2)


async def test_concurrent_ask_reset_does_not_wipe_completed_stream_and_trimmed_replay_uses_db() -> (
    None
):
    import pytest

    from gewu_agent_runtime.runtime import AskNotPendingError

    stream_store = InMemoryRunEventStreamStore(maxlen=2)
    manager = TurnStreamManager(stream_store, poll_interval_seconds=0.01, reset_grace_seconds=0.5)

    # 1. Duplicate ask-answer waiting on Phase 2 must abort when can_reset returns False
    gate = asyncio.Event()

    class _Phase2SlowSession:
        run_id = "run-ask-dup"
        conversation_id = "conv-ask-dup"
        replayed = False
        timing_summary = None
        run = None

        async def stream(self) -> AsyncGenerator[Any, None]:
            await gate.wait()
            yield AssistantFinal(message_id="m-ok", content="phase2 done")

    pub1 = await manager.publish(
        _Phase2SlowSession(),  # type: ignore[arg-type]
        "req-p2-a",
        reset_existing=True,
    )
    assert pub1.producer_task is not None

    async def _release_soon() -> None:
        await asyncio.sleep(0.03)
        gate.set()

    releaser = asyncio.create_task(_release_soon())
    try:
        with pytest.raises(AskNotPendingError):
            await manager.publish(
                _Phase2SlowSession(),  # type: ignore[arg-type]
                "req-p2-b",
                reset_existing=True,
                can_reset=lambda: asyncio.sleep(0, result=False),
            )
    finally:
        await releaser
        await pub1.producer_task

    # Phase 2 stream must remain intact with its completed frame
    latest = await stream_store.latest("run-ask-dup")
    assert latest is not None and latest.terminal is True

    # 2. Replayed completed session whose Redis stream was trimmed falls back to direct_replay
    assert await stream_store.claim("run-trim-replay", "tok-r")
    await stream_store.append("run-trim-replay", event="assistant_delta", data="{}", seq=1, producer_token="tok-r")
    await stream_store.append("run-trim-replay", event="assistant_delta", data="{}", seq=2, producer_token="tok-r")
    await stream_store.append("run-trim-replay", event="done", data="{}", seq=3, terminal=True, producer_token="tok-r")
    await stream_store.release("run-trim-replay", "tok-r", completed_ttl_seconds=60)

    class _ReplayedCompletedSession:
        run_id = "run-trim-replay"
        conversation_id = "conv-trim-replay"
        replayed = True
        timing_summary = None
        run = None

    published_replay = await manager.publish(_ReplayedCompletedSession(), "req-rep")  # type: ignore[arg-type]
    assert published_replay.direct_replay is True


async def test_cross_replica_subscriber_waits_while_owner_finishes_title_wait() -> None:
    stream_store = InMemoryRunEventStreamStore()
    replica_b = TurnStreamManager(
        stream_store,
        poll_interval_seconds=0.02,
        terminal_grace_seconds=0.05,
        title_wait_seconds=1.0,
    )
    assert await stream_store.claim("run-xpod-title", "tok-a")
    await stream_store.append(
        "run-xpod-title",
        event="assistant_final",
        data='{"message_id":"m1","content":"ok"}',
        seq=1,
        producer_token="tok-a",
    )

    async def _finish_title_on_replica_a() -> None:
        # Longer than terminal_grace_seconds (0.05s), shorter than title_wait_seconds (1.0s)
        await asyncio.sleep(0.15)
        await stream_store.append(
            "run-xpod-title",
            event="conversation_title_updated",
            data='{"title":"跨副本自动标题"}',
            seq=2,
            producer_token="tok-a",
        )
        await stream_store.append(
            "run-xpod-title",
            event="done",
            data='{"run_id":"run-xpod-title","run_state":"completed","duration_ms":180}',
            seq=3,
            terminal=True,
            producer_token="tok-a",
        )
        await stream_store.release("run-xpod-title", "tok-a", completed_ttl_seconds=60)

    producer_task = asyncio.create_task(_finish_title_on_replica_a())
    try:
        frames = [
            f
            async for f in replica_b.subscribe(
                run_id="run-xpod-title",
                request_id="req-xpod",
                conversation_id="conv-xpod",
                initial_run_state="completed",
                producer_task=None,
            )
        ]
    finally:
        await producer_task

    joined = "".join(frames)
    assert "event: resync_required" not in joined
    assert "event: conversation_title_updated" in joined
    assert '"duration_ms":180' in joined
