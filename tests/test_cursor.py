from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

# directory.py imports the mongo driver for its client type; skip cleanly if the
# dev environment has not installed node-a's requirements
pytest.importorskip("motor")

from directory import decode_cursor, encode_cursor, valid_cursor  # noqa: E402


def _doc(created: datetime, photo_id: str = "a" * 32) -> dict:
    return {"_id": photo_id, "created_at": created}


def test_cursor_roundtrip():
    created = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    cursor = encode_cursor(_doc(created))

    decoded_created, decoded_id = decode_cursor(cursor)
    assert decoded_created == created
    assert decoded_id == "a" * 32


def test_cursor_roundtrip_with_microseconds():
    created = datetime(2026, 11, 30, 10, 0, 0, 123456, tzinfo=UTC)
    decoded_created, _ = decode_cursor(encode_cursor(_doc(created)))
    assert decoded_created == created


def test_cursor_is_url_safe():
    created = datetime.now(UTC)
    cursor = encode_cursor(_doc(created))
    assert all(ch.isalnum() or ch in "-_" for ch in cursor)


def test_cursor_changes_with_timestamp():
    now = datetime.now(UTC)
    assert encode_cursor(_doc(now)) != encode_cursor(_doc(now - timedelta(seconds=1)))


@pytest.mark.parametrize("junk", ["", "!!!!", "bm90IGpzb24", "e30"])
def test_valid_cursor_rejects_junk(junk):
    assert valid_cursor(junk) is False


def test_valid_cursor_accepts_our_output():
    assert valid_cursor(encode_cursor(_doc(datetime.now(UTC)))) is True
