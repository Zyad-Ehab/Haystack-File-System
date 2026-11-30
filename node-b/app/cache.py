"""Blob cache: Redis in front of pread, with a circuit breaker.

A dead cache must degrade to "slower", never to "down". On a connection error
we stop talking to Redis for a few seconds instead of paying the connect
timeout on every request, and reads fall through to disk.

Hit/miss counters are per-process. Incrementing Redis on every read would
double the round trips just to count them, and FLUSHALL during a cold-cache
benchmark would erase the numbers we are trying to collect.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from redis.asyncio import Redis
from redis.exceptions import RedisError

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from config import Config

log = logging.getLogger("haystack.cache")

BREAKER_SECONDS = 5.0


class BlobCache:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.ttl = cfg.blob_cache_ttl
        self.max_bytes = cfg.blob_cache_max_bytes
        self._client: Redis | None = None
        self._down_until = 0.0
        self._hits = 0
        self._misses = 0
        self._skipped = 0
        self._errors = 0

    async def connect(self) -> None:
        self._client = Redis.from_url(self.cfg.redis_url, decode_responses=False)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- breaker -----------------------------------------------------------

    def _available(self) -> bool:
        return self._client is not None and time.monotonic() >= self._down_until

    def _trip(self, exc: Exception) -> None:
        self._down_until = time.monotonic() + BREAKER_SECONDS
        self._errors += 1
        log.warning("redis unavailable, falling through to disk for %.0fs: %s",
                    BREAKER_SECONDS, exc)

    # -- data path ---------------------------------------------------------

    async def get(self, photo_id: str) -> bytes | None:
        if not self._available():
            self._skipped += 1
            return None
        try:
            value = await self._client.get(f"blob:{photo_id}")
        except RedisError as exc:
            self._trip(exc)
            return None
        if value is None:
            self._misses += 1
            return None
        self._hits += 1
        return value

    async def put(self, photo_id: str, payload: bytes) -> None:
        if len(payload) > self.max_bytes:
            self._skipped += 1
            return
        if not self._available():
            return
        try:
            await self._client.set(f"blob:{photo_id}", payload, ex=self.ttl)
        except RedisError as exc:
            self._trip(exc)

    async def drop(self, photo_id: str) -> None:
        if not self._available():
            return
        try:
            await self._client.delete(f"blob:{photo_id}")
        except RedisError as exc:
            self._trip(exc)

    # -- reporting ---------------------------------------------------------

    def stats(self) -> dict:
        total = self._hits + self._misses
        return {
            "hit": self._hits,
            "miss": self._misses,
            "skipped": self._skipped,
            "errors": self._errors,
            "hit_ratio": round(self._hits / total, 4) if total else None,
            "available": self._available(),
        }

    async def health(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(await self._client.ping())
        except RedisError:
            return False
