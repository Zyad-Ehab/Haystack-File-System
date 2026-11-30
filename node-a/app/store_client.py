"""HTTP client for the object store on Node B.

This is the only module in Node A that knows the store speaks HTTP. Reads get
one retry on a *connection* error, because reads are pure and repeating one is
safe. Writes never retry: a repeated append would create a second copy of the
object with a different cookie.
"""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:  # pragma: no cover - import for typing only
    from config import Config

log = logging.getLogger("haystack.storeclient")


class StoreError(Exception):
    """Any failure talking to the store."""


class StoreUnreachable(StoreError):
    """Connection refused, timeout, or a 5xx from the store."""


class StoreGone(StoreError):
    """The store says this address is not this object (404)."""


class StoreCorrupt(StoreError):
    """The store found damaged bytes or a disagreeing size (409/416)."""


class StoreRejected(StoreError):
    """The store refused the request outright (400/413/507)."""


class StoreTooLarge(StoreRejected):
    """The store's object size limit is lower than ours (413)."""


class StoreFull(StoreRejected):
    """No volume space left on the store node (507)."""


class StoreClient:
    def __init__(self, cfg: Config) -> None:
        self.base_url = cfg.store_base_url
        self.connect_timeout = cfg.connect_timeout
        self.upload_timeout = cfg.upload_timeout
        self._client = httpx.AsyncClient(
            base_url=cfg.store_base_url,
            headers={"X-Store-Token": cfg.store_token},
            timeout=httpx.Timeout(cfg.read_timeout, connect=cfg.connect_timeout),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )

    async def close(self) -> None:
        await self._client.aclose()

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _message(response: httpx.Response) -> str:
        try:
            body = response.json()
            return body.get("error", {}).get("message") or response.text[:200]
        except (json.JSONDecodeError, ValueError):
            return response.text[:200]

    def _raise_for(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in (200, 201, 204):
            return
        message = self._message(response)
        if status == 404:
            raise StoreGone(message)
        if status in (409, 416):
            raise StoreCorrupt(message)
        if status == 413:
            raise StoreTooLarge(message)
        if status == 507:
            raise StoreFull(message)
        if status in (400,):
            raise StoreRejected(message)
        if status >= 500:
            raise StoreUnreachable(f"store returned {status}: {message}")
        raise StoreError(f"unexpected store status {status}: {message}")

    async def _get(self, url: str, **kwargs) -> httpx.Response:
        try:
            return await self._client.get(url, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError):
            log.warning("retrying GET %s after connection error", url)
            try:
                return await self._client.get(url, **kwargs)
            except httpx.HTTPError as exc:
                raise StoreUnreachable(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise StoreUnreachable(str(exc)) from exc

    # -- operations --------------------------------------------------------

    async def put_blob(self, photo_id: str, payload: bytes, content_type: str) -> dict:
        try:
            response = await self._client.post(
                "/internal/blobs",
                content=payload,
                headers={"X-Photo-Id": photo_id, "Content-Type": content_type},
                # an upload may be 20 MiB; the read timeout is for metadata
                timeout=httpx.Timeout(self.upload_timeout, connect=self.connect_timeout),
            )
        except httpx.HTTPError as exc:
            raise StoreUnreachable(str(exc)) from exc
        self._raise_for(response)
        return response.json()

    async def get_blob(self, doc: dict) -> tuple[bytes, str | None]:
        url = (
            f"/internal/blobs/{doc['volume_id']}/{doc['offset']}"
            f"/{doc['size']}/{doc['cookie']}"
        )
        response = await self._get(url, headers={"X-Photo-Id": doc["_id"]})
        self._raise_for(response)
        return response.content, response.headers.get("X-Cache")

    async def tombstone(self, volume_id: int, offset: int) -> None:
        try:
            response = await self._client.delete(f"/internal/blobs/{volume_id}/{offset}")
        except httpx.HTTPError as exc:
            raise StoreUnreachable(str(exc)) from exc
        if response.status_code == 404:
            return  # already gone; deletion is idempotent
        self._raise_for(response)

    async def drop_cache(self, photo_id: str) -> None:
        try:
            await self._client.delete(f"/internal/cache/{photo_id}")
        except httpx.HTTPError as exc:
            raise StoreUnreachable(str(exc)) from exc

    async def stats(self) -> dict | None:
        try:
            response = await self._client.get("/stats")
            self._raise_for(response)
            return response.json()
        except StoreError:
            return None
        except httpx.HTTPError:
            return None

    async def health(self) -> dict | None:
        """The store's own health body, or None when it did not answer.

        Node B reports `degraded` (200) when only its cache is down, because it
        still serves from disk. Node A passes that through instead of flattening
        it to a boolean.
        """
        try:
            response = await self._client.get("/healthz")
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None
