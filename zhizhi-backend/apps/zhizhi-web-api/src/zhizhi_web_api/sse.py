"""Stable Runtime event encoding for the Agent workbench SSE endpoint."""

from __future__ import annotations

import json

from pydantic import BaseModel

from gewu_agent_runtime.compaction import FullCompactProgress
from gewu_agent_runtime.domain import RunTimingSummary
from gewu_agent_runtime.engine import AskRequested, ExecutionError
from gewu_agent_runtime.runtime import RuntimeEvent
from gewu_agent_runtime.runtime.contracts import ImageAnalysisProgress
from zhizhi_web_api.error_messages import localized_error_message

SSE_KEEPALIVE_FRAME = ": keepalive\n\n"


def format_sse_frame(event_name: str, data: str, *, event_id: str | None = None) -> str:
    if event_id:
        return f"id: {event_id}\nevent: {event_name}\ndata: {data}\n\n"
    return f"event: {event_name}\ndata: {data}\n\n"


def serialize_sse_event(
    event: RuntimeEvent,
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
) -> tuple[str, str]:
    if isinstance(event, FullCompactProgress):
        event_name = "memory_compaction"
    elif isinstance(event, ImageAnalysisProgress):
        event_name = "image_analysis"
    else:
        event_name = str(event.type)
    payload = _event_payload(event)
    if isinstance(event, ExecutionError) or event_name == "error":
        payload["message"] = localized_error_message(
            str(payload.get("code") or ""),
            str(payload.get("message") or ""),
            error_id=str(payload.get("error_id") or ""),
        )
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
            if approximate:
                payload["approximate"] = True
        if timing is not None:
            payload["timing"] = timing.model_dump(mode="json")
    elif isinstance(event, AskRequested) or event_name == "ask_requested":
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
            if approximate:
                payload["approximate"] = True
        if timing is not None:
            payload["timing"] = timing.model_dump(mode="json")
    payload.update(
        {
            "run_id": run_id,
            "request_id": request_id,
            "conversation_id": conversation_id,
        }
    )
    return event_name, json.dumps(payload, ensure_ascii=False)


def encode_sse_event(
    event: RuntimeEvent,
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
    event_id: str | None = None,
) -> str:
    event_name, data = serialize_sse_event(
        event,
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        duration_ms=duration_ms,
        timing=timing,
        approximate=approximate,
    )
    return format_sse_frame(event_name, data, event_id=event_id)


def serialize_title_updated(
    *,
    title: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
) -> tuple[str, str]:
    payload = {
        "title": title,
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    return "conversation_title_updated", json.dumps(payload, ensure_ascii=False)


def encode_title_updated(
    *,
    title: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
    event_id: str | None = None,
) -> str:
    event_name, data = serialize_title_updated(
        title=title,
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
    )
    return format_sse_frame(event_name, data, event_id=event_id)


def serialize_stream_end(
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    title_pending: bool = False,
    run_state: str | None = None,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
) -> tuple[str, str]:
    payload: dict[str, object] = {
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    if title_pending:
        payload["title_pending"] = True
    if run_state:
        payload["run_state"] = run_state
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
        if approximate:
            payload["approximate"] = True
    if timing is not None:
        payload["timing"] = timing.model_dump(mode="json")
    return "done", json.dumps(payload)


def encode_stream_end(
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    title_pending: bool = False,
    run_state: str | None = None,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
    event_id: str | None = None,
) -> str:
    event_name, data = serialize_stream_end(
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        title_pending=title_pending,
        run_state=run_state,
        duration_ms=duration_ms,
        timing=timing,
        approximate=approximate,
    )
    return format_sse_frame(event_name, data, event_id=event_id)


def serialize_stream_error(
    *,
    code: str,
    message: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
) -> tuple[str, str]:
    payload: dict[str, object] = {
        "code": code,
        "message": localized_error_message(code, message),
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
        if approximate:
            payload["approximate"] = True
    if timing is not None:
        payload["timing"] = timing.model_dump(mode="json")
    return "error", json.dumps(payload, ensure_ascii=False)


def encode_stream_error(
    *,
    code: str,
    message: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
    duration_ms: int | None = None,
    timing: RunTimingSummary | None = None,
    approximate: bool = False,
    event_id: str | None = None,
) -> str:
    event_name, data = serialize_stream_error(
        code=code,
        message=message,
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        duration_ms=duration_ms,
        timing=timing,
        approximate=approximate,
    )
    return format_sse_frame(event_name, data, event_id=event_id)


def serialize_resync_required(
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    run_state: str,
    reason: str,
) -> tuple[str, str]:
    payload = {
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
        "run_state": run_state,
        "reason": reason,
    }
    return "resync_required", json.dumps(payload, ensure_ascii=False)


def encode_resync_required(
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
    run_state: str,
    reason: str,
) -> str:
    event_name, data = serialize_resync_required(
        run_id=run_id,
        request_id=request_id,
        conversation_id=conversation_id,
        run_state=run_state,
        reason=reason,
    )
    return format_sse_frame(event_name, data)


def _event_payload(event: BaseModel) -> dict[str, object]:
    return event.model_dump(mode="json")
