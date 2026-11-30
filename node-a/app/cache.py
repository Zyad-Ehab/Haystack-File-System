"""Directory cache (cache-aside) in front of Mongo.

Same shape as the blob cache: JSON values, a TTL, a breaker so a dead Redis
degrades instead of failing the request, and per-process counters.

Only positive results are cached. Caching misses needs a negative-TTL policy
plus delete-time invalidation we do not have, and the failure mode (a bot
hammering random ids) is cheaper to eat than to get wrong.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING

from redis.asyncio import Redis
from redis.exceptions import RedisError

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from config import Config

log = logging.getLogger("haystack.dircache")

BREAKER_SECONDS = 5.0


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {type(value)!r}")


class DirectoryCache:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.ttl = cfg.dir_cache_ttl
        self._client: Redis | None = None
        self._down_until = 0.0
        self._hits = 0
        self._misses = 0
        self._errors = 0

    async def connect(self) -> None:
        self._client = Redis.from_url(self.cfg.redis_url, decode_responses=False)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _available(self) -> bool:
        return self._client is not None and time.monotonic() >= self._down_until

    def _trip(self, exc: Exception) -> None:
        self._down_until = time.monotonic() + BREAKER_SECONDS
        self._errors += 1
        log.warning("directory cache unavailable for %.0fs: %s", BREAKER_SECONDS, exc)

    async def get(self, photo_id: str) -> dict | None:
        if not self._available():
            return None
        try:
            raw = await self._client.get(f"dir:{photo_id}")
        except RedisError as exc:
            self._trip(exc)
            return None
        if raw is None:
            self._misses += 1
            return None
        self._hits += 1
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            log.warning("dropping malformed cache entry for %s", photo_id)
            await self.drop(photo_id)
            return None

    async def set(self, photo_id: str, doc: dict) -> None:
        if not self._available():
            return
        try:
            payload = json.dumps(doc, default=_json_default, separators=(",", ":"))
            await self._client.set(f"dir:{photo_id}", payload, ex=self.ttl)
        except (RedisError, TypeError) as exc:
            self._trip(exc)

    async def drop(self, photo_id: str) -> None:
        if not self._available():
            return
        try:
            await self._client.delete(f"dir:{photo_id}")
        except RedisError as exc:
            self._trip(exc)

    def stats(self) -> dict:
        total = self._hits + self._misses
        return {
            "hit": self._hits,
            "miss": self._misses,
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
