"""Shared SSE transport for 致知 workbench turns."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from typing import cast

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from gewu_agent_runtime import RunTimingSummary, TurnSession
from gewu_agent_runtime.engine import AskRequested, ExecutionError
from zhizhi.title_generation import TurnTitleHandle
from zhizhi_platform.platform_config import PlatformConfigSnapshot
from zhizhi_web_api.run_streams import (
    DEFAULT_STREAM_CURSOR,
    TERMINAL_RUN_STATES,
    InMemoryRunEventStreamStore,
    TurnStreamManager,
    extract_session_run_state,
    extract_session_timing,
    normalize_stream_cursor,
    safe_stream_error_parts,
    terminal_run_state_for_event,
)
from zhizhi_web_api.sse import (
    SSE_KEEPALIVE_FRAME,
    encode_sse_event,
    encode_stream_end,
    format_sse_frame,
)

logger = logging.getLogger(__name__)

DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 15.0
DEFAULT_HEARTBEAT_CACHE_TTL_SECONDS = 60.0
DEFAULT_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class PlatformHeartbeatProvider:
    """Read sse_heartbeat_interval_seconds from zhizhi_platform_config with a short TTL cache."""

    def __init__(
        self,
        loader: Callable[[], Awaitable[PlatformConfigSnapshot]],
        *,
        cache_ttl_seconds: float = DEFAULT_HEARTBEAT_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._loader = loader
        self._cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock
        self._lock = asyncio.Lock()
        self._cached_value: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS
        self._expires_at: float = float("-inf")

    async def get(self) -> float:
        if self._clock() < self._expires_at:
            return self._cached_value
        async with self._lock:
            if self._clock() < self._expires_at:
                return self._cached_value
            try:
                snapshot = await self._loader()
                value = float(snapshot.conversation_runtime.sse_heartbeat_interval_seconds)
                if value > 0:
                    self._cached_value = value
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to load SSE heartbeat interval from platform config; "
                    "keeping cached value %.1fs exception_type=%s",
                    self._cached_value,
                    type(exc).__name__,
                )
            self._expires_at = self._clock() + self._cache_ttl_seconds
            return self._cached_value


async def resolve_heartbeat_interval(request: Request) -> float:
    provider = getattr(request.app.state, "heartbeat_provider", None)
    if provider is not None:
        return float(await provider.get())
    runtime = getattr(request.app.state, "runtime", None)
    platform_config_provider = getattr(runtime, "platform_config_provider", None)
    if platform_config_provider is not None:
        snapshot = await platform_config_provider.get()
        return float(snapshot.conversation_runtime.sse_heartbeat_interval_seconds)
    return DEFAULT_HEARTBEAT_INTERVAL_SECONDS


def resolve_turn_stream_manager(request: Request) -> TurnStreamManager:
    manager = getattr(request.app.state, "turn_stream_manager", None)
    if manager is None:
        manager = getattr(getattr(request.app.state, "runtime", None), "turn_stream_manager", None)
    if manager is None and getattr(request.app.state, "workbench_service", None) is not None:
        manager = TurnStreamManager(InMemoryRunEventStreamStore())
        request.app.state.turn_stream_manager = manager
    if manager is None:
        raise HTTPException(503, "turn_stream_manager_not_ready")
    return cast(TurnStreamManager, manager)


async def _direct_replay_events(session: TurnSession, request_id: str) -> AsyncIterator[str]:
    """Stream persisted DB replay directly to the caller when Redis stream has expired."""
    observed_run_state: str | None = None
    try:
        async with aclosing(session.stream()) as runtime_events:
            async for event in runtime_events:
                event_run_state = terminal_run_state_for_event(event, session=session)
                if event_run_state is not None:
                    observed_run_state = event_run_state
                event_duration_ms: int | None = None
                event_timing: RunTimingSummary | None = None
                event_approximate = False
                if isinstance(event, (ExecutionError, AskRequested)):
                    event_duration_ms, event_timing, event_approximate = extract_session_timing(
                        session
                    )
                yield encode_sse_event(
                    event,
                    run_id=session.run_id,
                    request_id=request_id,
                    conversation_id=session.conversation_id,
                    duration_ms=event_duration_ms,
                    timing=event_timing,
                    approximate=event_approximate,
                )
    except Exception as exc:  # noqa: BLE001
        duration_ms, timing, approximate = extract_session_timing(session)
        yield safe_stream_error(
            exc,
            run_id=session.run_id,
            request_id=request_id,
            conversation_id=session.conversation_id,
            duration_ms=duration_ms,
            timing=timing,
            approximate=approximate,
        )
        yield encode_stream_end(
            run_id=session.run_id,
            request_id=request_id,
            conversation_id=session.conversation_id,
            run_state="failed",
            duration_ms=duration_ms,
            timing=timing,
            approximate=approximate,
        )
    else:
        duration_ms, timing, approximate = extract_session_timing(session)
        session_state = extract_session_run_state(session)
        done_run_state = observed_run_state or (
            session_state if session_state in TERMINAL_RUN_STATES else None
        )
        yield encode_stream_end(
            run_id=session.run_id,
            request_id=request_id,
            conversation_id=session.conversation_id,
            run_state=done_run_state,
            duration_ms=duration_ms,
            timing=timing,
            approximate=approximate,
        )


async def stream_response(
    session: TurnSession,
    request_id: str,
    *,
    stream_manager: TurnStreamManager,
    headers: Mapping[str, str] | None = None,
    title_handle: TurnTitleHandle | None = None,
    release_title_handle: Callable[[TurnTitleHandle], None] | None = None,
    reset_existing: bool = False,
    can_reset: Callable[[], Awaitable[bool]] | None = None,
    check_run_state: Callable[[], Awaitable[str | None]] | None = None,
    heartbeat_interval_seconds: float | None = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
) -> StreamingResponse:
    if heartbeat_interval_seconds is not None and heartbeat_interval_seconds <= 0:
        raise ValueError("heartbeat_interval_seconds must be positive.")

    stream_manager.check_subscriber_capacity(session.run_id)
    published = await stream_manager.publish(
        session,
        request_id,
        title_handle=title_handle,
        release_title_handle=release_title_handle,
        reset_existing=reset_existing,
        can_reset=can_reset,
    )
    if published.direct_replay:
        return StreamingResponse(
            _direct_replay_events(session, request_id),
            media_type="text/event-stream",
            headers=headers if headers is not None else DEFAULT_SSE_HEADERS,
        )
    initial_run_state = (
        extract_session_run_state(session) if published.producer_task is None else None
    )
    return StreamingResponse(
        stream_manager.subscribe(
            run_id=session.run_id,
            request_id=request_id,
            conversation_id=session.conversation_id,
            after_id=DEFAULT_STREAM_CURSOR,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            initial_run_state=initial_run_state,
            check_run_state=check_run_state,
            producer_task=published.producer_task,
        ),
        media_type="text/event-stream",
        headers=headers if headers is not None else DEFAULT_SSE_HEADERS,
    )


def resume_stream_response(
    *,
    stream_manager: TurnStreamManager,
    run_id: str,
    request_id: str,
    conversation_id: str,
    after_id: str = DEFAULT_STREAM_CURSOR,
    initial_run_state: str | None = None,
    check_run_state: Callable[[], Awaitable[str | None]] | None = None,
    headers: Mapping[str, str] | None = None,
    heartbeat_interval_seconds: float | None = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
) -> StreamingResponse:
    if heartbeat_interval_seconds is not None and heartbeat_interval_seconds <= 0:
        raise ValueError("heartbeat_interval_seconds must be positive.")
    cursor = normalize_stream_cursor(after_id)
    stream_manager.check_subscriber_capacity(run_id)
    return StreamingResponse(
        stream_manager.subscribe(
            run_id=run_id,
            request_id=request_id,
            conversation_id=conversation_id,
            after_id=cursor,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            initial_run_state=initial_run_state,
            check_run_state=check_run_state,
            producer_task=stream_manager.active_producer(run_id),
        ),
        media_type="text/event-stream",
        headers=headers if headers is not None else DEFAULT_SSE_HEADERS,
    )


def safe_stream_error(
    exc: Exception,
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
) -> str:
    event_name, data = safe_stream_error_parts(
        exc,
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        duration_ms=duration_ms,
        timing=timing,
        approximate=approximate,
    )
    return format_sse_frame(event_name, data)


__all__ = [
    "DEFAULT_HEARTBEAT_CACHE_TTL_SECONDS",
    "DEFAULT_HEARTBEAT_INTERVAL_SECONDS",
    "DEFAULT_SSE_HEADERS",
    "PlatformHeartbeatProvider",
    "SSE_KEEPALIVE_FRAME",
    "resolve_heartbeat_interval",
    "resolve_turn_stream_manager",
    "resume_stream_response",
    "safe_stream_error",
    "stream_response",
]
