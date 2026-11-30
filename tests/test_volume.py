"""Unit tests for the append-only volume format.

No Docker, no Mongo, no Redis: the volume layer is pure file I/O, so it is the
one part of the system that can be tested exhaustively and fast.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest
from config import Config
from volume import (
    FOOTER,
    HEADER,
    HEADER_SIZE,
    RECORD_OVERHEAD,
    Corrupt,
    Gone,
    TooLarge,
    VolumeStore,
    WriteFailed,
)

KEY = 0x1D4E7A2C9B0F5531
COOKIE = 0x8F3A91C4D7E20B56


def make_config(tmp_path: Path, **overrides) -> Config:
    values = {
        "volume_dir": tmp_path,
        "volume_id": 1,
        "max_volume_bytes": 10 * 1024**2,
        "max_object_bytes": 1024**2,
        "fsync_on_write": False,
        "redis_url": "redis://localhost:6379/0",
        "blob_cache_ttl": 60,
        "blob_cache_max_bytes": 1024**2,
        "store_token": "0" * 64,
        "port": 8001,
        "log_level": "error",
    }
    values.update(overrides)
    return Config(**values)


@pytest.fixture()
def store(tmp_path):
    s = VolumeStore(make_config(tmp_path))
    s.open()
    try:
        yield s
    finally:
        s.close()


def volume_file(tmp_path: Path, volume_id: int = 1) -> Path:
    return tmp_path / f"volume_{volume_id:03d}.dat"


# -- happy path ------------------------------------------------------------


def test_roundtrip(store):
    volume_id, record = store.append(KEY, COOKIE, b"hello world")
    assert volume_id == 1
    assert record.offset == 0
    assert record.size == 11
    assert store.read(volume_id, record.offset, record.size, KEY, COOKIE) == b"hello world"


def test_records_are_contiguous(store):
    _, first = store.append(1, 11, b"a" * 10)
    _, second = store.append(2, 22, b"b" * 20)
    assert first.offset == 0
    assert second.offset == first.size + RECORD_OVERHEAD


def test_header_and_footer_are_on_disk(tmp_path, store):
    _, record = store.append(KEY, COOKIE, b"payload")
    raw = volume_file(tmp_path).read_bytes()
    cookie, key, alt, flags, size = HEADER.unpack_from(raw, record.offset)
    assert (cookie, key, alt, flags, size) == (COOKIE, KEY, 0, 0, 7)
    footer_size, footer_cookie = struct.unpack_from(
        "<IQ", raw, record.offset + HEADER_SIZE + 7
    )
    assert (footer_size, footer_cookie) == (7, COOKIE)


# -- identity failures -----------------------------------------------------


def test_wrong_cookie_is_gone(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    with pytest.raises(Gone, match="cookie"):
        store.read(volume_id, record.offset, record.size, KEY, COOKIE + 1)


def test_wrong_key_is_gone(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    with pytest.raises(Gone, match="key"):
        store.read(volume_id, record.offset, record.size, KEY + 1, COOKIE)


def test_unknown_volume_is_gone(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    with pytest.raises(Gone, match="volume"):
        store.read(volume_id + 5, record.offset, record.size, KEY, COOKIE)


def test_offset_beyond_eof_is_gone(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    with pytest.raises(Gone):
        store.read(volume_id, record.offset + 4096, record.size, KEY, COOKIE)


# -- corruption ------------------------------------------------------------


def test_directory_size_disagreement_is_corrupt(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    with pytest.raises(Corrupt, match="directory says"):
        store.read(volume_id, record.offset, record.size + 1, KEY, COOKIE)


def test_bad_footer_cookie_is_corrupt(tmp_path, store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    footer_offset = record.offset + HEADER_SIZE + record.size
    with open(volume_file(tmp_path), "r+b") as fh:
        fh.seek(footer_offset)
        fh.write(FOOTER.pack(record.size, COOKIE ^ 0xFF))
    with pytest.raises(Corrupt, match="footer"):
        store.read(volume_id, record.offset, record.size, KEY, COOKIE)


def test_tombstoned_record_is_gone(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    store.tombstone(volume_id, record.offset)
    with pytest.raises(Gone, match="tombstoned"):
        store.read(volume_id, record.offset, record.size, KEY, COOKIE)


def test_tombstone_is_idempotent(store):
    volume_id, record = store.append(KEY, COOKIE, b"data")
    store.tombstone(volume_id, record.offset)
    store.tombstone(volume_id, record.offset)


def test_tombstone_updates_stats(store):
    volume_id, first = store.append(1, 1, b"one")
    store.append(2, 2, b"two")
    assert store.stats()["records"] == 2

    store.tombstone(volume_id, first.offset)
    assert store.stats()["records"] == 1
    assert store.stats()["volumes"][0]["deleted"] == 1


# -- recovery --------------------------------------------------------------


def test_reopen_rebuilds_the_index(tmp_path):
    first = VolumeStore(make_config(tmp_path))
    first.open()
    addresses = [first.append(i, i, b"x" * (i + 1)) for i in range(3)]
    first.close()

    second = VolumeStore(make_config(tmp_path))
    second.open()
    try:
        for i, (volume_id, record) in enumerate(addresses):
            assert second.read(volume_id, record.offset, record.size, i, i) == b"x" * (i + 1)
        assert second.stats()["records"] == 3
    finally:
        second.close()


def test_damaged_tail_retires_the_volume(tmp_path):
    """A torn tail must retire the volume, never truncate it.

    Truncation reuses offsets, and a directory row written before the restart
    may still point at one of them. The unique (volume_id, offset) index exists
    because that actually happened: the scan cut the file back, the next append
    landed on the same offset, and Mongo rejected the insert.
    """
    first = VolumeStore(make_config(tmp_path))
    first.open()
    _, good = first.append(KEY, COOKIE, b"complete")
    good_end = good.offset + good.size + RECORD_OVERHEAD
    first.close()

    # a header that claims 4 bytes, then a footer with the wrong cookie
    torn = HEADER.pack(7, 8, 0, 0, 4) + b"junk" + FOOTER.pack(4, 999)
    with open(volume_file(tmp_path), "ab") as fh:
        fh.write(torn)
    size_before = volume_file(tmp_path).stat().st_size
    assert size_before == good_end + len(torn)

    recovered = VolumeStore(make_config(tmp_path))
    recovered.open()
    try:
        # the file is left exactly as it was: no truncation
        assert volume_file(tmp_path).stat().st_size == size_before
        assert recovered.stats()["volumes"][0]["writable"] is False

        # records before the damage are still readable
        assert recovered.read(1, good.offset, good.size, KEY, COOKIE) == b"complete"
        assert recovered.stats()["records"] == 1

        # appends roll to a fresh volume instead of reusing the tail
        volume_id, record = recovered.append(42, 43, b"after recovery")
        assert volume_id == 2
        assert record.offset == 0
        assert recovered.read(volume_id, record.offset, record.size, 42, 43) == b"after recovery"

        # and the damaged volume still never gets written to
        assert volume_file(tmp_path).stat().st_size == size_before
    finally:
        recovered.close()


def test_retired_offsets_are_never_reused(tmp_path):
    """Every address handed out stays distinct across restarts."""
    first = VolumeStore(make_config(tmp_path))
    first.open()
    _, original = first.append(KEY, COOKIE, b"original")
    first.close()

    with open(volume_file(tmp_path), "ab") as fh:
        fh.write(HEADER.pack(9, 9, 0, 0, 3) + b"bad" + FOOTER.pack(3, 0))

    addresses = {(1, original.offset)}
    key = 100
    for _ in range(3):
        store = VolumeStore(make_config(tmp_path))
        store.open()
        try:
            for _ in range(2):
                key += 1
                volume_id, record = store.append(key, key + 1000, b"payload")
                assert (volume_id, record.offset) not in addresses, "offset reused"
                addresses.add((volume_id, record.offset))
        finally:
            store.close()

    # volume 1 was retired on the first reopen and never appended to again
    assert all(volume_id != 1 for volume_id, _ in addresses if (volume_id, _) != (1, original.offset))


# -- limits ----------------------------------------------------------------


def test_object_larger_than_limit_is_rejected(tmp_path):
    store = VolumeStore(make_config(tmp_path, max_object_bytes=8))
    store.open()
    try:
        with pytest.raises(TooLarge):
            store.append(KEY, COOKIE, b"x" * 9)
    finally:
        store.close()


def test_empty_payload_is_rejected(store):
    with pytest.raises(TooLarge):
        store.append(KEY, COOKIE, b"")


def test_duplicate_key_is_rejected(store):
    store.append(KEY, COOKIE, b"first")
    with pytest.raises(WriteFailed, match="duplicate"):
        store.append(KEY, COOKIE + 1, b"second")


def test_volume_rolls_when_full(tmp_path):
    # each record is 437 bytes; two would exceed 600, so the second rolls
    store = VolumeStore(make_config(tmp_path, max_volume_bytes=600))
    store.open()
    try:
        first_volume, first = store.append(1, 1, b"x" * 400)
        second_volume, second = store.append(2, 2, b"y" * 400)
        assert (first_volume, second_volume) == (1, 2)
        assert second.offset == 0
        assert store.read(first_volume, first.offset, first.size, 1, 1) == b"x" * 400
        assert store.read(second_volume, second.offset, second.size, 2, 2) == b"y" * 400
        assert volume_file(tmp_path, 2).exists()
    finally:
        store.close()
