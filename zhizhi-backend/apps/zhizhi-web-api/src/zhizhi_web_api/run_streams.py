"""Decoupled background turn execution and resumable Redis Stream SSE relay."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager, suppress
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from gewu_agent_runtime import AgentRun, RunTimingSummary, TurnSession
from gewu_agent_runtime.engine import AskRequested, AssistantFinal, ExecutionError
from gewu_agent_runtime.runtime import AskNotPendingError, ConcurrentRunError, SafeExecutionError
from gewu_core.errors import ApplicationError, ApplicationErrorKind
from gewu_core.ids import new_id
from zhizhi.service import resolve_run_duration_ms
from zhizhi.title_generation import TurnTitleHandle
from zhizhi_web_api.sse import (
    SSE_KEEPALIVE_FRAME,
    encode_resync_required,
    encode_stream_end,
    encode_stream_error,
    format_sse_frame,
    serialize_sse_event,
    serialize_stream_end,
    serialize_stream_error,
    serialize_title_updated,
)

logger = logging.getLogger(__name__)

DEFAULT_STREAM_CURSOR = "0-0"
DEFAULT_STREAM_MAXLEN = 10_000
DEFAULT_ACTIVE_STREAM_TTL_SECONDS = 3600
DEFAULT_OWNER_TTL_SECONDS = 300
DEFAULT_OWNER_RENEW_INTERVAL_SECONDS = 30.0
DEFAULT_COMPLETED_STREAM_TTL_SECONDS = 900
DEFAULT_STREAM_POLL_INTERVAL_SECONDS = 0.1
DEFAULT_STREAM_READ_BATCH_SIZE = 100
DEFAULT_RESET_GRACE_SECONDS = 1.0
DEFAULT_TERMINAL_GRACE_SECONDS = 0.25
DEFAULT_MAX_CONCURRENT_SUBSCRIBERS = 256
DEFAULT_MAX_SUBSCRIBERS_PER_RUN = 16
ACTIVE_RUN_STATES = frozenset({"pending", "running"})
TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled", "waiting_input"})

_STREAM_ID_PATTERN = re.compile(r"^(0|[1-9][0-9]{0,18})-(0|[1-9][0-9]{0,18})$")

_CLAIM_STREAM_SCRIPT = """-- zhizhi-run-stream-claim
if redis.call('EXISTS', KEYS[2]) == 1 then
    return 0
end
if ARGV[3] == '1' then
    redis.call('DEL', KEYS[1])
elseif redis.call('EXISTS', KEYS[1]) == 1 then
    return 0
end
redis.call('SET', KEYS[2], ARGV[1], 'EX', tonumber(ARGV[2]))
return 1
"""

_RENEW_OWNER_SCRIPT = """-- zhizhi-run-stream-renew-owner
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return 1
"""

_APPEND_STREAM_SCRIPT = """-- zhizhi-run-stream-append
if ARGV[1] ~= '' then
    if redis.call('GET', KEYS[2]) ~= ARGV[1] then
        return false
    end
    if tonumber(ARGV[8]) > 0 then
        redis.call('EXPIRE', KEYS[2], tonumber(ARGV[8]))
    end
end
local id = redis.call(
    'XADD', KEYS[1], 'MAXLEN', '~', tonumber(ARGV[2]), '*',
    'seq', ARGV[3], 'event', ARGV[4], 'data', ARGV[5], 'terminal', ARGV[6]
)
if tonumber(ARGV[7]) > 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[7]))
end
return id
"""

_RELEASE_STREAM_SCRIPT = """-- zhizhi-run-stream-release
if redis.call('GET', KEYS[2]) ~= ARGV[1] then
    return 0
end
if ARGV[2] ~= '' then
    local ttl = tonumber(ARGV[2])
    if ttl <= 0 then
        redis.call('DEL', KEYS[1])
    elseif redis.call('EXISTS', KEYS[1]) == 1 then
        redis.call('EXPIRE', KEYS[1], ttl)
    end
end
redis.call('DEL', KEYS[2])
return 1
"""


def normalize_stream_cursor(raw: str | None) -> str:
    """Validate and normalize an external SSE resume cursor to '<ms>-<seq>'."""
    value = (raw or "").strip()
    if not value or value == "0":
        return DEFAULT_STREAM_CURSOR
    if _STREAM_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"Invalid stream cursor: {value!r}")
    return value


def parse_stream_id(stream_id: str) -> tuple[int, int]:
    normalized = normalize_stream_cursor(stream_id)
    ms_text, seq_text = normalized.split("-", 1)
    return int(ms_text), int(seq_text)


def extract_session_run_state(session: TurnSession) -> str | None:
    run = getattr(session, "run", None)
    status = getattr(run, "status", None)
    if status is None:
        return None
    return str(getattr(status, "value", status))


def extract_session_timing(
    session: TurnSession,
) -> tuple[int | None, RunTimingSummary | None, bool]:
    timing = getattr(session, "timing_summary", None)
    if isinstance(timing, RunTimingSummary):
        return timing.duration_ms, timing, False
    if getattr(session, "replayed", False):
        run = getattr(session, "run", None)
        if isinstance(run, AgentRun):
            duration_ms, approximate = resolve_run_duration_ms(run)
            return duration_ms, run.timing_summary, approximate
    return None, None, False


def terminal_run_state_for_event(event: Any, *, session: TurnSession | None = None) -> str | None:
    if isinstance(event, AskRequested):
        return "waiting_input"
    if isinstance(event, AssistantFinal):
        return "completed"
    if isinstance(event, ExecutionError):
        if event.code == "cancelled":
            return "cancelled"
        if (
            session is not None
            and bool(event.code)
            and not getattr(session, "replayed", False)
            and extract_session_run_state(session) == "waiting_input"
            and getattr(session, "timing_summary", None) is None
        ):
            return "waiting_input"
        return "failed"
    return None


class RunStreamEntry(BaseModel):
    """One persisted SSE frame stored in a run event stream."""

    model_config = ConfigDict(frozen=True)

    entry_id: str
    seq: int = Field(ge=1)
    event: str
    data: str
    terminal: bool = False


class PublishedTurnStream(BaseModel):
    """Outcome of publishing a turn session into the stream relay."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    producer_task: asyncio.Task[None] | None = None
    direct_replay: bool = False


class RunEventStreamStore(Protocol):
    """Append-only resumable event stream storage keyed by run_id with fenced ownership."""

    async def claim(
        self,
        run_id: str,
        producer_token: str,
        *,
        reset_existing: bool = False,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool: ...

    async def renew_owner(
        self,
        run_id: str,
        producer_token: str,
        *,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool: ...

    async def release(
        self,
        run_id: str,
        producer_token: str,
        *,
        completed_ttl_seconds: int | None = None,
    ) -> bool: ...

    async def has_owner(self, run_id: str) -> bool: ...

    async def append(
        self,
        run_id: str,
        *,
        event: str,
        data: str,
        seq: int,
        terminal: bool = False,
        producer_token: str = "",
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> str | None: ...

    async def read_after(
        self,
        run_id: str,
        after_id: str,
        *,
        count: int = DEFAULT_STREAM_READ_BATCH_SIZE,
    ) -> tuple[RunStreamEntry, ...]: ...

    async def earliest(self, run_id: str) -> RunStreamEntry | None: ...

    async def latest(self, run_id: str) -> RunStreamEntry | None: ...

    async def expire(self, run_id: str, ttl_seconds: int) -> None: ...


class RedisRunEventStreamStore:
    """Non-blocking Redis Stream store compatible with Standalone, Sentinel, and Cluster."""

    def __init__(
        self,
        client: Any,
        *,
        key_prefix: str,
        maxlen: int = DEFAULT_STREAM_MAXLEN,
        active_ttl_seconds: int = DEFAULT_ACTIVE_STREAM_TTL_SECONDS,
    ) -> None:
        self._client = client
        self._key_prefix = key_prefix
        self._maxlen = maxlen
        self._active_ttl_seconds = active_ttl_seconds

    def stream_key(self, run_id: str) -> str:
        return f"{self._key_prefix}:run:{{{run_id}}}:events"

    def owner_key(self, run_id: str) -> str:
        return f"{self._key_prefix}:run:{{{run_id}}}:owner"

    async def claim(
        self,
        run_id: str,
        producer_token: str,
        *,
        reset_existing: bool = False,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool:
        result = await self._client.eval(
            _CLAIM_STREAM_SCRIPT,
            2,
            self.stream_key(run_id),
            self.owner_key(run_id),
            producer_token,
            max(int(owner_ttl_seconds), 1),
            "1" if reset_existing else "0",
        )
        return _int_value(result) == 1

    async def renew_owner(
        self,
        run_id: str,
        producer_token: str,
        *,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool:
        result = await self._client.eval(
            _RENEW_OWNER_SCRIPT,
            1,
            self.owner_key(run_id),
            producer_token,
            max(int(owner_ttl_seconds), 1),
        )
        return _int_value(result) == 1

    async def release(
        self,
        run_id: str,
        producer_token: str,
        *,
        completed_ttl_seconds: int | None = None,
    ) -> bool:
        result = await self._client.eval(
            _RELEASE_STREAM_SCRIPT,
            2,
            self.stream_key(run_id),
            self.owner_key(run_id),
            producer_token,
            "" if completed_ttl_seconds is None else str(int(completed_ttl_seconds)),
        )
        return _int_value(result) == 1

    async def has_owner(self, run_id: str) -> bool:
        exists_fn = getattr(self._client, "exists", None)
        if not callable(exists_fn):
            return False
        result = await exists_fn(self.owner_key(run_id))
        return _int_value(result) > 0

    async def append(
        self,
        run_id: str,
        *,
        event: str,
        data: str,
        seq: int,
        terminal: bool = False,
        producer_token: str = "",
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> str | None:
        raw_id = await self._client.eval(
            _APPEND_STREAM_SCRIPT,
            2,
            self.stream_key(run_id),
            self.owner_key(run_id),
            producer_token,
            self._maxlen,
            str(seq),
            event,
            data,
            "1" if terminal else "0",
            self._active_ttl_seconds,
            max(int(owner_ttl_seconds), 0),
        )
        if raw_id is None or raw_id is False:
            return None
        return _decode_text(raw_id)

    async def read_after(
        self,
        run_id: str,
        after_id: str,
        *,
        count: int = DEFAULT_STREAM_READ_BATCH_SIZE,
    ) -> tuple[RunStreamEntry, ...]:
        key = self.stream_key(run_id)
        raw = await self._client.xread({key: after_id}, count=count)
        return tuple(_parse_entry(entry_id, fields) for entry_id, fields in _iter_xread_items(raw))

    async def earliest(self, run_id: str) -> RunStreamEntry | None:
        key = self.stream_key(run_id)
        raw = await self._client.xrange(key, min="-", max="+", count=1)
        if not raw:
            return None
        entry_id, fields = raw[0]
        return _parse_entry(entry_id, fields)

    async def latest(self, run_id: str) -> RunStreamEntry | None:
        key = self.stream_key(run_id)
        raw = await self._client.xrevrange(key, max="+", min="-", count=1)
        if not raw:
            return None
        entry_id, fields = raw[0]
        return _parse_entry(entry_id, fields)

    async def expire(self, run_id: str, ttl_seconds: int) -> None:
        key = self.stream_key(run_id)
        if ttl_seconds <= 0:
            await self._client.delete(key)
        else:
            await self._client.expire(key, ttl_seconds)


class InMemoryRunEventStreamStore:
    """In-process run event stream store with Redis Stream ID, fencing, maxlen, and TTL."""

    def __init__(
        self,
        *,
        maxlen: int = DEFAULT_STREAM_MAXLEN,
        clock: Callable[[], float] = time.monotonic,
        wall_clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._maxlen = maxlen
        self._clock = clock
        self._wall_clock_ms = wall_clock_ms or (lambda: max(int(time.time() * 1000), 1))
        self._entries: dict[str, list[RunStreamEntry]] = {}
        self._expires_at: dict[str, float] = {}
        self._last_id: dict[str, tuple[int, int]] = {}
        self._owners: dict[str, tuple[str, float]] = {}

    def _evict_expired_owner(self, run_id: str) -> None:
        owner = self._owners.get(run_id)
        if owner is not None and self._clock() >= owner[1]:
            self._owners.pop(run_id, None)

    def _evict_if_expired(self, run_id: str) -> None:
        expires_at = self._expires_at.get(run_id)
        if expires_at is not None and self._clock() >= expires_at:
            self._entries.pop(run_id, None)
            self._expires_at.pop(run_id, None)
            self._last_id.pop(run_id, None)

    def _sweep_expired(self) -> None:
        now = self._clock()
        expired_streams = [rid for rid, exp in self._expires_at.items() if now >= exp]
        for rid in expired_streams:
            self._entries.pop(rid, None)
            self._expires_at.pop(rid, None)
            self._last_id.pop(rid, None)
        expired_owners = [rid for rid, (_, exp) in self._owners.items() if now >= exp]
        for rid in expired_owners:
            self._owners.pop(rid, None)

    async def claim(
        self,
        run_id: str,
        producer_token: str,
        *,
        reset_existing: bool = False,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool:
        self._sweep_expired()
        self._evict_expired_owner(run_id)
        if run_id in self._owners:
            return False
        if reset_existing:
            self._entries.pop(run_id, None)
            self._expires_at.pop(run_id, None)
            self._last_id.pop(run_id, None)
        elif run_id in self._entries:
            return False
        self._owners[run_id] = (producer_token, self._clock() + max(int(owner_ttl_seconds), 1))
        return True

    async def renew_owner(
        self,
        run_id: str,
        producer_token: str,
        *,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> bool:
        self._evict_expired_owner(run_id)
        owner = self._owners.get(run_id)
        if owner is None or owner[0] != producer_token:
            return False
        self._owners[run_id] = (producer_token, self._clock() + max(int(owner_ttl_seconds), 1))
        return True

    async def release(
        self,
        run_id: str,
        producer_token: str,
        *,
        completed_ttl_seconds: int | None = None,
    ) -> bool:
        self._evict_expired_owner(run_id)
        owner = self._owners.get(run_id)
        if owner is None or owner[0] != producer_token:
            return False
        if completed_ttl_seconds is not None:
            await self.expire(run_id, completed_ttl_seconds)
        self._owners.pop(run_id, None)
        return True

    async def has_owner(self, run_id: str) -> bool:
        self._evict_expired_owner(run_id)
        return run_id in self._owners

    async def append(
        self,
        run_id: str,
        *,
        event: str,
        data: str,
        seq: int,
        terminal: bool = False,
        producer_token: str = "",
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
    ) -> str | None:
        self._evict_if_expired(run_id)
        self._evict_expired_owner(run_id)
        if producer_token:
            owner = self._owners.get(run_id)
            if owner is None or owner[0] != producer_token:
                return None
            if owner_ttl_seconds > 0:
                self._owners[run_id] = (
                    producer_token,
                    self._clock() + int(owner_ttl_seconds),
                )
        now_ms = max(int(self._wall_clock_ms()), 1)
        prev_ms, prev_subseq = self._last_id.get(run_id, (0, 0))
        if now_ms > prev_ms:
            entry_ms, entry_subseq = now_ms, 0
        else:
            entry_ms, entry_subseq = prev_ms, prev_subseq + 1
        self._last_id[run_id] = (entry_ms, entry_subseq)
        entry_id = f"{entry_ms}-{entry_subseq}"
        entry = RunStreamEntry(
            entry_id=entry_id,
            seq=seq,
            event=event,
            data=data,
            terminal=terminal,
        )
        bucket = self._entries.setdefault(run_id, [])
        bucket.append(entry)
        if len(bucket) > self._maxlen:
            del bucket[: len(bucket) - self._maxlen]
        return entry_id

    async def read_after(
        self,
        run_id: str,
        after_id: str,
        *,
        count: int = DEFAULT_STREAM_READ_BATCH_SIZE,
    ) -> tuple[RunStreamEntry, ...]:
        self._evict_if_expired(run_id)
        bucket = self._entries.get(run_id)
        if not bucket:
            return ()
        cursor = parse_stream_id(after_id)
        result: list[RunStreamEntry] = []
        for entry in bucket:
            if parse_stream_id(entry.entry_id) > cursor:
                result.append(entry)
                if len(result) >= count:
                    break
        return tuple(result)

    async def earliest(self, run_id: str) -> RunStreamEntry | None:
        self._evict_if_expired(run_id)
        bucket = self._entries.get(run_id)
        return bucket[0] if bucket else None

    async def latest(self, run_id: str) -> RunStreamEntry | None:
        self._evict_if_expired(run_id)
        bucket = self._entries.get(run_id)
        return bucket[-1] if bucket else None

    async def expire(self, run_id: str, ttl_seconds: int) -> None:
        self._sweep_expired()
        if ttl_seconds <= 0:
            self._entries.pop(run_id, None)
            self._expires_at.pop(run_id, None)
            self._last_id.pop(run_id, None)
        elif run_id in self._entries:
            self._expires_at[run_id] = self._clock() + ttl_seconds


def safe_stream_error_parts(
    exc: Exception,
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
) -> tuple[str, str]:
    code, message = (
        (exc.code, exc.message)
        if isinstance(exc, SafeExecutionError)
        else ("agent_unavailable", "Agent execution is temporarily unavailable.")
    )
    logger.error(
        "Agent stream failed exception_type=%s run_id=%s request_id=%s conversation_id=%s",
        type(exc).__name__,
        run_id,
        request_id,
        conversation_id,
    )
    return serialize_stream_error(
        code=code,
        message=message,
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        duration_ms=duration_ms,
        timing=timing,
        approximate=approximate,
    )


class TurnStreamManager:
    """Run agent turns in detached background tasks and relay SSE frames through a stream store."""

    def __init__(
        self,
        store: RunEventStreamStore,
        *,
        completed_ttl_seconds: int = DEFAULT_COMPLETED_STREAM_TTL_SECONDS,
        owner_ttl_seconds: int = DEFAULT_OWNER_TTL_SECONDS,
        owner_renew_interval_seconds: float | None = None,
        poll_interval_seconds: float = DEFAULT_STREAM_POLL_INTERVAL_SECONDS,
        read_batch_size: int = DEFAULT_STREAM_READ_BATCH_SIZE,
        reset_grace_seconds: float = DEFAULT_RESET_GRACE_SECONDS,
        terminal_grace_seconds: float = DEFAULT_TERMINAL_GRACE_SECONDS,
        title_wait_seconds: float = 2.0,
        max_concurrent_subscribers: int = DEFAULT_MAX_CONCURRENT_SUBSCRIBERS,
        max_subscribers_per_run: int = DEFAULT_MAX_SUBSCRIBERS_PER_RUN,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._completed_ttl_seconds = completed_ttl_seconds
        self._owner_ttl_seconds = max(int(owner_ttl_seconds), 1)
        default_renew = min(DEFAULT_OWNER_RENEW_INTERVAL_SECONDS, self._owner_ttl_seconds / 3)
        self._owner_renew_interval_seconds = (
            max(0.01, owner_renew_interval_seconds)
            if owner_renew_interval_seconds is not None
            else max(0.5, default_renew)
        )
        self._poll_interval_seconds = poll_interval_seconds
        self._read_batch_size = read_batch_size
        self._reset_grace_seconds = max(0.0, reset_grace_seconds)
        self._terminal_grace_seconds = max(0.0, terminal_grace_seconds)
        self._title_wait_seconds = max(0.0, title_wait_seconds)
        self._max_concurrent_subscribers = max(1, max_concurrent_subscribers)
        self._max_subscribers_per_run = max(1, max_subscribers_per_run)
        self._clock = clock
        self._producers: dict[str, asyncio.Task[None]] = {}
        self._waiters: dict[str, set[asyncio.Event]] = {}
        self._publish_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._active_subscribers = 0
        self._subscribers_per_run: dict[str, int] = {}
        self._closing = False

    @property
    def store(self) -> RunEventStreamStore:
        return self._store

    def reopen(self) -> None:
        self._closing = False

    def active_producer(self, run_id: str) -> asyncio.Task[None] | None:
        task = self._producers.get(run_id)
        return task if task is not None and not task.done() else None

    def has_active_producer(self, run_id: str) -> bool:
        return self.active_producer(run_id) is not None

    def check_subscriber_capacity(self, run_id: str | None = None) -> None:
        if self._closing:
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE,
                "Service is shutting down.",
            )
        if self._active_subscribers >= self._max_concurrent_subscribers:
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE,
                "Too many concurrent stream subscriptions.",
            )
        if (
            run_id is not None
            and self._subscribers_per_run.get(run_id, 0) >= self._max_subscribers_per_run
        ):
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE,
                "Too many concurrent subscriptions for this run.",
            )

    @asynccontextmanager
    async def _run_publish_lock(self, run_id: str) -> AsyncIterator[None]:
        lock, refcount = self._publish_locks.get(run_id, (asyncio.Lock(), 0))
        self._publish_locks[run_id] = (lock, refcount + 1)
        try:
            async with lock:
                yield
        finally:
            current_lock, remaining = self._publish_locks[run_id]
            if remaining <= 1:
                self._publish_locks.pop(run_id, None)
            else:
                self._publish_locks[run_id] = (current_lock, remaining - 1)

    async def publish(
        self,
        session: TurnSession,
        request_id: str,
        *,
        title_handle: TurnTitleHandle | None = None,
        release_title_handle: Callable[[TurnTitleHandle], None] | None = None,
        reset_existing: bool = False,
        can_reset: Callable[[], Awaitable[bool]] | None = None,
    ) -> PublishedTurnStream:
        def _release_unused_title() -> None:
            if (
                title_handle is not None
                and release_title_handle is not None
                and not title_handle.is_pending()
            ):
                release_title_handle(title_handle)

        if self._closing:
            _release_unused_title()
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE,
                "Service is shutting down.",
            )
        run_id = session.run_id
        is_replayed = bool(getattr(session, "replayed", False))
        run_state = extract_session_run_state(session)

        try:
            async with self._run_publish_lock(run_id):
                if self._closing:
                    raise ApplicationError(
                        ApplicationErrorKind.UNAVAILABLE,
                        "Service is shutting down.",
                    )
                producer_token = new_id()

                if reset_existing:
                    claimed = await self._claim_with_reset_grace(
                        run_id,
                        producer_token,
                        can_reset=can_reset,
                    )
                    if not claimed:
                        raise ConcurrentRunError("A turn is already running.")
                elif is_replayed:
                    existing = self.active_producer(run_id)
                    if existing is not None:
                        _release_unused_title()
                        return PublishedTurnStream(producer_task=existing)
                    if run_state in ACTIVE_RUN_STATES:
                        _release_unused_title()
                        return PublishedTurnStream(producer_task=None, direct_replay=False)
                    earliest = await self._store.earliest(run_id)
                    latest = await self._store.latest(run_id) if earliest is not None else None
                    if (
                        earliest is not None
                        and earliest.seq == 1
                        and latest is not None
                        and latest.terminal
                    ):
                        _release_unused_title()
                        return PublishedTurnStream(producer_task=None, direct_replay=False)
                    _release_unused_title()
                    return PublishedTurnStream(producer_task=None, direct_replay=True)
                else:
                    existing = self.active_producer(run_id)
                    if existing is not None:
                        _release_unused_title()
                        return PublishedTurnStream(producer_task=existing)
                    claimed = await self._store.claim(
                        run_id,
                        producer_token,
                        reset_existing=False,
                        owner_ttl_seconds=self._owner_ttl_seconds,
                    )
                    if not claimed:
                        _release_unused_title()
                        return PublishedTurnStream(producer_task=None, direct_replay=False)

                task = asyncio.create_task(
                    self._produce(
                        session,
                        request_id,
                        producer_token=producer_token,
                        title_handle=title_handle,
                        release_title_handle=release_title_handle,
                    ),
                    name=f"turn-stream-{run_id}",
                )
                self._producers[run_id] = task

                def _on_done(finished: asyncio.Task[None]) -> None:
                    self._cleanup_producer(run_id, finished)

                task.add_done_callback(_on_done)
                return PublishedTurnStream(producer_task=task)
        except BaseException:
            _release_unused_title()
            raise

    async def _claim_with_reset_grace(
        self,
        run_id: str,
        producer_token: str,
        *,
        can_reset: Callable[[], Awaitable[bool]] | None = None,
    ) -> bool:
        waited = False
        existing = self.active_producer(run_id)
        if existing is not None:
            waited = True
            try:
                await asyncio.wait_for(
                    asyncio.shield(existing),
                    timeout=self._reset_grace_seconds,
                )
            except TimeoutError:
                return False
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling() > 0:
                    raise
            except Exception:  # noqa: BLE001
                pass

        deadline = self._clock() + self._reset_grace_seconds
        while True:
            if waited and can_reset is not None and not await can_reset():
                raise AskNotPendingError("No resumable ask_user request.")
            if await self._store.claim(
                run_id,
                producer_token,
                reset_existing=True,
                owner_ttl_seconds=self._owner_ttl_seconds,
            ):
                return True
            remaining = deadline - self._clock()
            if remaining <= 0:
                return False
            waited = True
            await asyncio.sleep(min(0.02, remaining))

    async def subscribe(
        self,
        *,
        run_id: str,
        request_id: str,
        conversation_id: str,
        after_id: str = DEFAULT_STREAM_CURSOR,
        heartbeat_interval_seconds: float | None = 15.0,
        initial_run_state: str | None = None,
        check_run_state: Callable[[], Awaitable[str | None]] | None = None,
        producer_task: asyncio.Task[None] | None = None,
    ) -> AsyncIterator[str]:
        if heartbeat_interval_seconds is not None and heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive.")
        cursor = normalize_stream_cursor(after_id)

        if (
            self._closing
            or self._active_subscribers >= self._max_concurrent_subscribers
            or self._subscribers_per_run.get(run_id, 0) >= self._max_subscribers_per_run
        ):
            yield encode_stream_error(
                code="agent_unavailable",
                message=(
                    "Service is shutting down."
                    if self._closing
                    else "Too many concurrent stream subscriptions."
                ),
                run_id=run_id,
                request_id=request_id,
                conversation_id=conversation_id,
            )
            yield encode_stream_end(
                run_id=run_id,
                request_id=request_id,
                conversation_id=conversation_id,
            )
            return

        waiter = asyncio.Event()
        waiters = self._waiters.setdefault(run_id, set())
        waiters.add(waiter)
        self._active_subscribers += 1
        self._subscribers_per_run[run_id] = self._subscribers_per_run.get(run_id, 0) + 1
        try:
            try:
                first = await self._store.earliest(run_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to inspect run stream head run_id=%s exception_type=%s",
                    run_id,
                    type(exc).__name__,
                )
                for frame in _resync_frames(
                    run_id=run_id,
                    request_id=request_id,
                    conversation_id=conversation_id,
                    run_state=initial_run_state or "running",
                    reason="stream_interrupted",
                ):
                    yield frame
                return

            if first is not None and _is_cursor_trimmed(cursor, first):
                for frame in _resync_frames(
                    run_id=run_id,
                    request_id=request_id,
                    conversation_id=conversation_id,
                    run_state=initial_run_state or "running",
                    reason="stream_trimmed",
                ):
                    yield frame
                return

            local_producer_alive_initially = producer_task is not None and not producer_task.done()
            observed_terminal_state: str | None = (
                initial_run_state
                if not local_producer_alive_initially
                and initial_run_state is not None
                and initial_run_state in TERMINAL_RUN_STATES
                else None
            )
            terminal_grace_deadline: float | None = (
                self._clock() + self._terminal_grace_seconds
                if observed_terminal_state is not None
                else None
            )
            owner_grace_deadline: float | None = (
                self._clock() + self._title_wait_seconds + self._terminal_grace_seconds + 0.5
                if observed_terminal_state is not None
                else None
            )
            last_activity = self._clock()
            last_state_check = last_activity
            state_check_interval = (
                min(heartbeat_interval_seconds, 15.0)
                if heartbeat_interval_seconds is not None
                else 15.0
            )
            seen_any_entry = first is not None
            checked_initial_trim = False
            last_seen_seq: int | None = 0 if cursor == DEFAULT_STREAM_CURSOR else None

            while True:
                waiter.clear()
                try:
                    entries = await self._store.read_after(
                        run_id,
                        cursor,
                        count=self._read_batch_size,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Failed to read run stream entries run_id=%s exception_type=%s",
                        run_id,
                        type(exc).__name__,
                    )
                    for frame in _resync_frames(
                        run_id=run_id,
                        request_id=request_id,
                        conversation_id=conversation_id,
                        run_state=observed_terminal_state or initial_run_state or "running",
                        reason="stream_interrupted",
                    ):
                        yield frame
                    return

                if entries:
                    if not checked_initial_trim:
                        checked_initial_trim = True
                        if entries[0].seq > 1 or cursor != DEFAULT_STREAM_CURSOR:
                            try:
                                head = await self._store.earliest(run_id)
                            except Exception:  # noqa: BLE001
                                head = entries[0]
                            if head is not None and _is_cursor_trimmed(cursor, head):
                                for frame in _resync_frames(
                                    run_id=run_id,
                                    request_id=request_id,
                                    conversation_id=conversation_id,
                                    run_state=(
                                        observed_terminal_state or initial_run_state or "running"
                                    ),
                                    reason="stream_trimmed",
                                ):
                                    yield frame
                                return
                    seen_any_entry = True
                    for entry in entries:
                        if last_seen_seq is not None and entry.seq != last_seen_seq + 1:
                            for frame in _resync_frames(
                                run_id=run_id,
                                request_id=request_id,
                                conversation_id=conversation_id,
                                run_state=(
                                    observed_terminal_state or initial_run_state or "running"
                                ),
                                reason="stream_trimmed",
                            ):
                                yield frame
                            return
                        last_seen_seq = entry.seq
                        cursor = entry.entry_id
                        yield format_sse_frame(entry.event, entry.data, event_id=entry.entry_id)
                        last_activity = self._clock()
                        if entry.terminal:
                            return
                    if len(entries) >= self._read_batch_size or waiter.is_set():
                        continue
                else:
                    if self._closing:
                        return

                    if observed_terminal_state is not None:
                        try:
                            last_entry = await self._store.latest(run_id)
                        except Exception:  # noqa: BLE001
                            last_entry = None
                        if (
                            last_entry is not None
                            and last_entry.terminal
                            and parse_stream_id(cursor) >= parse_stream_id(last_entry.entry_id)
                        ):
                            yield encode_stream_end(
                                run_id=run_id,
                                request_id=request_id,
                                conversation_id=conversation_id,
                            )
                            return
                        if terminal_grace_deadline is not None:
                            remaining_grace = terminal_grace_deadline - self._clock()
                            if remaining_grace > 0:
                                wait_timeout = min(self._poll_interval_seconds, remaining_grace)
                                try:
                                    await asyncio.wait_for(waiter.wait(), timeout=wait_timeout)
                                except TimeoutError:
                                    pass
                                continue
                        if owner_grace_deadline is not None:
                            remaining_owner_grace = owner_grace_deadline - self._clock()
                            if remaining_owner_grace > 0:
                                try:
                                    still_owned = await self._store.has_owner(run_id)
                                except Exception:  # noqa: BLE001
                                    still_owned = False
                                if still_owned:
                                    wait_timeout = min(
                                        self._poll_interval_seconds,
                                        remaining_owner_grace,
                                    )
                                    try:
                                        await asyncio.wait_for(waiter.wait(), timeout=wait_timeout)
                                    except TimeoutError:
                                        pass
                                    continue
                        if observed_terminal_state == "waiting_input" and check_run_state:
                            refreshed_state = await self._poll_run_state(check_run_state, run_id)
                            if (
                                refreshed_state is not None
                                and refreshed_state not in TERMINAL_RUN_STATES
                            ):
                                observed_terminal_state = None
                                terminal_grace_deadline = None
                                owner_grace_deadline = None
                                continue
                            if refreshed_state in TERMINAL_RUN_STATES:
                                observed_terminal_state = refreshed_state
                        for frame in _resync_frames(
                            run_id=run_id,
                            request_id=request_id,
                            conversation_id=conversation_id,
                            run_state=observed_terminal_state,
                            reason="stream_interrupted" if seen_any_entry else "stream_expired",
                        ):
                            yield frame
                        return

                    if producer_task is not None and producer_task.done():
                        try:
                            final_entries = await self._store.read_after(
                                run_id,
                                cursor,
                                count=self._read_batch_size,
                            )
                        except Exception:  # noqa: BLE001
                            final_entries = ()
                        if final_entries:
                            seen_any_entry = True
                            for entry in final_entries:
                                if last_seen_seq is not None and entry.seq != last_seen_seq + 1:
                                    for frame in _resync_frames(
                                        run_id=run_id,
                                        request_id=request_id,
                                        conversation_id=conversation_id,
                                        run_state="failed",
                                        reason="stream_trimmed",
                                    ):
                                        yield frame
                                    return
                                last_seen_seq = entry.seq
                                cursor = entry.entry_id
                                yield format_sse_frame(
                                    entry.event, entry.data, event_id=entry.entry_id
                                )
                                last_activity = self._clock()
                                if entry.terminal:
                                    return
                            continue
                        try:
                            last_entry = await self._store.latest(run_id)
                        except Exception:  # noqa: BLE001
                            last_entry = None
                        if (
                            last_entry is not None
                            and last_entry.terminal
                            and parse_stream_id(cursor) >= parse_stream_id(last_entry.entry_id)
                        ):
                            yield encode_stream_end(
                                run_id=run_id,
                                request_id=request_id,
                                conversation_id=conversation_id,
                            )
                            return
                        final_state = (
                            await self._poll_run_state(check_run_state, run_id)
                            if check_run_state is not None
                            else None
                        )
                        for frame in _resync_frames(
                            run_id=run_id,
                            request_id=request_id,
                            conversation_id=conversation_id,
                            run_state=final_state or "failed",
                            reason="stream_interrupted",
                        ):
                            yield frame
                        return

                    now = self._clock()
                    if (
                        producer_task is None
                        and check_run_state is not None
                        and (now - last_state_check) >= state_check_interval
                    ):
                        last_state_check = now
                        refreshed = await self._poll_run_state(check_run_state, run_id)
                        if refreshed is not None and refreshed in TERMINAL_RUN_STATES:
                            observed_terminal_state = refreshed
                            terminal_grace_deadline = (
                                self._clock() + self._terminal_grace_seconds
                            )
                            owner_grace_deadline = (
                                self._clock()
                                + self._title_wait_seconds
                                + self._terminal_grace_seconds
                                + 0.5
                            )
                            continue
                    if (
                        heartbeat_interval_seconds is not None
                        and (now - last_activity) >= heartbeat_interval_seconds
                    ):
                        yield SSE_KEEPALIVE_FRAME
                        last_activity = self._clock()

                    if waiter.is_set():
                        continue

                local_producer_alive = producer_task is not None and not producer_task.done()
                if local_producer_alive:
                    if heartbeat_interval_seconds is not None:
                        sleep_seconds = max(
                            0.0,
                            heartbeat_interval_seconds - (self._clock() - last_activity),
                        )
                    else:
                        sleep_seconds = 1.0
                else:
                    sleep_seconds = self._poll_interval_seconds
                    if heartbeat_interval_seconds is not None:
                        remaining = heartbeat_interval_seconds - (self._clock() - last_activity)
                        sleep_seconds = max(0.0, min(sleep_seconds, remaining))
                if sleep_seconds > 0:
                    try:
                        await asyncio.wait_for(waiter.wait(), timeout=sleep_seconds)
                    except TimeoutError:
                        pass
        finally:
            self._active_subscribers = max(0, self._active_subscribers - 1)
            per_run = self._subscribers_per_run.get(run_id, 0)
            if per_run <= 1:
                self._subscribers_per_run.pop(run_id, None)
            else:
                self._subscribers_per_run[run_id] = per_run - 1
            waiters.discard(waiter)
            if not waiters:
                self._waiters.pop(run_id, None)

    async def shutdown(self) -> None:
        self._closing = True
        for waiters in list(self._waiters.values()):
            for waiter in list(waiters):
                waiter.set()
        tasks = list(self._producers.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._producers.clear()

    def _cleanup_producer(self, run_id: str, finished: asyncio.Task[None]) -> None:
        if self._producers.get(run_id) is finished:
            self._producers.pop(run_id, None)
        self._signal(run_id)

    def _signal(self, run_id: str) -> None:
        for waiter in list(self._waiters.get(run_id, ())):
            waiter.set()

    @classmethod
    async def _poll_run_state(
        cls,
        check_run_state: Callable[[], Awaitable[str | None]],
        run_id: str,
    ) -> str | None:
        try:
            return await check_run_state()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to refresh run state during SSE stream check run_id=%s exception_type=%s",
                run_id,
                type(exc).__name__,
            )
            return None

    async def _produce(
        self,
        session: TurnSession,
        request_id: str,
        *,
        producer_token: str,
        title_handle: TurnTitleHandle | None = None,
        release_title_handle: Callable[[TurnTitleHandle], None] | None = None,
    ) -> None:
        run_id = session.run_id
        conversation_id = session.conversation_id
        seq = 0
        title_emitted = False
        finished_producing = False
        stream_degraded = False
        ownership_lost = False
        append_lock = asyncio.Lock()

        async def _append_locked(
            inner_event_name: str,
            payload_json: str,
            *,
            terminal: bool = False,
        ) -> None:
            nonlocal seq, stream_degraded, ownership_lost
            if stream_degraded:
                return
            next_seq = seq + 1
            try:
                written_id = await self._store.append(
                    run_id,
                    event=inner_event_name,
                    data=payload_json,
                    seq=next_seq,
                    terminal=terminal,
                    producer_token=producer_token,
                    owner_ttl_seconds=self._owner_ttl_seconds,
                )
            except Exception as exc:  # noqa: BLE001
                stream_degraded = True
                logger.warning(
                    "Run stream write failed; continuing turn execution without stream relay "
                    "run_id=%s seq=%d exception_type=%s",
                    run_id,
                    next_seq,
                    type(exc).__name__,
                )
                self._signal(run_id)
                return
            if written_id is None:
                stream_degraded = True
                ownership_lost = True
                logger.warning(
                    "Run stream ownership lost; stopping stream writes for run_id=%s seq=%d",
                    run_id,
                    next_seq,
                )
                self._signal(run_id)
                return
            seq = next_seq
            self._signal(run_id)

        async def _append(
            inner_event_name: str, payload_json: str, *, terminal: bool = False
        ) -> None:
            async with append_lock:
                await _append_locked(inner_event_name, payload_json, terminal=terminal)

        async def _renew_owner_loop() -> None:
            nonlocal stream_degraded, ownership_lost
            while not finished_producing and not stream_degraded:
                await asyncio.sleep(self._owner_renew_interval_seconds)
                if finished_producing or stream_degraded:
                    return
                try:
                    renewed = await self._store.renew_owner(
                        run_id,
                        producer_token,
                        owner_ttl_seconds=self._owner_ttl_seconds,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Run stream owner renewal failed run_id=%s exception_type=%s",
                        run_id,
                        type(exc).__name__,
                    )
                    continue
                if not renewed:
                    stream_degraded = True
                    ownership_lost = True
                    logger.warning(
                        "Run stream owner renewal lost ownership run_id=%s",
                        run_id,
                    )
                    self._signal(run_id)
                    return

        async def _watch_title() -> None:
            nonlocal title_emitted
            assert title_handle is not None
            await title_handle.ready_event.wait()
            async with append_lock:
                if finished_producing or title_emitted:
                    return
                if title_handle.generated_title:
                    inner_event_name, inner_data = serialize_title_updated(
                        title=title_handle.generated_title,
                        run_id=run_id,
                        request_id=request_id,
                        conversation_id=conversation_id,
                    )
                    await _append_locked(inner_event_name, inner_data)
                title_emitted = True

        owner_renew_task = asyncio.create_task(
            _renew_owner_loop(),
            name=f"turn-owner-renew-{run_id}",
        )
        title_watch_task: asyncio.Task[None] | None = (
            asyncio.create_task(_watch_title(), name=f"turn-title-watch-{run_id}")
            if title_handle is not None
            else None
        )

        async def _stop_helpers(*, cancel_immediately: bool = False) -> None:
            nonlocal finished_producing
            if not cancel_immediately:
                async with append_lock:
                    finished_producing = True
            else:
                finished_producing = True
            for helper in (owner_renew_task, title_watch_task):
                if helper is not None and not helper.done():
                    helper.cancel()
            active = [h for h in (owner_renew_task, title_watch_task) if h is not None]
            if active:
                await asyncio.gather(*active, return_exceptions=True)

        observed_run_state: str | None = None
        try:
            async with aclosing(session.stream()) as runtime_events:
                iterator = runtime_events.__aiter__()
                pending_cancel = False
                while True:
                    cancel_handle: asyncio.Handle | None = None
                    if pending_cancel:
                        pending_cancel = False
                        current_task = asyncio.current_task()
                        if current_task is not None:
                            cancel_handle = asyncio.get_running_loop().call_soon(
                                current_task.cancel
                            )
                    try:
                        event = await iterator.__anext__()
                    except StopAsyncIteration:
                        break
                    finally:
                        if cancel_handle is not None:
                            cancel_handle.cancel()

                    if title_handle is not None:
                        title_handle.on_stream_event(event)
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
                    event_name, data = serialize_sse_event(
                        event,
                        run_id=run_id,
                        request_id=request_id,
                        conversation_id=conversation_id,
                        duration_ms=event_duration_ms,
                        timing=event_timing,
                        approximate=event_approximate,
                    )
                    try:
                        await _append(event_name, data)
                    except asyncio.CancelledError:
                        if self._closing:
                            raise
                        current_task = asyncio.current_task()
                        if current_task is not None:
                            current_task.uncancel()
                        pending_cancel = True
        except asyncio.CancelledError:
            await _stop_helpers(cancel_immediately=True)
            raise
        except Exception as exc:  # noqa: BLE001
            await _stop_helpers()
            duration_ms, timing, approximate = extract_session_timing(session)
            event_name, data = safe_stream_error_parts(
                exc,
                run_id=run_id,
                request_id=request_id,
                conversation_id=conversation_id,
                duration_ms=duration_ms,
                timing=timing,
                approximate=approximate,
            )
            await _append(event_name, data, terminal=False)
            done_event, done_data = serialize_stream_end(
                run_id=run_id,
                request_id=request_id,
                conversation_id=conversation_id,
                run_state="failed",
                duration_ms=duration_ms,
                timing=timing,
                approximate=approximate,
            )
            await _append(done_event, done_data, terminal=True)
        else:
            if (
                title_handle is not None
                and not title_emitted
                and title_handle.is_pending()
                and observed_run_state != "waiting_input"
                and self._title_wait_seconds > 0
            ):
                with suppress(TimeoutError):
                    await asyncio.wait_for(
                        title_handle.ready_event.wait(),
                        timeout=self._title_wait_seconds,
                    )
            await _stop_helpers()
            duration_ms, timing, approximate = extract_session_timing(session)
            session_state = extract_session_run_state(session)
            done_run_state = observed_run_state or (
                session_state if session_state in TERMINAL_RUN_STATES else None
            )
            async with append_lock:
                if title_handle is not None and not title_emitted and title_handle.generated_title:
                    event_name, data = serialize_title_updated(
                        title=title_handle.generated_title,
                        run_id=run_id,
                        request_id=request_id,
                        conversation_id=conversation_id,
                    )
                    await _append_locked(event_name, data)
                    title_emitted = True
                event_name, data = serialize_stream_end(
                    run_id=run_id,
                    request_id=request_id,
                    conversation_id=conversation_id,
                    title_pending=(
                        title_handle is not None and not title_emitted and title_handle.is_pending()
                    ),
                    run_state=done_run_state,
                    duration_ms=duration_ms,
                    timing=timing,
                    approximate=approximate,
                )
                await _append_locked(event_name, data, terminal=True)
        finally:
            await _stop_helpers(cancel_immediately=True)
            if (
                title_handle is not None
                and release_title_handle is not None
                and not title_handle.is_pending()
            ):
                release_title_handle(title_handle)
            if not ownership_lost:
                completed_ttl = (
                    self._completed_ttl_seconds if (seq > 0 or stream_degraded) else None
                )
                try:
                    await self._store.release(
                        run_id,
                        producer_token,
                        completed_ttl_seconds=completed_ttl,
                    )
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Failed to release run stream ownership run_id=%s",
                        run_id,
                        exc_info=True,
                    )


def _resync_frames(
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    run_state: str,
    reason: str,
) -> tuple[str, str]:
    return (
        encode_resync_required(
            run_id=run_id,
            request_id=request_id,
            conversation_id=conversation_id,
            run_state=run_state,
            reason=reason,
        ),
        encode_stream_end(
            run_id=run_id,
            request_id=request_id,
            conversation_id=conversation_id,
        ),
    )


def _is_cursor_trimmed(cursor: str, earliest: RunStreamEntry) -> bool:
    if cursor == DEFAULT_STREAM_CURSOR:
        return earliest.seq > 1
    return parse_stream_id(cursor) < parse_stream_id(earliest.entry_id)


def _decode_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def _int_value(value: Any) -> int:
    if isinstance(value, bytes):
        return int(value.decode("utf-8"))
    return int(value) if value is not None else 0


def _parse_entry(raw_id: Any, raw_fields: Any) -> RunStreamEntry:
    fields = {_decode_text(k): _decode_text(v) for k, v in dict(raw_fields).items()}
    return RunStreamEntry(
        entry_id=_decode_text(raw_id),
        seq=max(int(fields.get("seq", "1")), 1),
        event=fields.get("event", ""),
        data=fields.get("data", "{}"),
        terminal=fields.get("terminal") == "1",
    )


def _iter_xread_items(raw: Any) -> list[tuple[Any, Any]]:
    if not raw:
        return []
    entries: list[tuple[Any, Any]] = []
    if isinstance(raw, dict):
        batches = list(raw.values())
    else:
        batches = [stream_entries for _, stream_entries in raw]
    for batch in batches:
        if not batch:
            continue
        if (
            isinstance(batch, list)
            and len(batch) == 1
            and isinstance(batch[0], list)
            and (not batch[0] or isinstance(batch[0][0], tuple | list))
        ):
            batch = batch[0]
        for item in batch:
            entry_id, fields = item
            entries.append((entry_id, fields))
    return entries
