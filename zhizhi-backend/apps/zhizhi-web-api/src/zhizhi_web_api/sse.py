"""Stable Runtime event encoding for the Agent workbench SSE endpoint."""

from __future__ import annotations

import json

from pydantic import BaseModel

from gewu_agent_runtime.compaction import FullCompactProgress
from gewu_agent_runtime.runtime import RuntimeEvent
from gewu_agent_runtime.runtime.contracts import ImageAnalysisProgress
from zhizhi_web_api.error_messages import localized_error_message


def encode_sse_event(
    event: RuntimeEvent,
    *,
    run_id: str,
    request_id: str,
    conversation_id: str,
) -> str:
    if isinstance(event, FullCompactProgress):
        event_name = "memory_compaction"
    elif isinstance(event, ImageAnalysisProgress):
        event_name = "image_analysis"
    else:
        event_name = str(event.type)
    payload = _event_payload(event)
    if event_name == "error":
        payload["message"] = localized_error_message(
            str(payload.get("code") or ""),
            str(payload.get("message") or ""),
            error_id=str(payload.get("error_id") or ""),
        )
    payload.update(
        {
            "run_id": run_id,
            "request_id": request_id,
            "conversation_id": conversation_id,
        }
    )
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def encode_title_updated(
    *,
    title: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
) -> str:
    payload = {
        "title": title,
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    return f"event: conversation_title_updated\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def encode_stream_end(*, run_id: str, request_id: str, conversation_id: str) -> str:
    payload = {
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    return f"event: done\ndata: {json.dumps(payload)}\n\n"


def encode_stream_error(
    *,
    code: str,
    message: str,
    run_id: str,
    request_id: str,
    conversation_id: str,
) -> str:
    payload = {
        "code": code,
        "message": message,
        "run_id": run_id,
        "request_id": request_id,
        "conversation_id": conversation_id,
    }
    return f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _event_payload(event: BaseModel) -> dict[str, object]:
    return event.model_dump(mode="json")
