"""Object identity helpers.

The store never sees a photo id as a string on the read path: the directory
already resolved it. What travels instead is an 8-byte key derived from the id,
plus the cookie. Deriving the key here, in one place, means the writer and the
reader cannot disagree about the derivation.
"""
from __future__ import annotations

import hashlib
import re
import secrets

PHOTO_ID_RE = re.compile(r"^[0-9a-f]{32}$")
COOKIE_HEX_RE = re.compile(r"^[0-9a-f]{16}$")


def key_for(photo_id: str) -> int:
    """First 8 bytes of sha256(photo_id), big endian.

    Collision probability at 10^6 objects is about 2.7e-8. If a deployment ever
    outgrows that, widen the field and re-derive; do not truncate further.
    """
    digest = hashlib.sha256(photo_id.encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big")


def new_cookie() -> int:
    return secrets.randbits(64)


def cookie_hex(cookie: int) -> str:
    return f"{cookie:016x}"


def cookie_from_hex(value: str) -> int:
    if not COOKIE_HEX_RE.match(value):
        raise ValueError("cookie must be 16 lowercase hex characters")
    return int(value, 16)


def valid_photo_id(value: str) -> bool:
    return bool(PHOTO_ID_RE.match(value))
