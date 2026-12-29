"""Anthropic base64 image encoding and Claude `stream-json` user message payload builder."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

DEFAULT_MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB

_IMAGE_EXT_MIME: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _detect_image_mime(raw: bytes, path: Path) -> str:
    """Detect Anthropic-supported image MIME type via magic bytes with extension fallback."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    ext_mime = _IMAGE_EXT_MIME.get(path.suffix.lower())
    if ext_mime is not None:
        return ext_mime
    raise ValueError(
        f"Unsupported image format for {path} (supported formats: PNG, JPEG, GIF, WebP)."
    )


def encode_image_to_content_block(path: Path) -> dict[str, Any]:
    """Encode a local image file as an Anthropic base64 image content block."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"Image file does not exist: {p}")
    size = p.stat().st_size
    if size > DEFAULT_MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image file exceeds {DEFAULT_MAX_IMAGE_BYTES} byte limit ({size} bytes): {p}"
        )
    raw = p.read_bytes()
    if len(raw) > DEFAULT_MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image file exceeds {DEFAULT_MAX_IMAGE_BYTES} byte limit ({len(raw)} bytes): {p}"
        )
    mime = _detect_image_mime(raw, p)
    b64 = base64.b64encode(raw).decode("ascii")
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": mime,
            "data": b64,
        },
    }


def build_user_message_payload(
    text: str,
    images: list[Path] | None = None,
) -> dict[str, Any]:
    """Build a Claude Code `stream-json` stdin user message payload."""
    if not images:
        return {
            "type": "user",
            "message": {
                "role": "user",
                "content": text,
            },
        }
    content: list[dict[str, Any]] = [
        {"type": "text", "text": text},
        *(encode_image_to_content_block(Path(p)) for p in images),
    ]
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": content,
        },
    }
