# 02 — API contract

Every path below is a promise. Implement exactly these; the tests and the demo
script in `scripts/` assume them.

Error body, everywhere:

```json
{ "error": { "code": "not_found", "message": "photo 9f2c... does not exist" } }
```

`code` is a stable machine string; `message` is for humans and may change.

## Node A — public surface (through NGINX, port 80)

### `POST /api/photos`

Multipart form, field name **`file`**. One file per request.

```bash
curl -i -F file=@sample.jpg http://localhost/api/photos
```

**201 Created**

```json
{
  "id": "9f2c8a1b4e6d4c0fa3b5e7d9c1f20014",
  "url": "/api/photos/9f2c8a1b4e6d4c0fa3b5e7d9c1f20014",
  "content_type": "image/jpeg",
  "byte_size": 204800,
  "created_at": "2026-11-30T10:00:00Z",
  "location": { "volume_id": 1, "offset": 4096, "size": 204800 }
}
```

`location` is exposure on purpose — it makes the haystack visible in the demo.
Include it.

| Status | When |
|---|---|
| 201 | stored |
| 400 | missing `file`, empty body, not a supported image (sniffed) |
| 413 | larger than `MAX_UPLOAD_BYTES` |
| 503 | store node unreachable, or Mongo down |
| 502 | store node returned a malformed/short write |

Validation order: size → content type (`image/jpeg|png|gif|webp` or sniff magic
bytes) → write blob → write metadata → populate cache. Never write metadata
before the blob lands.

Not idempotent: a client retry after a timeout creates a second object. Accepted;
see trade-offs. `X-Request-Id` dedupe is the fix and is out of scope.

### `GET /api/photos/{id}`

Returns the bytes with:

```
Content-Type: image/jpeg
Content-Length: 204800
ETag: "e3b0c442"                       # first 8 hex of sha256
Cache-Control: public, max-age=3600
Accept-Ranges: none
X-Cache-Dir: HIT|MISS                   # debug header, strip in production
X-Cache-Blob: HIT|MISS
X-Volume: 1
X-Offset: 4096
```

If `If-None-Match` matches the ETag → **304**, empty body. Cheap, and it is the
one HTTP feature that makes the browser behave like a CDN edge.

No `Range` support. Videos would need it; photos do not. `Accept-Ranges: none`
is honest.

| Status | When |
|---|---|
| 200 | served |
| 304 | ETag match |
| 404 | unknown id, or tombstoned record (cookie/flags mismatch) |
| 502 | store node up but returned a corrupt/short record |
| 503 | store node unreachable |

### `GET /api/photos?limit=50&cursor=<created_at|id>`

Gallery listing. Metadata only, newest first, default `limit=50`, max 200.
Response:

```json
{ "items": [ { "id": "...", "url": "...", "content_type": "...", "byte_size": 0, "created_at": "..." } ],
  "next_cursor": "eyJ0IjoiMjAyNi0xMS0zMFQwOTo1OTowMFoiLCJpZCI6Ijk..." }
```

Cursor is opaque to the client (base64 JSON, not meant to be parsed); keyset
pagination, not `skip`, so deep pages stay fast. A cursor the server did not issue
is a **400 `bad_cursor`**. `next_cursor` is `null` on the last page.

### `GET /api/photos/{id}/meta`

Metadata only, no bytes, no store call. Useful for the demo and for tests that
must not warm the blob cache.

```json
{ "id": "9f2c...", "url": "/api/photos/9f2c...", "content_type": "image/jpeg",
  "byte_size": 204800, "created_at": "2026-11-30T10:00:00Z",
  "location": { "volume_id": 1, "offset": 4096, "size": 204800 },
  "etag": "e3b0c442", "cache": { "directory": "HIT" } }
```

### `GET /healthz`

```json
{ "status": "ok", "mongo": "ok", "redis": "ok", "store": "ok" }
```

A **hard** dependency down (Mongo, or the store unreachable) → **503** with that
field set to `"down"`. A **cache** down is not an outage: the response is 200
with `"status": "degraded"` and the affected field set to `"down"`. Node B's own
health is passed through, so stopping B's Redis yields:

```json
{ "status": "degraded", "mongo": "ok", "redis": "ok",
  "store": "degraded", "store_redis": "down" }
```

NGINX hits this too; keep it cheap (3s read timeout at the proxy, Mongo's ping
bounded at 1.5s).

### `GET /stats`

```json
{ "directory": { "hit": 1200, "miss": 44, "errors": 0, "hit_ratio": 0.9645, "available": true },
  "blob":      { "hit": 1180, "miss": 64, "skipped": 12, "errors": 0,
                 "hit_ratio": 0.9486, "available": true },
  "objects":   1244,
  "bytes_served": 254828800,
  "uptime_s": 900,
  "store": { "volume_id": 1, "volume_bytes": 812345678, "records": 1244 } }
```

`blob` is fetched from Node B's `/stats` and passed through; do not double-count.
Counters are per-process and reset when a service restarts (both run one worker).

## Node B — internal surface (port 8001, never proxied)

All requests require `X-Store-Token: <STORE_TOKEN>`. Mismatch → **401**, compare
with `hmac.compare_digest`, and do not log the token.

### `POST /internal/blobs`

Body is the raw file. Headers:

```
X-Photo-Id: 9f2c8a1b4e6d4c0fa3b5e7d9c1f20014
Content-Type: image/jpeg
```

**201**

```json
{ "volume_id": 1, "offset": 4096, "size": 204800, "cookie": "8f3a91c4d7e20b56" }
```

The store also populates `blob:{photo_id}` before returning, so the very first
read after upload is warm. That is the write-through choice; note it.

| Status | When |
|---|---|
| 201 | appended and fsynced (if enabled) |
| 400 | missing header, empty body, invalid id/length |
| 401 | bad token |
| 413 | payload larger than `MAX_OBJECT_BYTES` |
| 502 | the append did not complete |
| 507 | no volume can take the object (normally the store rolls to a new file) |

### `GET /internal/blobs/{volume_id}/{offset}/{size}/{cookie}`

`cookie` is 16 hex chars. Returns raw bytes with `Content-Type` from... nothing —
the store does not know it. Return `application/octet-stream`; Node A sets the
real type from Mongo.

| Status | When |
|---|---|
| 200 | verified and returned |
| 400 | bad token format, invalid volume/offset/size |
| 401 | bad token |
| 404 | tombstoned, or `cookie`/`key` mismatch, or offset beyond EOF |
| 409 | header/footer disagreement, or directory `size` disagrees with the record |

Distinguish 404 from 409 deliberately: 404 means "not this object", 409 means
"the file is damaged". The demo uses both.

### `DELETE /internal/blobs/{volume_id}/{offset}`

Flips the tombstone bit in place. Idempotent: deleting twice is 204 twice.

### `GET /healthz`, `GET /stats` (Node B)

`/healthz` is unauthenticated (a health probe) and returns 200 even when Redis is
down:

```json
{ "status": "degraded", "redis": "down", "volume_id": 1, "records": 1244 }
```

`/stats` requires the token and adds volume detail:

```json
{ "status": "ok", "volume_id": 1, "volume_bytes": 812345678, "records": 1244,
  "volumes": [ { "volume_id": 1, "records": 1244, "deleted": 3, "bytes": 812345678,
                 "writable": true } ],
  "blob": { "hit": 1180, "miss": 64, "hit_ratio": 0.9486 },
  "uptime_s": 900 }
```

## Timeouts and retries

| Hop | Connect | Read | Retry |
|---|---|---|---|
| nginx → directory-api | 2s | 5s | none |
| directory-api → store (GET) | 1s | 3s | **one**, only on connection errors, never on 4xx/5xx |
| directory-api → store (POST) | 1s | 10s | none (not idempotent) |

A retried `GET` is safe because reads are pure. A retried `POST` appends a second
copy — so we do not. That asymmetry is the whole reason both timeouts are listed
separately.

## Headers NGINX must forward

`Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`. The app returns
relative URLs (`/api/photos/{id}`), so the browser resolves them against whatever
origin it reached — including HTTPS later — without code changes.
