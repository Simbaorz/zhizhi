"""Opaque image storage contracts and validation shared by API and Worker processes."""

from __future__ import annotations

import struct
import zlib
from datetime import datetime
from typing import Protocol

from gewu_core.time import utc_now

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_START_MARKER = b"\xff\xd8\xff"
JPEG_END_MARKER = b"\xff\xd9"
MAX_IMAGE_DIMENSION = 16_384
MAX_IMAGE_PIXELS = 64_000_000
MIME_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png"}
ACCEPTED_IMAGE_MIME_TYPES = tuple(MIME_EXTENSIONS)
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


class ZhizhiChatMediaStore(Protocol):
    """Store media through opaque keys after application-level authorization."""

    storage_backend: str

    async def save(self, resource_key: str, data: bytes, mime_type: str) -> None: ...

    async def read(self, resource_key: str) -> bytes: ...

    async def delete(self, resource_key: str) -> None: ...

    async def close(self) -> None: ...


def _check_dimensions(width: int, height: int) -> None:
    if (
        width <= 0
        or height <= 0
        or width > MAX_IMAGE_DIMENSION
        or height > MAX_IMAGE_DIMENSION
        or width * height > MAX_IMAGE_PIXELS
    ):
        raise ValueError("Image dimensions exceed allowed limits.")


def _validate_png(data: bytes) -> None:
    offset = 8
    seen_ihdr = False
    seen_idat = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        data_start = offset + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(data):
            raise ValueError("Only valid JPG and PNG image files are supported.")
        chunk_data = data[data_start:data_end]
        expected_crc = struct.unpack(">I", data[data_end:crc_end])[0]
        actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ValueError("Only valid JPG and PNG image files are supported.")
        if not seen_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise ValueError("Only valid JPG and PNG image files are supported.")
            width, height = struct.unpack(">II", chunk_data[:8])
            _check_dimensions(width, height)
            seen_ihdr = True
        elif chunk_type == b"IHDR":
            raise ValueError("Only valid JPG and PNG image files are supported.")
        elif chunk_type == b"IDAT":
            seen_idat = True
        elif chunk_type == b"IEND":
            if length != 0 or not seen_idat or crc_end != len(data):
                raise ValueError("Only valid JPG and PNG image files are supported.")
            return
        offset = crc_end
    raise ValueError("Only valid JPG and PNG image files are supported.")


def _validate_jpeg(data: bytes) -> None:
    if len(data) < 4 or not data.endswith(JPEG_END_MARKER):
        raise ValueError("Only valid JPG and PNG image files are supported.")
    offset = 2
    seen_sof = False
    seen_sos = False
    data_len = len(data)
    while offset + 1 < data_len:
        if data[offset] != 0xFF:
            raise ValueError("Only valid JPG and PNG image files are supported.")
        while offset < data_len and data[offset] == 0xFF:
            offset += 1
        if offset >= data_len:
            break
        marker = data[offset]
        offset += 1
        if marker == 0xD9:  # EOI
            if not seen_sof or not seen_sos or offset != data_len:
                raise ValueError("Only valid JPG and PNG image files are supported.")
            return
        if marker == 0xDA:  # SOS (image entropy data follows)
            if not seen_sof or offset + 2 > data_len:
                raise ValueError("Only valid JPG and PNG image files are supported.")
            seg_len = struct.unpack(">H", data[offset : offset + 2])[0]
            if seg_len < 2 or offset + seg_len > data_len - 2:
                raise ValueError("Only valid JPG and PNG image files are supported.")
            offset += seg_len
            seen_sos = True
            # Scan entropy-coded stream using C-level bytes.find() to avoid event-loop stalls.
            while offset < data_len:
                ff_pos = data.find(b"\xff", offset)
                if ff_pos == -1:
                    raise ValueError("Only valid JPG and PNG image files are supported.")
                offset = ff_pos
                while offset < data_len and data[offset] == 0xFF:
                    offset += 1
                if offset >= data_len:
                    raise ValueError("Only valid JPG and PNG image files are supported.")
                next_marker = data[offset]
                if next_marker == 0x00 or 0xD0 <= next_marker <= 0xD7:
                    offset += 1
                    continue
                if next_marker == 0xD9:
                    if offset + 1 != data_len:
                        raise ValueError("Only valid JPG and PNG image files are supported.")
                    return
                # Another marker segment (e.g. progressive multi-scan JPEG): rewind before 0xFF
                offset -= 1
                break
            continue
        if marker in {0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8}:
            continue
        if offset + 2 > len(data):
            raise ValueError("Only valid JPG and PNG image files are supported.")
        seg_len = struct.unpack(">H", data[offset : offset + 2])[0]
        if seg_len < 2 or offset + seg_len > len(data):
            raise ValueError("Only valid JPG and PNG image files are supported.")
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7:
                raise ValueError("Only valid JPG and PNG image files are supported.")
            height, width = struct.unpack(">HH", data[offset + 3 : offset + 7])
            _check_dimensions(width, height)
            seen_sof = True
        offset += seg_len
    raise ValueError("Only valid JPG and PNG image files are supported.")


def _validate_gif(data: bytes) -> None:
    if len(data) < 14 or not data.startswith((b"GIF87a", b"GIF89a")) or not data.endswith(b"\x3b"):
        raise ValueError("Invalid GIF image.")
    width, height = struct.unpack("<HH", data[6:10])
    _check_dimensions(width, height)
    packed = data[10]
    offset = 13
    if packed & 0x80:
        gct_size = 3 * (1 << ((packed & 0x07) + 1))
        offset += gct_size
    if offset >= len(data):
        raise ValueError("Invalid GIF image.")
    frames = 0
    total_pixels = 0
    while offset < len(data):
        introducer = data[offset]
        offset += 1
        if introducer == 0x3B:  # Trailer
            if frames == 0 or offset != len(data):
                raise ValueError("Invalid GIF image.")
            return
        if introducer == 0x21:  # Extension block
            if offset >= len(data):
                raise ValueError("Invalid GIF image.")
            offset += 1  # extension label
            while offset < len(data):
                sub_len = data[offset]
                offset += 1
                if sub_len == 0:
                    break
                offset += sub_len
            continue
        if introducer == 0x2C:  # Image Descriptor
            if offset + 9 > len(data):
                raise ValueError("Invalid GIF image.")
            _left, _top, f_width, f_height, f_packed = struct.unpack(
                "<HHHHB", data[offset : offset + 9]
            )
            offset += 9
            _check_dimensions(f_width, f_height)
            frames += 1
            total_pixels += f_width * f_height
            if frames > 512 or total_pixels > MAX_IMAGE_PIXELS * 4:
                raise ValueError("GIF frame count or total pixels exceed allowed limits.")
            if f_packed & 0x80:
                offset += 3 * (1 << ((f_packed & 0x07) + 1))
            if offset >= len(data):
                raise ValueError("Invalid GIF image.")
            offset += 1  # LZW minimum code size
            while offset < len(data):
                sub_len = data[offset]
                offset += 1
                if sub_len == 0:
                    break
                offset += sub_len
            continue
        raise ValueError("Invalid GIF image.")
    raise ValueError("Invalid GIF image.")


def _validate_webp(data: bytes) -> None:
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Invalid WebP image.")
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size < 12 or not (
        riff_size + 8 == len(data) or (riff_size % 2 == 1 and riff_size + 9 == len(data))
    ):
        raise ValueError("Invalid WebP image.")
    chunk_type = data[12:16]
    chunk_size = struct.unpack("<I", data[16:20])[0]
    if 20 + chunk_size > len(data):
        raise ValueError("Invalid WebP image.")
    if chunk_type == b"VP8 ":
        if chunk_size < 10 or len(data) < 30:
            raise ValueError("Invalid WebP VP8 image.")
        if data[23:26] != b"\x9d\x01\x2a":
            raise ValueError("Invalid WebP VP8 image.")
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        _check_dimensions(width, height)
        return
    if chunk_type == b"VP8L":
        if chunk_size < 5 or len(data) < 25:
            raise ValueError("Invalid WebP VP8L image.")
        if data[20] != 0x2F:
            raise ValueError("Invalid WebP VP8L image.")
        bits = struct.unpack("<I", data[21:25])[0]
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        _check_dimensions(width, height)
        return
    if chunk_type == b"VP8X" and len(data) >= 30:
        if chunk_size != 10:
            raise ValueError("Invalid WebP VP8X chunk size.")
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        _check_dimensions(width, height)
        offset = 30
        seen_image_chunk = False
        frames = 0
        while offset + 8 <= len(data):
            sub_type = data[offset : offset + 4]
            sub_size = struct.unpack("<I", data[offset + 4 : offset + 8])[0]
            payload_start = offset + 8
            payload_end = payload_start + sub_size
            if payload_end > len(data):
                raise ValueError("Invalid WebP VP8X sub-chunk.")
            if sub_type == b"VP8 " and sub_size >= 10:
                if data[payload_start + 3 : payload_start + 6] != b"\x9d\x01\x2a":
                    raise ValueError("Invalid WebP VP8 payload.")
                fw = struct.unpack("<H", data[payload_start + 6 : payload_start + 8])[0] & 0x3FFF
                fh = struct.unpack("<H", data[payload_start + 8 : payload_start + 10])[0] & 0x3FFF
                _check_dimensions(fw, fh)
                seen_image_chunk = True
            elif sub_type == b"VP8L" and sub_size >= 5:
                if data[payload_start] != 0x2F:
                    raise ValueError("Invalid WebP VP8L payload.")
                bits = struct.unpack("<I", data[payload_start + 1 : payload_start + 5])[0]
                _check_dimensions((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
                seen_image_chunk = True
            elif sub_type == b"ANMF" and sub_size >= 16:
                fw = int.from_bytes(data[payload_start + 6 : payload_start + 9], "little") + 1
                fh = int.from_bytes(data[payload_start + 9 : payload_start + 12], "little") + 1
                _check_dimensions(fw, fh)
                frames += 1
                if frames > 512:
                    raise ValueError("WebP animation exceeds frame limit.")
                seen_image_chunk = True
            offset = payload_end + (sub_size & 1)
        if not seen_image_chunk:
            raise ValueError("Invalid WebP VP8X image without image data.")
        return
    raise ValueError("Invalid WebP image.")


def validate_image_bytes(mime_type: str, data: bytes) -> None:
    """Validate signature, structure, and dimension bounds for PNG, JPEG, GIF, or WebP."""
    normalized = mime_type.lower()
    if normalized == "image/png":
        if not data.startswith(PNG_SIGNATURE):
            raise ValueError("Invalid PNG image.")
        _validate_png(data)
        return
    if normalized == "image/jpeg":
        if not data.startswith(JPEG_START_MARKER):
            raise ValueError("Invalid JPEG image.")
        _validate_jpeg(data)
        return
    if normalized == "image/gif":
        _validate_gif(data)
        return
    if normalized == "image/webp":
        _validate_webp(data)
        return
    raise ValueError("Unsupported image MIME type.")


def detect_image_upload_mime_type(data: bytes, *, max_image_bytes: int) -> str:
    """Validate bytes by signature, structure, and dimensions."""

    if not data:
        raise ValueError("Image content is empty.")
    if len(data) > max_image_bytes:
        raise ValueError("Image exceeds max size.")
    if data.startswith(PNG_SIGNATURE):
        _validate_png(data)
        return "image/png"
    if data.startswith(JPEG_START_MARKER):
        _validate_jpeg(data)
        return "image/jpeg"
    raise ValueError("Only valid JPG and PNG image files are supported.")


def image_extension_for_mime(mime_type: str) -> str:
    extension = MIME_EXTENSIONS.get(mime_type)
    if extension is None:
        raise ValueError("Only JPG and PNG images are supported.")
    return extension


def build_chat_media_resource_key(
    attachment_id: str,
    mime_type: str,
    *,
    created_at: datetime | None = None,
    prefix: str = "chat_attachments",
) -> str:
    clean_id = attachment_id.strip()
    if (
        not clean_id
        or "/" in clean_id
        or "\\" in clean_id
        or clean_id in {".", ".."}
        or ".." in clean_id
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in clean_id)
    ):
        raise ValueError("Invalid attachment_id.")
    clean_prefix = prefix.strip().strip("/")
    if clean_prefix and (
        "\\" in clean_prefix
        or ".." in clean_prefix.split("/")
        or "." in clean_prefix.split("/")
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in clean_prefix)
    ):
        raise ValueError("Invalid media prefix.")
    timestamp = created_at or utc_now()
    date_key = f"{timestamp:%Y}/{timestamp:%m}/{clean_id}{image_extension_for_mime(mime_type)}"
    return f"{clean_prefix}/{date_key}" if clean_prefix else date_key
