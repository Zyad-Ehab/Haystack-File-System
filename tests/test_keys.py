from __future__ import annotations

import pytest
from keys import cookie_from_hex, cookie_hex, key_for, new_cookie, valid_photo_id


def test_key_is_deterministic():
    assert key_for("a" * 32) == key_for("a" * 32)


def test_key_is_64_bit():
    for photo_id in ("0" * 32, "f" * 32, "9f2c8a1b4e6d4c0fa3b5e7d9c1f20014"):
        assert 0 <= key_for(photo_id) < 2**64


def test_different_ids_give_different_keys():
    assert key_for("a" * 32) != key_for("b" * 32)


def test_cookie_hex_roundtrip():
    for cookie in (0, 1, 2**64 - 1, 0x8F3A91C4D7E20B56):
        text = cookie_hex(cookie)
        assert len(text) == 16
        assert cookie_from_hex(text) == cookie


def test_cookie_from_hex_rejects_junk():
    for bad in ("", "abc", "ZZZZZZZZZZZZZZZZ", "8f3a91c4d7e20b5", "8F3A91C4D7E20B56"):
        with pytest.raises(ValueError):
            cookie_from_hex(bad)


def test_new_cookie_is_in_range_and_varies():
    values = {new_cookie() for _ in range(50)}
    assert all(0 <= v < 2**64 for v in values)
    assert len(values) > 45


def test_photo_id_validation():
    assert valid_photo_id("9f2c8a1b4e6d4c0fa3b5e7d9c1f20014")
    for bad in ("", "x" * 32, "A" * 32, "9f2c", "9f2c8a1b4e6d4c0fa3b5e7d9c1f2001"):
        assert not valid_photo_id(bad)
