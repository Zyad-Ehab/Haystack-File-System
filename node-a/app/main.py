"""Front-end API: upload, resolve, serve, delete.

Flow for a read: directory cache -> Mongo -> store. Flow for a write: store
first, then Mongo. The ordering is deliberate; see docs/04-tradeoffs.md (D5).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated

import imaging
from cache import DirectoryCache
from config import load
from directory import Directory, valid_cursor
from fastapi import FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError
from serialize import iso as _iso
from store_client import (
    StoreClient,
    StoreCorrupt,
    StoreError,
    StoreFull,
    StoreGone,
    StoreTooLarge,
    StoreUnreachable,
)

log = logging.getLogger("haystack.api")
STARTED = time.monotonic()
PHOTO_ID_RE = re.compile(r"^[0-9a-f]{32}$")
CACHE_CONTROL = "public, max-age=3600"


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load()
    logging.basicConfig(
        level=cfg.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
    )

    directory = Directory(cfg)
    await directory.ensure_indexes()
    cache = DirectoryCache(cfg)
    await cache.connect()
    store = StoreClient(cfg)

    app.state.cfg = cfg
    app.state.directory = directory
    app.state.cache = cache
    app.state.store = store
    app.state.bytes_served = 0
    log.info("api ready: %s", cfg.describe())

    try:
        yield
    finally:
        await store.close()
        await cache.close()
        await directory.close()
        log.info("api stopped")


app = FastAPI(
    title="haystack directory",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


# -- errors ----------------------------------------------------------------

def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@app.exception_handler(HTTPException)
async def _http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        return JSONResponse({"error": detail}, status_code=exc.status_code)
    return _error(exc.status_code, "http_error", str(detail))


@app.exception_handler(RequestValidationError)
async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return _error(422, "validation_error", exc.errors()[0].get("msg", "invalid request"))


@app.exception_handler(PyMongoError)
async def _mongo_error(_request: Request, exc: PyMongoError) -> JSONResponse:
    """A dead directory is an outage, not a 500 with an HTML body.

    Upload already catches its own insert failure (the blob is orphaned, which is
    a different story); this covers list/get/delete during a Mongo outage.
    """
    log.error("directory unavailable: %s", exc)
    return _error(503, "directory_unavailable", "metadata store is unavailable")


# -- helpers ---------------------------------------------------------------

def _public(doc: dict) -> dict:
    return {
        "id": doc["_id"],
        "url": f"/api/photos/{doc['_id']}",
        "content_type": doc["content_type"],
        "byte_size": doc["byte_size"],
        "created_at": _iso(doc["created_at"]),
    }


def _location(doc: dict) -> dict:
    return {
        "volume_id": doc["volume_id"],
        "offset": doc["offset"],
        "size": doc["size"],
    }


async def _load(request: Request, photo_id: str) -> tuple[dict | None, str]:
    """Return (doc, 'HIT'|'MISS') for the directory lookup."""
    if not PHOTO_ID_RE.match(photo_id):
        return None, "MISS"

    cache: DirectoryCache = request.app.state.cache
    cached = await cache.get(photo_id)
    if cached is not None:
        return cached, "HIT"

    doc = await request.app.state.directory.get(photo_id)
    if doc is not None:
        await cache.set(photo_id, doc)
    return doc, "MISS"


# -- routes ----------------------------------------------------------------

@app.post("/api/photos", status_code=201)
async def upload(request: Request, file: Annotated[UploadFile, File()]) -> JSONResponse:
    cfg = request.app.state.cfg

    # bounded read: never buffer more than the limit plus one byte
    data = await file.read(cfg.max_upload_bytes + 1)
    if not data:
        raise HTTPException(400, {"code": "empty_file", "message": "uploaded file is empty"})
    if len(data) > cfg.max_upload_bytes:
        raise HTTPException(413, {"code": "too_large", "message": "file exceeds MAX_UPLOAD_BYTES"})

    content_type = imaging.sniff(data)
    if content_type is None:
        raise HTTPException(
            400,
            {"code": "unsupported_media", "message": "expected a JPEG, PNG, GIF or WebP image"},
        )

    photo_id = uuid.uuid4().hex
    sha256 = hashlib.sha256(data).hexdigest()
    store: StoreClient = request.app.state.store

    try:
        address = await store.put_blob(photo_id, data, content_type)
    except StoreTooLarge as exc:
        raise HTTPException(413, {"code": "too_large", "message": str(exc)}) from exc
    except StoreFull as exc:
        raise HTTPException(507, {"code": "volume_full", "message": str(exc)}) from exc
    except StoreCorrupt as exc:
        raise HTTPException(502, {"code": "bad_store_write", "message": str(exc)}) from exc
    except StoreUnreachable as exc:
        raise HTTPException(503, {"code": "store_unavailable", "message": str(exc)}) from exc

    doc = {
        "_id": photo_id,
        "volume_id": address["volume_id"],
        "offset": address["offset"],
        "size": address["size"],
        "cookie": address["cookie"],
        "content_type": content_type,
        "sha256": sha256,
        "byte_size": len(data),
        "created_at": datetime.now(UTC),
        "deleted": False,
    }

    try:
        await request.app.state.directory.create(doc)
    except Exception as exc:  # noqa: BLE001
        # The blob is written but unreachable: an orphan. Log loudly, tell the
        # client the truth, and let a future GC reclaim it.
        log.exception("metadata insert failed for %s (orphaned blob)", photo_id)
        raise HTTPException(
            503,
            {"code": "directory_unavailable", "message": "metadata write failed; object was not indexed"},
        ) from exc

    await request.app.state.cache.set(photo_id, doc)

    body = _public(doc)
    body["location"] = _location(doc)
    return JSONResponse(body, status_code=201)


@app.get("/api/photos")
async def list_photos(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> JSONResponse:
    if cursor and not valid_cursor(cursor):
        raise HTTPException(400, {"code": "bad_cursor", "message": "cursor is not one we issued"})

    docs, next_cursor = await request.app.state.directory.page(limit, cursor)
    return JSONResponse(
        {
            "items": [_public(doc) for doc in docs],
            "next_cursor": next_cursor,
        }
    )


@app.get("/api/photos/{photo_id}")
async def get_photo(
    request: Request,
    photo_id: str,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    if not PHOTO_ID_RE.match(photo_id):
        raise HTTPException(404, {"code": "not_found", "message": "no such photo"})

    doc, dir_state = await _load(request, photo_id)
    if doc is None:
        raise HTTPException(404, {"code": "not_found", "message": "no such photo"})

    etag = '"' + doc["sha256"][:8] + '"'
    if if_none_match and if_none_match.strip() == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": CACHE_CONTROL})

    try:
        payload, blob_state = await request.app.state.store.get_blob(doc)
    except StoreGone as exc:
        # directory says it exists, store disagrees: stale row or tombstone
        raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc
    except StoreCorrupt as exc:
        raise HTTPException(502, {"code": "corrupt_record", "message": str(exc)}) from exc
    except StoreUnreachable as exc:
        raise HTTPException(503, {"code": "store_unavailable", "message": str(exc)}) from exc

    request.app.state.bytes_served += len(payload)

    return Response(
        content=payload,
        media_type=doc["content_type"],
        headers={
            "ETag": etag,
            "Cache-Control": CACHE_CONTROL,
            "Accept-Ranges": "none",
            "X-Cache-Dir": dir_state,
            "X-Cache-Blob": blob_state or "MISS",
            "X-Volume": str(doc["volume_id"]),
            "X-Offset": str(doc["offset"]),
        },
    )


@app.get("/api/photos/{photo_id}/meta")
async def photo_meta(request: Request, photo_id: str) -> JSONResponse:
    doc, dir_state = await _load(request, photo_id)
    if doc is None:
        raise HTTPException(404, {"code": "not_found", "message": "no such photo"})

    body = _public(doc)
    body["location"] = _location(doc)
    body["etag"] = doc["sha256"][:8]
    body["cache"] = {"directory": dir_state}
    return JSONResponse(body)


@app.delete("/api/photos/{photo_id}", status_code=204)
async def delete_photo(request: Request, photo_id: str) -> Response:
    doc = await request.app.state.directory.delete(photo_id)
    if doc is None:
        raise HTTPException(404, {"code": "not_found", "message": "no such photo"})

    # Unreachable beats perfect: the directory row is already gone, so a failed
    # tombstone leaks bytes but cannot resurrect the object. Log, do not fail.
    results = await asyncio.gather(
        request.app.state.store.tombstone(doc["volume_id"], doc["offset"]),
        request.app.state.store.drop_cache(photo_id),
        request.app.state.cache.drop(photo_id),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, Exception):
            log.warning("partial delete for %s: %s", photo_id, result)

    return Response(status_code=204)


@app.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    directory: Directory = request.app.state.directory
    cache: DirectoryCache = request.app.state.cache
    store: StoreClient = request.app.state.store

    mongo_ok, redis_ok, store_health = await asyncio.gather(
        directory.ping(),
        cache.health(),
        _store_health(store),
    )

    store_reachable = store_health is not None
    store_degraded = store_reachable and store_health.get("status") != "ok"

    body = {
        "status": "ok",
        "mongo": "ok" if mongo_ok else "down",
        "redis": "ok" if redis_ok else "down",
        "store": "degraded" if store_degraded else ("ok" if store_reachable else "down"),
    }
    if store_degraded:
        # B still serves from disk; only its cache is out
        body["store_redis"] = store_health.get("redis", "unknown")

    if not mongo_ok or not store_reachable:
        body["status"] = "down"
        return JSONResponse(body, status_code=503)
    if not redis_ok or store_degraded:
        body["status"] = "degraded"
    return JSONResponse(body)


async def _store_health(store: StoreClient) -> dict | None:
    try:
        return await asyncio.wait_for(store.health(), timeout=2.0)
    except (TimeoutError, StoreError):
        return None


@app.get("/stats")
async def stats(request: Request) -> JSONResponse:
    directory: Directory = request.app.state.directory
    store: StoreClient = request.app.state.store

    store_stats = await store.stats() or {}
    return JSONResponse(
        {
            "directory": request.app.state.cache.stats(),
            "blob": store_stats.get("blob", {}),
            "objects": await directory.count(),
            "bytes_served": request.app.state.bytes_served,
            "uptime_s": round(time.monotonic() - STARTED, 1),
            "store": {
                "volume_id": store_stats.get("volume_id"),
                "volume_bytes": store_stats.get("volume_bytes"),
                "records": store_stats.get("records"),
            },
        }
    )


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex[:16]
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    elapsed_ms = (time.perf_counter() - started) * 1000
    if request.url.path.startswith("/api/"):
        log.debug("%s %s -> %d in %.1fms", request.method, request.url.path,
                  response.status_code, elapsed_ms)
    return response
