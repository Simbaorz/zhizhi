"""Budgeted MCP tool images delivered to one model request, outside persistence."""

import base64
import binascii
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, SkipValidation

from gewu_agent_runtime.llm import ContentPart, Message, ModelTool, PreparedModelRequest
from gewu_agent_runtime.media import (
    EncodedImageReservation,
    ImagePayloadManager,
)
from gewu_core.blocking import run_cpu_task
from gewu_core.concurrency import finish_before_cancelling
from zhizhi_platform.chat_media import validate_image_bytes
from zhizhi_platform.mcp.response_budget import MAX_RESPONSE_BYTES

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_ENCODED_IMAGE_BYTES = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_REQUEST_IMAGES = 4
MAX_IMAGE_READ_SCRATCH_BYTES = MAX_RESPONSE_BYTES * 3 + MAX_IMAGE_BYTES


class McpToolError(ValueError):
    """User-safe MCP tool error surfaced back to the model."""


class McpToolResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    structured: dict[str, Any] = {}
    content: list[dict[str, Any]] = []


class _Image(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    metadata: dict[str, Any]
    part: ContentPart | None
    reservation: SkipValidation[EncodedImageReservation | None]
    state: str = "pending"


class McpImageStore:
    def __init__(self, manager: ImagePayloadManager) -> None:
        self._manager = manager
        self._images: dict[str, _Image] = {}
        self._in_flight_count: int = 0

    async def read_result(
        self, fetch: Callable[[], Awaitable[McpToolResult]], *, support_vision: bool
    ) -> tuple[McpToolResult, tuple[str, ...]]:
        """Admit actual tool images before validation, without charging text calls."""
        references: list[str] = []
        try:
            result = await fetch()
            content: list[dict[str, Any]] = []
            encoded_images: list[str] = []
            for block in result.content:
                if block.get("type") != "image":
                    if block.get("type") == "text":
                        content.append(block)
                    elif block.get("type") == "resource" and isinstance(
                        block.get("resource"), dict
                    ):
                        resource = block["resource"]
                        if isinstance(resource.get("text"), str):
                            content.append({"type": "text", "text": resource["text"]})
                    elif block.get("type") == "resource_link":
                        content.append(
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        key: block[key]
                                        for key in ("uri", "name", "description", "mimeType")
                                        if key in block
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        )
                    continue
                encoded = block.get("data")
                if not support_vision:
                    if isinstance(encoded, str) and len(encoded) >= 32:
                        encoded_images.append(encoded)
                    content.append({"type": "text", "text": "当前模型不支持查看工具返回的图片。"})
                    continue
                if (
                    sum(image.part is not None for image in self._images.values())
                    + self._in_flight_count
                    >= MAX_REQUEST_IMAGES
                ):
                    raise McpToolError("单次模型请求最多读取四张工具图片。")
                if not isinstance(encoded, str) or len(encoded) > MAX_ENCODED_IMAGE_BYTES:
                    raise McpToolError("工具图片无效或超过大小上限。")
                self._in_flight_count += 1
                reservation: EncodedImageReservation | None = None
                try:
                    reservation = await self._manager.reserve_encoded_image(
                        raw_bytes=MAX_IMAGE_BYTES,
                        encoded_bytes=len(encoded),
                        provider_payload_bytes=len(encoded) + 2048,
                    )
                    reference = uuid4().hex
                    raw_name = result.structured.get("fileName")
                    if not isinstance(raw_name, str) or not raw_name.strip():
                        raw_name = result.structured.get("file_name")
                    file_name = (
                        raw_name.strip()
                        if isinstance(raw_name, str) and raw_name.strip()
                        else "MCP image"
                    )
                    metadata: dict[str, Any] = {
                        "mimeType": block.get("mimeType"),
                        "fileName": file_name,
                    }
                    raw_attachment_id = result.structured.get(
                        "attachmentId", result.structured.get("attachment_id")
                    )
                    if isinstance(raw_attachment_id, (str, int)) and not isinstance(
                        raw_attachment_id, bool
                    ):
                        metadata["attachmentId"] = raw_attachment_id
                    raw_file_size = result.structured.get("fileSize")
                    if isinstance(raw_file_size, (str, int)) and not isinstance(
                        raw_file_size, bool
                    ):
                        metadata["fileSize"] = raw_file_size
                    part = await run_cpu_task(
                        _validate_image, block, metadata, reference, wait_on_cancel=True
                    )
                    encoded_images.append(encoded)
                    await reservation.release_raw()
                    self._images[reference] = _Image(
                        metadata=metadata, part=part, reservation=reservation
                    )
                    reservation = None
                    references.append(reference)
                except BaseException:
                    if reservation is not None:
                        await reservation.aclose()
                    raise
                finally:
                    self._in_flight_count -= 1

            def without_image_data(value: Any, *, _depth: int = 0) -> Any:
                if not encoded_images or _depth >= 64:
                    return value
                if isinstance(value, dict):
                    return {
                        key: without_image_data(item, _depth=_depth + 1)
                        for key, item in value.items()
                    }
                if isinstance(value, list):
                    return [without_image_data(item, _depth=_depth + 1) for item in value]
                if isinstance(value, str):
                    for encoded_image in encoded_images:
                        value = value.replace(encoded_image, "[image data omitted]")
                return value

            return McpToolResult(
                structured=without_image_data(result.structured),
                content=without_image_data(content),
            ), tuple(references)
        except BaseException:
            await self.release(references, viewed=False)
            raise

    def get_parts(
        self, references: Sequence[str]
    ) -> tuple[tuple[ContentPart, dict[str, Any]], ...]:
        items: list[tuple[ContentPart, dict[str, Any]]] = []
        for reference in references:
            image = self._images.get(reference)
            if image is not None and image.part is not None:
                items.append((image.part, dict(image.metadata)))
        return tuple(items)

    async def release(self, references: Sequence[str], *, viewed: bool) -> None:
        await finish_before_cancelling(self._release(references, viewed=viewed))

    async def _release(self, references: Sequence[str], *, viewed: bool) -> None:
        for reference in references:
            image = self._images.get(reference)
            if image is None:
                continue
            image.part = None
            if image.state == "pending":
                image.state = "viewed" if viewed else "unavailable"
            if image.reservation is not None:
                await image.reservation.aclose()
                image.reservation = None

    async def aclose(self) -> None:
        await self.release(tuple(self._images), viewed=False)


_ALLOWED_MCP_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


def _matches_image_signature(mime: str, data: bytes) -> bool:
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _validate_image(image: dict[str, Any], metadata: dict[str, Any], reference: str) -> ContentPart:
    mime, encoded = image.get("mimeType"), image.get("data")
    if (
        not isinstance(mime, str)
        or mime.lower() not in _ALLOWED_MCP_IMAGE_MIMES
        or not isinstance(encoded, str)
    ):
        raise McpToolError("工具没有返回受支持的有效图片。")
    mime = mime.lower()
    if len(encoded) > MAX_ENCODED_IMAGE_BYTES:
        raise McpToolError("工具图片超过 10 MiB 上限。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise McpToolError("工具图片编码无效。") from exc
    if not data or len(data) > MAX_IMAGE_BYTES or not _matches_image_signature(mime, data):
        raise McpToolError("工具图片为空、超过 10 MiB 上限或文件格式不匹配。")
    try:
        validate_image_bytes(mime, data)
    except ValueError as exc:
        raise McpToolError("工具图片结构无效或分辨率超过上限。") from exc
    return ContentPart.encoded_image(
        mime_type=mime,
        base64_data=encoded,
        resource_id=reference,
        name=str(metadata.get("fileName") or ""),
    )


class McpImageRequestContext:
    def __init__(self, images: McpImageStore) -> None:
        self._images = images

    @asynccontextmanager
    async def prepare(
        self, messages: Sequence[Message], tools: Sequence[ModelTool]
    ) -> AsyncIterator[PreparedModelRequest]:
        del tools
        rewritten: list[Message] = []
        parts: list[ContentPart] = []
        references: list[str] = []
        for message in messages:
            if message.role != "tool":
                rewritten.append(message)
                continue
            try:
                payload = json.loads(message.content)
            except ValueError:
                rewritten.append(message)
                continue
            reference = payload.get("mcp_image_reference") if isinstance(payload, dict) else None
            many = payload.get("mcp_image_references") if isinstance(payload, dict) else None
            image_references = (
                [reference]
                if isinstance(reference, str)
                else (
                    [value for value in many if isinstance(value, str)]
                    if isinstance(many, list)
                    else []
                )
            )
            if not image_references:
                rewritten.append(message)
                continue
            payload.pop("mcp_image_reference", None)
            payload.pop("mcp_image_references", None)
            first_ref = image_references[0]
            image = self._images._images.get(first_ref)
            state = image.state if image is not None else "unavailable"
            payload["image_state"] = state
            payload["image_notice"] = (
                "图片数据已释放；已查看的信息请使用先前输出的文字观察，需核对细节时重新读取。"
                if state == "viewed"
                else (
                    "本次图片将在当前请求中分析。"
                    if state == "pending"
                    else "图片数据已释放，尚未完成分析；需要时重新读取。"
                )
            )
            rewritten.append(
                message.model_copy(update={"content": json.dumps(payload, ensure_ascii=False)})
            )
            for ref in image_references:
                image = self._images._images.get(ref)
                if image is not None and image.part is not None and ref not in references:
                    references.append(ref)
                    parts.append(
                        ContentPart.text_part(
                            "Tool image reference data: "
                            + json.dumps(image.metadata, ensure_ascii=False)
                        )
                    )
                    parts.append(image.part)
        prepared = PreparedModelRequest(
            messages=(*rewritten, Message.user_parts(parts)) if parts else tuple(rewritten)
        )
        try:
            yield prepared
        finally:
            prepared.messages = tuple(rewritten)
            parts.clear()
            await self._images.release(references, viewed=prepared.completed)

    async def aclose(self) -> None:
        await self._images.aclose()
