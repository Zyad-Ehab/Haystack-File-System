"""The directory: object id -> physical address.

Mongo holds the authoritative mapping. Everything above this module treats it
as a dictionary with a paging method; if we ever outgrow a single node, only
this file changes.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from motor.motor_asyncio import AsyncIOMotorClient

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from config import Config

log = logging.getLogger("haystack.directory")


def encode_cursor(doc: dict) -> str:
    created = doc["created_at"]
    if isinstance(created, datetime):
        created = created.isoformat()
    raw = json.dumps({"t": created, "id": doc["_id"]}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    padded = cursor + "=" * (-len(cursor) % 4)
    raw = json.loads(base64.urlsafe_b64decode(padded))
    return datetime.fromisoformat(raw["t"]), raw["id"]


class Directory:
    def __init__(self, cfg: Config) -> None:
        # 1.5s server selection: long enough for a busy Mongo, short enough that
        # /healthz still answers before nginx's 3s read timeout.
        self.client = AsyncIOMotorClient(cfg.mongo_uri, serverSelectionTimeoutMS=1500)
        self.db = self.client[cfg.mongo_db]
        self.photos = self.db["photos"]

    async def ensure_indexes(self) -> None:
        """Idempotent, and cheap. Makes the app safe even if init.js never ran."""
        await self.photos.create_index([("created_at", -1), ("_id", -1)], name="gallery")
        await self.photos.create_index([("volume_id", 1), ("offset", 1)],
                                       name="volume_offset", unique=True)
        await self.photos.create_index([("cookie", 1)], name="cookie")

    async def close(self) -> None:
        self.client.close()

    async def ping(self) -> bool:
        try:
            await asyncio.wait_for(self.client.admin.command("ping"), timeout=1.5)
            return True
        except Exception as exc:  # noqa: BLE001 - any failure is "down"
            log.warning("mongo ping failed: %s", exc)
            return False

    # -- reads -------------------------------------------------------------

    async def get(self, photo_id: str) -> dict[str, Any] | None:
        return await self.photos.find_one({"_id": photo_id})

    async def page(self, limit: int, cursor: str | None) -> tuple[list[dict], str | None]:
        query: dict[str, Any] = {}
        if cursor:
            created, last_id = decode_cursor(cursor)
            query = {
                "$or": [
                    {"created_at": {"$lt": created}},
                    {"created_at": created, "_id": {"$lt": last_id}},
                ]
            }

        docs = await (
            self.photos.find(query)
            .sort([("created_at", -1), ("_id", -1)])
            .limit(limit + 1)
            .to_list(length=limit + 1)
        )

        has_more = len(docs) > limit
        docs = docs[:limit]
        next_cursor = encode_cursor(docs[-1]) if has_more and docs else None
        return docs, next_cursor

    async def count(self) -> int:
        try:
            return await self.photos.count_documents({})
        except Exception:  # noqa: BLE001
            return -1

    # -- writes ------------------------------------------------------------

    async def create(self, doc: dict[str, Any]) -> None:
        await self.photos.insert_one(doc)

    async def delete(self, photo_id: str) -> dict[str, Any] | None:
        return await self.photos.find_one_and_delete({"_id": photo_id})


def valid_cursor(cursor: str | None) -> bool:
    if not cursor:
        return False
    try:
        decode_cursor(cursor)
        return True
    except (ValueError, KeyError, TypeError, binascii.Error, json.JSONDecodeError):
        return False
