"""Content type detection from magic bytes.

The browser-supplied Content-Type is a hint, not evidence. We check the first
few bytes ourselves and reject anything that is not one of the formats this
store is willing to serve back.
"""
from __future__ import annotations

ALLOWED = ("image/jpeg", "image/png", "image/gif", "image/webp")


def sniff(data: bytes) -> str | None:
    if len(data) < 12:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None
