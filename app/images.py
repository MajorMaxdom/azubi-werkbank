"""Image type detection, shared by catalog assets and answer uploads."""

from __future__ import annotations


def detect_image_type(head: bytes) -> str | None:
    """File extension (without dot) for PNG, JPEG, GIF or WebP data, else None.

    Only the file signature counts; names and declared content types are ignored.
    """
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None
