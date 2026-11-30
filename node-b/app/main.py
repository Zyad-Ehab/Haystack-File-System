"""Object store HTTP surface.

Deliberately small: append a blob, read a blob by physical address, tombstone
one, report stats. Nothing here knows what a photo is, which is what lets it
stay a byte store.

Never exposed to clients: NGINX returns 404 for /internal/, and every route
requires the shared token anyway.
"""
from __future__ import annotations

import hmac
import logging
import time
from contextlib import asynccontextmanager
from typing import Annotated

from cache import BlobCache
from config import load
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from keys import cookie_from_hex, cookie_hex, key_for, new_cookie, valid_photo_id
from starlette.concurrency import run_in_threadpool
from volume import (
    Corrupt,
    Gone,
    TooLarge,
    VolumeFull,
    VolumeStore,
    WriteFailed,
)

log = logging.getLogger("haystack.store")
STARTED = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load()
    logging.basicConfig(
        level=cfg.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
    )

    store = VolumeStore(cfg)
    store.open()
    cache = BlobCache(cfg)
    await cache.connect()

    app.state.cfg = cfg
    app.state.store = store
    app.state.cache = cache
    log.info("store ready: %s", cfg.describe())

    try:
        yield
    finally:
        await cache.close()
        store.close()
        log.info("store stopped")


app = FastAPI(
    title="haystack object store",
    version="1.0.0",
    lifespan=lifespan,
    # internal service: no interactive docs to expose by accident
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@app.exception_handler(HTTPException)
async def _http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        return JSONResponse({"error": detail}, status_code=exc.status_code)
    return _error(exc.status_code, "http_error", str(detail))


async def require_token(
    request: Request,
    x_store_token: Annotated[str | None, Header()] = None,
) -> None:
    expected = request.app.state.cfg.store_token
    if not x_store_token or not hmac.compare_digest(x_store_token, expected):
        raise HTTPException(401, {"code": "unauthorized", "message": "missing or invalid X-Store-Token"})


Token = Annotated[None, Depends(require_token)]
PhotoId = Annotated[str | None, Header(alias="X-Photo-Id")]


@app.post("/internal/blobs", status_code=201)
async def append_blob(
    request: Request,
    _token: Token,
    photo_id: PhotoId = None,
    content_type: Annotated[str | None, Header()] = None,
) -> JSONResponse:
    cfg = request.app.state.cfg

    if not photo_id:
        raise HTTPException(400, {"code": "missing_photo_id", "message": "X-Photo-Id header is required"})
    if not valid_photo_id(photo_id):
        raise HTTPException(400, {"code": "bad_photo_id", "message": "X-Photo-Id must be 32 lowercase hex chars"})

    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > cfg.max_object_bytes:
                raise HTTPException(413, {"code": "too_large", "message": "payload exceeds MAX_OBJECT_BYTES"})
        except ValueError:
            raise HTTPException(400, {"code": "bad_length", "message": "invalid Content-Length"}) from None

    payload = await request.body()
    if not payload:
        raise HTTPException(400, {"code": "empty_body", "message": "payload is empty"})
    if len(payload) > cfg.max_object_bytes:
        raise HTTPException(413, {"code": "too_large", "message": "payload exceeds MAX_OBJECT_BYTES"})

    cookie = new_cookie()
    try:
        volume_id, record = await run_in_threadpool(
            request.app.state.store.append, key_for(photo_id), cookie, payload
        )
    except TooLarge as exc:
        raise HTTPException(416, {"code": "too_large", "message": str(exc)}) from exc
    except VolumeFull as exc:
        raise HTTPException(507, {"code": "volume_full", "message": str(exc)}) from exc
    except (WriteFailed, OSError) as exc:
        raise HTTPException(502, {"code": "write_failed", "message": str(exc)}) from exc

    # write-through: the uploader is the most likely next reader
    await request.app.state.cache.put(photo_id, payload)

    return JSONResponse(
        {
            "volume_id": volume_id,
            "offset": record.offset,
            "size": record.size,
            "cookie": cookie_hex(record.cookie),
        },
        status_code=201,
    )


@app.get("/internal/blobs/{volume_id}/{offset}/{size}/{cookie}")
async def read_blob(
    request: Request,
    volume_id: int,
    offset: int,
    size: int,
    cookie: str,
    _token: Token,
    photo_id: PhotoId = None,
) -> Response:
    cfg = request.app.state.cfg

    if not photo_id or not valid_photo_id(photo_id):
        raise HTTPException(400, {"code": "missing_photo_id", "message": "X-Photo-Id header is required"})
    if volume_id < 1 or offset < 0 or size <= 0 or size > cfg.max_object_bytes:
        raise HTTPException(400, {"code": "bad_address", "message": "invalid volume/offset/size"})
    try:
        expected_cookie = cookie_from_hex(cookie)
    except ValueError as exc:
        raise HTTPException(400, {"code": "bad_cookie", "message": str(exc)}) from exc

    cache = request.app.state.cache
    cached = await cache.get(photo_id)
    if cached is not None:
        return Response(cached, media_type="application/octet-stream",
                        headers={"X-Cache": "HIT"})

    try:
        payload = await run_in_threadpool(
            request.app.state.store.read,
            volume_id, offset, size, key_for(photo_id), expected_cookie,
        )
    except Gone as exc:
        raise HTTPException(404, {"code": "gone", "message": str(exc)}) from exc
    except Corrupt as exc:
        raise HTTPException(409, {"code": "corrupt", "message": str(exc)}) from exc

    await cache.put(photo_id, payload)
    return Response(payload, media_type="application/octet-stream",
                    headers={"X-Cache": "MISS"})


@app.delete("/internal/blobs/{volume_id}/{offset}", status_code=204)
async def delete_blob(request: Request, volume_id: int, offset: int, _token: Token) -> Response:
    try:
        await run_in_threadpool(request.app.state.store.tombstone, volume_id, offset)
    except Gone as exc:
        raise HTTPException(404, {"code": "gone", "message": str(exc)}) from exc
    return Response(status_code=204)


@app.delete("/internal/cache/{photo_id}", status_code=204)
async def drop_cached_blob(request: Request, photo_id: str, _token: Token) -> Response:
    await request.app.state.cache.drop(photo_id)
    return Response(status_code=204)


@app.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    """200 even when Redis is down: the store still serves from disk."""
    store: VolumeStore = request.app.state.store
    cache: BlobCache = request.app.state.cache
    redis_ok = await cache.health()
    stats = store.stats()
    body = {
        "status": "ok" if redis_ok else "degraded",
        "redis": "ok" if redis_ok else "down",
        "volume_id": stats["current"],
        "records": stats["records"],
    }
    return JSONResponse(body, status_code=200)


@app.get("/stats")
async def stats(request: Request, _token: Token) -> JSONResponse:
    store: VolumeStore = request.app.state.store
    cache: BlobCache = request.app.state.cache
    volume = store.stats()
    return JSONResponse(
        {
            "status": "ok",
            "volume_id": volume["current"],
            "volume_bytes": volume["bytes"],
            "records": volume["records"],
            "volumes": volume["volumes"],
            "blob": cache.stats(),
            "uptime_s": round(time.monotonic() - STARTED, 1),
        }
    )
