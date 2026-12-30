"""Sidecar automatic conversation title generation with bounded concurrency and manual-rename lock."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gewu_agent_runtime.engine.events import AssistantFinal
from gewu_agent_runtime.llm import ChatModel, Message
from gewu_agent_runtime.persistence import RuntimeStore
from gewu_agent_runtime.runtime import RuntimeEvent
from gewu_agent_runtime.runtime.contracts import ImageAnalysisProgress
from zhizhi_platform.prompt import ZHIZHI_DEFAULT_LANGUAGE

logger = logging.getLogger(__name__)

AUTO_TITLE_METADATA_KEY = "auto_title"
MAX_AUTO_TITLE_ATTEMPTS = 3
MAX_AUTO_TITLE_LENGTH = 24
DEFAULT_TITLE_TIMEOUT_SECONDS = 8.0
DEFAULT_MAX_CONCURRENT_TITLE_TASKS = 8
MAX_TITLE_INPUT_CHARS = 1500
MAX_ASSISTANT_EXCERPT_CHARS = 600
MAX_IMAGE_HINT_CHARS = 600


def build_title_generation_system_prompt(
    language: str = ZHIZHI_DEFAULT_LANGUAGE,
) -> str:
    """Build the Chinese system prompt specifying the configured output language."""

    resolved_language = language.strip() or ZHIZHI_DEFAULT_LANGUAGE
    return (
        "你是一个会话标题生成器。请根据用户的提问（以及可选的图片摘要或助手回复摘要），"
        "总结出一个简明、准确的会话标题。\n"
        "规则：\n"
        f"1. 输出语言：{resolved_language}。原文中的错误码、系统名称、技术标识须严格保留原样，不要翻译。\n"
        f"2. 标题简练：中文建议 6～18 个字（英文 3～6 个词），严禁超过 {MAX_AUTO_TITLE_LENGTH} 个字符。\n"
        "3. 直击核心问题或任务，突出关键系统、错误码或业务对象；"
        "若用户仅为寒暄打招呼，请概括为简短标题（如“日常问候”），不要原样复述“你好”等口语原话。\n"
        "4. 仅输出单行纯文本标题，不要加引号、前缀（如“标题：”）、序号、Markdown 格式或末尾标点。"
    )


TITLE_GENERATION_SYSTEM_PROMPT = build_title_generation_system_prompt()

_LEADING_LIST_OR_HEADING_RE = re.compile(r"^(?:(?:#+\s+)|(?:[-*•]\s+)|(?:\d+[.)、]\s*))+")
_LEADING_PREFIX_RE = re.compile(
    r"^(?:会话标题|对话标题|标题|主题|title)\s*[:：\-—]\s*",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$")
_QUOTE_PAIRS = (
    ("**", "**"),
    ('"', '"'),
    ("'", "'"),
    ("“", "”"),
    ("‘", "’"),
    ("《", "》"),
    ("「", "」"),
    ("【", "】"),
    ("`", "`"),
)
_TRAILING_PUNCTUATION = "。！!？?；;：:，,、."


class AutoTitleState(BaseModel):
    """Persisted auto-title lifecycle stored under conversation.metadata['auto_title']."""

    model_config = ConfigDict(frozen=True)

    source: Literal["derived", "auto", "manual"] = "derived"
    attempts: int = Field(default=0, ge=0)

    def to_metadata(self) -> dict[str, Any]:
        return {"source": self.source, "attempts": self.attempts}


def parse_auto_title_state(metadata: Mapping[str, Any] | None) -> AutoTitleState | None:
    if not isinstance(metadata, Mapping):
        return None
    raw = metadata.get(AUTO_TITLE_METADATA_KEY)
    if not isinstance(raw, Mapping):
        return None
    source = raw.get("source")
    if source not in {"derived", "auto", "manual"}:
        return None
    attempts_raw = raw.get("attempts", 0)
    attempts = attempts_raw if isinstance(attempts_raw, int) and attempts_raw >= 0 else 0
    return AutoTitleState(source=source, attempts=attempts)


def is_substantive_title_input(content: str, *, slash_target_name: str = "") -> bool:
    return bool(content.strip() or slash_target_name.strip())


def extract_image_analysis_hint(analysis: Mapping[str, Any] | None) -> str:
    if not isinstance(analysis, Mapping):
        return ""
    raw_images = analysis.get("images")
    if not isinstance(raw_images, list):
        return ""
    parts: list[str] = []
    for item in raw_images:
        if not isinstance(item, Mapping):
            continue
        summary = str(item.get("summary") or "").strip()
        verbatim = str(item.get("verbatim_text") or "").strip()
        raw_text = str(item.get("raw_text") or "").strip()
        snippet = summary or verbatim or raw_text
        if snippet:
            parts.append(re.sub(r"\s+", " ", snippet))
    combined = "；".join(parts).strip()
    return combined[:MAX_IMAGE_HINT_CHARS]


def sanitize_generated_title(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    text = _FENCE_RE.sub("", text).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    candidate = lines[0]
    changed = True
    while changed and len(candidate) >= 2:
        changed = False
        stripped_list = _LEADING_LIST_OR_HEADING_RE.sub("", candidate).strip()
        if stripped_list != candidate:
            candidate = stripped_list
            changed = True
        stripped_prefix = _LEADING_PREFIX_RE.sub("", candidate).strip()
        if stripped_prefix != candidate:
            candidate = stripped_prefix
            changed = True
        trimmed_punct = candidate.rstrip(_TRAILING_PUNCTUATION).strip()
        if trimmed_punct != candidate:
            candidate = trimmed_punct
            changed = True
        for left, right in _QUOTE_PAIRS:
            if candidate.startswith(left) and candidate.endswith(right):
                candidate = candidate[len(left) : -len(right)].strip()
                changed = True
    candidate = re.sub(r"\s+", " ", candidate).strip()
    candidate = candidate.rstrip(_TRAILING_PUNCTUATION).strip()
    if len(candidate) > MAX_AUTO_TITLE_LENGTH:
        candidate = candidate[:MAX_AUTO_TITLE_LENGTH].rstrip()
    return candidate if len(candidate) >= 2 else ""


def _build_title_user_prompt(
    *,
    user_content: str,
    image_summary: str = "",
    assistant_excerpt: str = "",
    slash_target_name: str = "",
) -> str:
    lines: list[str] = []
    target = re.sub(r"\s+", " ", slash_target_name).strip()
    if target:
        lines.append(f"已选对象：{target}")
    cleaned_user = re.sub(r"\s+", " ", user_content).strip()
    if cleaned_user:
        lines.append(f"用户提问：{cleaned_user[:MAX_TITLE_INPUT_CHARS]}")
    cleaned_image = re.sub(r"\s+", " ", image_summary).strip()
    if cleaned_image:
        lines.append(f"图片摘要：{cleaned_image[:MAX_IMAGE_HINT_CHARS]}")
    cleaned_assistant = re.sub(r"\s+", " ", assistant_excerpt).strip()
    if cleaned_assistant:
        lines.append(f"助手回复摘要：{cleaned_assistant[:MAX_ASSISTANT_EXCERPT_CHARS]}")
    lines.append("请直接输出简明标题：")
    return "\n".join(lines)


async def generate_title_with_model(
    model: ChatModel,
    *,
    user_content: str,
    image_summary: str = "",
    assistant_excerpt: str = "",
    slash_target_name: str = "",
    language: str = ZHIZHI_DEFAULT_LANGUAGE,
    timeout_seconds: float = DEFAULT_TITLE_TIMEOUT_SECONDS,
) -> str:
    prompt = _build_title_user_prompt(
        user_content=user_content,
        image_summary=image_summary,
        assistant_excerpt=assistant_excerpt,
        slash_target_name=slash_target_name,
    )
    messages = (
        Message.system(build_title_generation_system_prompt(language)),
        Message.user(prompt),
    )
    chunks: list[str] = []
    buffered_chars = 0
    buffered_bytes = 0
    max_chars = MAX_AUTO_TITLE_LENGTH * 16
    max_bytes = max_chars * 4
    async with asyncio.timeout(timeout_seconds):
        stream = model.stream_chat(messages, ())
        try:
            async for chunk in stream:
                if chunk.content_delta:
                    remaining_chars = max_chars - buffered_chars
                    if remaining_chars <= 0:
                        break
                    piece = chunk.content_delta[:remaining_chars]
                    piece_bytes = len(piece.encode("utf-8"))
                    if buffered_bytes + piece_bytes > max_bytes:
                        piece = (
                            piece.encode("utf-8")[: max(0, max_bytes - buffered_bytes)]
                            .decode("utf-8", errors="ignore")
                        )
                        piece_bytes = len(piece.encode("utf-8"))
                    if piece:
                        chunks.append(piece)
                        buffered_chars += len(piece)
                        buffered_bytes += piece_bytes
                    if buffered_chars >= max_chars or buffered_bytes >= max_bytes:
                        break
        finally:
            aclose = getattr(stream, "aclose", None)
            if callable(aclose):
                await aclose()
    return sanitize_generated_title("".join(chunks)[:max_chars])


class TurnTitleHandle:
    """Bridge connecting a background auto-title task to one active SSE turn."""

    def __init__(
        self,
        *,
        conversation_id: str,
        run_id: str,
        on_deferred_trigger: Callable[[str, str], None] | None = None,
    ) -> None:
        self.conversation_id = conversation_id
        self.run_id = run_id
        self.ready_event = asyncio.Event()
        self.generated_title: str | None = None
        self._on_deferred_trigger = on_deferred_trigger
        self._launched = on_deferred_trigger is None
        self._finished = False

    def mark_launched(self) -> None:
        self._launched = True

    def mark_completed(self, title: str | None) -> None:
        self.generated_title = title
        self._finished = True
        self.ready_event.set()

    def is_pending(self) -> bool:
        return self._launched and not self._finished

    def on_stream_event(self, event: RuntimeEvent) -> None:
        if self._launched or self._on_deferred_trigger is None:
            return
        if isinstance(event, ImageAnalysisProgress) and event.phase == "completed":
            hint = extract_image_analysis_hint(event.analysis)
            if hint:
                trigger = self._on_deferred_trigger
                self._on_deferred_trigger = None
                self._launched = True
                trigger(hint, "")
            return
        if isinstance(event, AssistantFinal) and event.content.strip():
            trigger = self._on_deferred_trigger
            self._on_deferred_trigger = None
            self._launched = True
            trigger("", event.content.strip()[:MAX_ASSISTANT_EXCERPT_CHARS])


class ConversationTitleCoordinator:
    """Manage bounded, decoupled background title generation tasks for AgentWorkbenchService."""

    def __init__(
        self,
        store: RuntimeStore,
        *,
        language: str = ZHIZHI_DEFAULT_LANGUAGE,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT_TITLE_TASKS,
        timeout_seconds: float = DEFAULT_TITLE_TIMEOUT_SECONDS,
        max_attempts: int = MAX_AUTO_TITLE_ATTEMPTS,
    ) -> None:
        self._store = store
        self._language = language.strip() or ZHIZHI_DEFAULT_LANGUAGE
        self._max_concurrent = max(1, max_concurrent)
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max(1, max_attempts)
        self._active_count = 0
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._handles: dict[str, TurnTitleHandle] = {}
        self._live_handles: dict[str, set[TurnTitleHandle]] = {}
        self._conv_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._closed = False

    @asynccontextmanager
    async def lock_for(self, conversation_id: str) -> AsyncIterator[None]:
        entry = self._conv_locks.get(conversation_id)
        if entry is None:
            lock = asyncio.Lock()
            count = 1
        else:
            lock, count = entry[0], entry[1] + 1
        self._conv_locks[conversation_id] = (lock, count)
        try:
            async with lock:
                yield
        finally:
            current = self._conv_locks.get(conversation_id)
            if current is not None:
                remaining = current[1] - 1
                if remaining <= 0 and not current[0].locked():
                    self._conv_locks.pop(conversation_id, None)
                else:
                    self._conv_locks[conversation_id] = (current[0], max(0, remaining))

    @property
    def active_count(self) -> int:
        return self._active_count

    def should_attempt(self, state: AutoTitleState | None, *, had_empty_title: bool) -> bool:
        if state is None:
            return had_empty_title
        return state.source == "derived" and state.attempts < self._max_attempts

    async def prepare_for_turn(
        self,
        *,
        conversation_id: str,
        run_id: str,
        state: AutoTitleState,
        model: ChatModel,
        user_content: str,
        has_attachments: bool = False,
        slash_target_name: str = "",
    ) -> TurnTitleHandle | None:
        if self._closed or state.source != "derived" or state.attempts >= self._max_attempts:
            return None
        if conversation_id in self._tasks:
            return None
        self._evict_stale_handles(conversation_id)
        if is_substantive_title_input(user_content, slash_target_name=slash_target_name):
            handle = TurnTitleHandle(conversation_id=conversation_id, run_id=run_id)
            if not self._launch_task(
                handle=handle,
                state=state,
                model=model,
                user_content=user_content,
                slash_target_name=slash_target_name,
            ):
                return None
            self._handles[run_id] = handle
            self._live_handles.setdefault(conversation_id, set()).add(handle)
            return handle
        if has_attachments:

            def _trigger(image_summary: str, assistant_excerpt: str) -> None:
                if self._closed or deferred_handle not in self._live_handles.get(
                    conversation_id, ()
                ):
                    self.release_handle(deferred_handle)
                    return
                if not self._launch_task(
                    handle=deferred_handle,
                    state=state,
                    model=model,
                    user_content=user_content,
                    image_summary=image_summary,
                    assistant_excerpt=assistant_excerpt,
                    slash_target_name=slash_target_name,
                ):
                    self.release_handle(deferred_handle)

            deferred_handle = TurnTitleHandle(
                conversation_id=conversation_id,
                run_id=run_id,
                on_deferred_trigger=_trigger,
            )
            self._handles[run_id] = deferred_handle
            self._live_handles.setdefault(conversation_id, set()).add(deferred_handle)
            return deferred_handle
        return None

    def take_handle(self, run_id: str) -> TurnTitleHandle | None:
        return self._handles.pop(run_id, None)

    def release_handle(self, handle: TurnTitleHandle) -> None:
        self._handles.pop(handle.run_id, None)
        live = self._live_handles.get(handle.conversation_id)
        if live is not None:
            live.discard(handle)
            if not live:
                self._live_handles.pop(handle.conversation_id, None)
        handle.mark_completed(None)

    def cancel(self, conversation_id: str) -> None:
        task = self._tasks.pop(conversation_id, None)
        if task is not None and not task.done():
            task.cancel()
        self._evict_stale_handles(conversation_id)

    def _evict_stale_handles(self, conversation_id: str) -> None:
        stale_runs = [
            run_id
            for run_id, handle in self._handles.items()
            if handle.conversation_id == conversation_id
        ]
        for run_id in stale_runs:
            handle = self._handles.pop(run_id, None)
            if handle is not None:
                handle.mark_completed(None)
        for handle in self._live_handles.pop(conversation_id, set()):
            handle.mark_completed(None)

    async def shutdown(self) -> None:
        self._closed = True
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for handle in self._handles.values():
            handle.mark_completed(None)
        self._handles.clear()
        for handles in self._live_handles.values():
            for handle in handles:
                handle.mark_completed(None)
        self._live_handles.clear()
        self._conv_locks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _launch_task(
        self,
        *,
        handle: TurnTitleHandle,
        state: AutoTitleState,
        model: ChatModel,
        user_content: str,
        image_summary: str = "",
        assistant_excerpt: str = "",
        slash_target_name: str = "",
    ) -> bool:
        if handle.conversation_id in self._tasks:
            return False
        if self._active_count >= self._max_concurrent:
            logger.info(
                "Skipping auto title generation because concurrency cap is reached: active=%d max=%d conversation_id=%s",
                self._active_count,
                self._max_concurrent,
                handle.conversation_id,
            )
            return False
        self._active_count += 1
        handle.mark_launched()
        task = asyncio.create_task(
            self._run_task(
                handle=handle,
                state=state,
                model=model,
                user_content=user_content,
                image_summary=image_summary,
                assistant_excerpt=assistant_excerpt,
                slash_target_name=slash_target_name,
            ),
            name=f"zhizhi-auto-title-{handle.conversation_id[:12]}",
        )
        self._tasks[handle.conversation_id] = task

        def _on_done(done_task: asyncio.Task[None]) -> None:
            self._active_count = max(0, self._active_count - 1)
            if self._tasks.get(handle.conversation_id) is done_task:
                self._tasks.pop(handle.conversation_id, None)
            self._handles.pop(handle.run_id, None)
            live = self._live_handles.get(handle.conversation_id)
            if live is not None:
                live.discard(handle)
                if not live:
                    self._live_handles.pop(handle.conversation_id, None)
            if not handle.ready_event.is_set():
                handle.mark_completed(None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_on_done)
        return True

    async def _run_task(
        self,
        *,
        handle: TurnTitleHandle,
        state: AutoTitleState,
        model: ChatModel,
        user_content: str,
        image_summary: str,
        assistant_excerpt: str,
        slash_target_name: str,
    ) -> None:
        generated_title: str | None = None
        try:
            candidate = await generate_title_with_model(
                model,
                user_content=user_content,
                image_summary=image_summary,
                assistant_excerpt=assistant_excerpt,
                slash_target_name=slash_target_name,
                language=self._language,
                timeout_seconds=self._timeout_seconds,
            )
            if not candidate:
                await self._record_attempt_without_lock(handle.conversation_id, state)
                return
            async with self.lock_for(handle.conversation_id):
                next_state = AutoTitleState(source="auto", attempts=state.attempts + 1)
                try:
                    patched = await self._store.compare_and_patch_conversation_metadata(
                        handle.conversation_id,
                        expected_values={AUTO_TITLE_METADATA_KEY: state.to_metadata()},
                        set_values={AUTO_TITLE_METADATA_KEY: next_state.to_metadata()},
                        title=candidate,
                    )
                except TypeError:
                    patched = await self._store.compare_and_patch_conversation_metadata(
                        handle.conversation_id,
                        expected_values={AUTO_TITLE_METADATA_KEY: state.to_metadata()},
                        set_values={AUTO_TITLE_METADATA_KEY: next_state.to_metadata()},
                    )
                    if patched is None:
                        return
                    patched = await self._store.update_conversation(
                        handle.conversation_id,
                        title=candidate,
                    )
                if patched is not None:
                    generated_title = patched.title
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning(
                "Auto title generation failed; keeping fallback title: conversation_id=%s",
                handle.conversation_id,
                exc_info=True,
            )
            try:
                await self._record_attempt_without_lock(handle.conversation_id, state)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "Failed to record auto-title attempt metadata: conversation_id=%s",
                    handle.conversation_id,
                    exc_info=True,
                )
        finally:
            handle.mark_completed(generated_title)

    async def _record_attempt_without_lock(
        self, conversation_id: str, state: AutoTitleState
    ) -> None:
        next_state = AutoTitleState(source="derived", attempts=state.attempts + 1)
        await self._store.compare_and_patch_conversation_metadata(
            conversation_id,
            expected_values={AUTO_TITLE_METADATA_KEY: state.to_metadata()},
            set_values={AUTO_TITLE_METADATA_KEY: next_state.to_metadata()},
        )


__all__ = [
    "AUTO_TITLE_METADATA_KEY",
    "AutoTitleState",
    "ConversationTitleCoordinator",
    "DEFAULT_MAX_CONCURRENT_TITLE_TASKS",
    "DEFAULT_TITLE_TIMEOUT_SECONDS",
    "MAX_AUTO_TITLE_ATTEMPTS",
    "MAX_AUTO_TITLE_LENGTH",
    "TITLE_GENERATION_SYSTEM_PROMPT",
    "TurnTitleHandle",
    "build_title_generation_system_prompt",
    "extract_image_analysis_hint",
    "generate_title_with_model",
    "is_substantive_title_input",
    "parse_auto_title_state",
    "sanitize_generated_title",
]
