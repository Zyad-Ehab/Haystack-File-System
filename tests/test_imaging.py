from __future__ import annotations

import imaging
import pytest


def _png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0" + b"\x00" * 16


def _gif() -> bytes:
    return b"GIF89a" + b"\x00" * 16


def _webp() -> bytes:
    return b"RIFF" + b"\x24\x00\x00\x00" + b"WEBP" + b"\x00" * 16


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (_png(), "image/png"),
        (_jpeg(), "image/jpeg"),
        (_gif(), "image/gif"),
        (_webp(), "image/webp"),
    ],
)
def test_sniffs_supported_formats(payload, expected):
    assert imaging.sniff(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"short",
        b"<html><body>not an image</body></html>",
        b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 8,  # RIFF, wrong container
        b"\xff\xd8" + b"\x00" * 20,                      # truncated JPEG marker
    ],
)
def test_rejects_everything_else(payload):
    assert imaging.sniff(payload) is None


def test_allowed_list_matches_sniffer():
    assert set(imaging.ALLOWED) == {"image/jpeg", "image/png", "image/gif", "image/webp"}
