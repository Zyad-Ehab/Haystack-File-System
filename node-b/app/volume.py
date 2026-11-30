"""Append-only volume storage.

One file per volume, records written back to back, addressed by byte offset.
The directory holds (volume, offset, size, cookie); this module turns that into
bytes and refuses to hand back anything it cannot prove is the right record.

Record layout (little endian, no padding):

    0   8   cookie    random per write, also stored in the directory
    8   8   key       first 8 bytes of sha256(photo_id)
    16  4   alt_key   reserved, 0
    20  1   flags     bit0 = deleted
    21  4   size      payload length
    25  n   payload
    25+n 4  footer_size   must equal size
    29+n 8  footer_cookie must equal cookie

The footer is what makes a torn tail detectable: the header alone cannot tell
"fully written" from "process died mid-append".
"""
from __future__ import annotations

import logging
import os
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from config import Config

log = logging.getLogger("haystack.volume")

HEADER = struct.Struct("<QQIBI")
FOOTER = struct.Struct("<IQ")
HEADER_SIZE = HEADER.size          # 25
FOOTER_SIZE = FOOTER.size          # 12
RECORD_OVERHEAD = HEADER_SIZE + FOOTER_SIZE
FLAG_DELETED = 0x01


class VolumeError(Exception):
    """Anything that stops us returning a verified payload."""


class Gone(VolumeError):
    """The record is not (or no longer) this object. Maps to 404."""


class Corrupt(VolumeError):
    """The bytes are damaged or the directory lies about them. Maps to 409."""


class TooLarge(VolumeError):
    """Object exceeds MAX_OBJECT_BYTES. Maps to 416."""


class VolumeFull(VolumeError):
    """No room left in the volume. The store rolls to the next one."""


class VolumeReadOnly(VolumeError):
    """A damaged tail retired this volume. The store rolls to the next one."""


class WriteFailed(VolumeError):
    """The append did not complete. Maps to 502."""


@dataclass(frozen=True)
class Record:
    offset: int
    size: int
    cookie: int
    key: int
    flags: int = 0

    @property
    def deleted(self) -> bool:
        return bool(self.flags & FLAG_DELETED)


def pread_all(fd: int, length: int, offset: int) -> bytes:
    """os.pread may return short reads. Loop until we have everything or EOF."""
    chunks: list[bytes] = []
    remaining = length
    cursor = offset
    while remaining > 0:
        chunk = os.pread(fd, remaining, cursor)
        if not chunk:
            break
        chunks.append(chunk)
        cursor += len(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class Volume:
    def __init__(self, path: Path, volume_id: int, max_volume_bytes: int,
                 max_object_bytes: int, fsync_on_write: bool) -> None:
        self.path = path
        self.volume_id = volume_id
        self.max_volume_bytes = max_volume_bytes
        self.max_object_bytes = max_object_bytes
        self.fsync_on_write = fsync_on_write

        self.fd: int = -1
        self.size: int = 0
        self.index: dict[int, Record] = {}
        self.by_offset: dict[int, Record] = {}
        self.writable: bool = True
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def open(self) -> None:
        # No O_APPEND on purpose. With O_APPEND, pwrite() ignores its offset and
        # appends at EOF on Linux, which silently breaks tombstoning (the flag
        # byte lands at the end of the file instead of in the header). One
        # writer per volume, so an explicit offset is safe and more predictable.
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o640)
        self.size = os.fstat(self.fd).st_size
        self._scan()

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def _scan(self) -> None:
        """Rebuild the offset index, and retire the volume if the tail is bad.

        A torn record means the process died mid-append, or the bytes were
        damaged after the fact. The file cannot tell those apart, and truncating
        would reuse offsets that a directory row may still point at — the unique
        (volume_id, offset) index exists because that actually happened once.

        So: never reuse bytes. Stop at the first record we cannot verify, keep
        the file as it is, and let the store roll forward to a new volume. The
        damaged record fails its cookie check on read, which is a 404, not
        somebody else's photo.
        """
        off = 0
        while off + HEADER_SIZE <= self.size:
            header = pread_all(self.fd, HEADER_SIZE, off)
            if len(header) != HEADER_SIZE:
                break
            cookie, key, _alt, flags, payload_size = HEADER.unpack(header)

            end = off + HEADER_SIZE + payload_size + FOOTER_SIZE
            if payload_size > self.max_object_bytes or end > self.size:
                break

            footer = pread_all(self.fd, FOOTER_SIZE, off + HEADER_SIZE + payload_size)
            if len(footer) != FOOTER_SIZE or FOOTER.unpack(footer) != (payload_size, cookie):
                break

            record = Record(off, payload_size, cookie, key, flags)
            self.index[key] = record
            self.by_offset[off] = record
            off = end

        if off < self.size:
            self.writable = False
            log.error(
                "volume %d: unverifiable record at offset %d (%d trailing bytes); "
                "volume is now read-only, new appends roll to the next volume",
                self.volume_id, off, self.size - off,
            )

        log.info("volume %d: %d records, %d bytes%s", self.volume_id,
                 len(self.index), self.size,
                 "" if self.writable else ", read-only")

    # -- write path --------------------------------------------------------

    def append(self, key: int, cookie: int, payload: bytes) -> Record:
        payload_size = len(payload)
        if payload_size == 0:
            raise TooLarge("empty payload")
        if payload_size > self.max_object_bytes:
            raise TooLarge(f"{payload_size} bytes exceeds max object size")

        record_size = RECORD_OVERHEAD + payload_size
        with self._lock:
            if not self.writable:
                raise VolumeReadOnly(f"volume {self.volume_id} has a damaged tail")
            if self.index and self.size + record_size > self.max_volume_bytes:
                raise VolumeFull(f"volume {self.volume_id} is full")
            if key in self.index:
                raise WriteFailed("duplicate key in volume")

            offset = self.size
            blob = (
                HEADER.pack(cookie, key, 0, 0, payload_size)
                + payload
                + FOOTER.pack(payload_size, cookie)
            )

            written = 0
            view = memoryview(blob)
            try:
                while written < len(blob):
                    n = os.pwrite(self.fd, view[written:], offset + written)
                    if n <= 0:
                        raise OSError("write returned 0")
                    written += n
                if self.fsync_on_write:
                    os.fsync(self.fd)
            except OSError as exc:
                # put the file back where it was; a half record must not stay
                try:
                    os.ftruncate(self.fd, offset)
                except OSError:
                    log.exception("volume %d: truncate after failed append", self.volume_id)
                raise WriteFailed(str(exc)) from exc

            self.size += written
            record = Record(offset, payload_size, cookie, key, 0)
            self.index[key] = record
            self.by_offset[offset] = record
            return record

    def tombstone(self, offset: int) -> None:
        """Flip the deleted bit in place. Idempotent."""
        with self._lock:
            if offset < 0 or offset + HEADER_SIZE > self.size:
                raise Gone(f"offset {offset} outside volume")
            os.pwrite(self.fd, bytes([FLAG_DELETED]), offset + 20)
            record = self.by_offset.get(offset)
            if record is not None:
                updated = Record(record.offset, record.size, record.cookie,
                                 record.key, record.flags | FLAG_DELETED)
                self.by_offset[offset] = updated
                # keep the key index in step, or deleted records keep counting
                # as live in /stats
                self.index[updated.key] = updated

    # -- read path ---------------------------------------------------------

    def read(self, offset: int, size: int, expected_key: int, expected_cookie: int) -> bytes:
        header = pread_all(self.fd, HEADER_SIZE, offset)
        if len(header) != HEADER_SIZE:
            raise Gone(f"no header at offset {offset}")

        cookie, key, _alt, flags, payload_size = HEADER.unpack(header)

        if flags & FLAG_DELETED:
            raise Gone("record is tombstoned")
        if cookie != expected_cookie:
            raise Gone("cookie mismatch")
        if key != expected_key:
            raise Gone("key mismatch")
        if payload_size != size:
            raise Corrupt(f"directory says {size} bytes, record says {payload_size}")

        body = pread_all(self.fd, size + FOOTER_SIZE, offset + HEADER_SIZE)
        if len(body) != size + FOOTER_SIZE:
            raise Corrupt("short read: record extends past end of volume")

        payload = body[:size]
        footer_size, footer_cookie = FOOTER.unpack(body[size:])
        if footer_size != size or footer_cookie != cookie:
            raise Corrupt("footer does not match header")

        return payload

    # -- reporting ---------------------------------------------------------

    def stats(self) -> dict:
        deleted = sum(1 for r in self.index.values() if r.deleted)
        return {
            "volume_id": self.volume_id,
            "path": str(self.path),
            "records": len(self.index) - deleted,
            "deleted": deleted,
            "bytes": self.size,
            "writable": self.writable,
        }


class VolumeStore:
    """All volumes on this node, plus the current one to append to."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.dir = cfg.volume_dir
        self._volumes: dict[int, Volume] = {}
        self._current: Volume | None = None
        self._lock = threading.Lock()

    def open(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(self.dir.glob("volume_*.dat"))
        for path in existing:
            try:
                volume_id = int(path.stem.split("_")[1])
            except (IndexError, ValueError):
                log.warning("ignoring unexpected file %s", path)
                continue
            volume = self._new_volume(volume_id)
            volume.open()
            self._volumes[volume_id] = volume

        if self._volumes:
            self._current = self._volumes[max(self._volumes)]
        else:
            self._current = self._new_volume(self.cfg.volume_id)
            self._current.open()
            self._volumes[self._current.volume_id] = self._current

        log.info("store open: %d volume(s), current=%d",
                 len(self._volumes), self._current.volume_id)

    def _new_volume(self, volume_id: int) -> Volume:
        path = self.dir / f"volume_{volume_id:03d}.dat"
        return Volume(path, volume_id, self.cfg.max_volume_bytes,
                      self.cfg.max_object_bytes, self.cfg.fsync_on_write)

    def append(self, key: int, cookie: int, payload: bytes) -> tuple[int, Record]:
        with self._lock:
            assert self._current is not None
            try:
                return self._current.volume_id, self._current.append(key, cookie, payload)
            except (VolumeFull, VolumeReadOnly):
                # roll forward, then write there. Never spans volumes, and an
                # offset is never reused once a volume has retired.
                next_id = self._current.volume_id + 1
                volume = self._new_volume(next_id)
                volume.open()
                self._volumes[next_id] = volume
                self._current = volume
                log.warning("rolled over to volume %d", next_id)
                return next_id, volume.append(key, cookie, payload)

    def read(self, volume_id: int, offset: int, size: int,
             expected_key: int, expected_cookie: int) -> bytes:
        volume = self._volumes.get(volume_id)
        if volume is None:
            raise Gone(f"volume {volume_id} is not on this node")
        return volume.read(offset, size, expected_key, expected_cookie)

    def tombstone(self, volume_id: int, offset: int) -> None:
        volume = self._volumes.get(volume_id)
        if volume is None:
            raise Gone(f"volume {volume_id} is not on this node")
        volume.tombstone(offset)

    def stats(self) -> dict:
        if self._current is None:
            return {"volumes": [], "current": None, "records": 0, "bytes": 0}
        per_volume = [v.stats() for _, v in sorted(self._volumes.items())]
        return {
            "current": self._current.volume_id,
            "volumes": per_volume,
            "records": sum(v["records"] for v in per_volume),
            "bytes": sum(v["bytes"] for v in per_volume),
        }

    def close(self) -> None:
        for volume in self._volumes.values():
            volume.close()
        self._volumes.clear()
        self._current = None
