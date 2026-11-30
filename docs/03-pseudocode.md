# 03 — Pseudocode

Write the code from this. Signatures, order of operations, and the edge cases that
will bite you. Nothing here is literal source; naming is yours.

Suggested order — each step is demoable before the next:

1. `node-b/app/volume.py` + a throwaway script that appends and reads back one blob
2. `node-b/app/main.py` (no Redis yet) — `curl` a blob in and out
3. `node-b/app/cache.py` — wrap read/write, watch `/stats` move
4. `node-a/app/directory.py` + Mongo, still calling the store directly
5. `node-a/app/main.py` + NGINX — the real two-machine flow
6. `node-a/app/cache.py` — directory cache, then benchmarks

---

## Node B: `volume.py`

Module-level: `HEADER = Struct("<QQIBI")`, `FOOTER = Struct("<IQ")`,
`HEADER_SIZE = 25`, `FOOTER_SIZE = 12`.

```
class Volume:
    fields: path, fd (O_RDWR|O_CREAT — no O_APPEND), volume_id, size_bytes (int),
            index (dict key -> Record(offset,size,cookie,flags)),
            offset_index (dict offset -> Record),
            writable (bool), lock (threading.Lock)

    open(volume_dir, volume_id):
        path = volume_dir / f"volume_{volume_id:03d}.dat"
        fd = os.open(path, O_RDWR|O_CREAT, 0o640)   # explicit offsets, one writer
        size_bytes = os.fstat(fd).st_size
        scan()

    scan():
        off = 0
        while off + HEADER_SIZE <= size_bytes:
            hdr = pread(fd, HEADER_SIZE, off)          # may be short -> stop
            if len(hdr) != HEADER_SIZE: break
            cookie, key, alt, flags, size = HEADER.unpack(hdr)
            if size > MAX_OBJECT_BYTES: break
            if off + HEADER_SIZE + size + FOOTER_SIZE > size_bytes: break
            foot = pread(fd, FOOTER_SIZE, off + HEADER_SIZE + size)
            if FOOTER.unpack(foot) != (size, cookie): break
            index[key] = Record(off, size, cookie, flags)
            off += HEADER_SIZE + size + FOOTER_SIZE
        if off < size_bytes:
            writable = False        # retire: never truncate, never reuse offsets
            log "unverifiable record at {off}; volume is read-only"
        log "scanned {len(index)} records, {off} of {size_bytes} bytes"

    append(key, cookie, payload) -> Record:
        with lock:                                  # serializes writers
            if not writable: raise VolumeReadOnly
            payload_size = len(payload)
            if payload_size > MAX_OBJECT_BYTES: raise TooLarge
            if size_bytes + 37 + payload_size > MAX_VOLUME_BYTES: raise VolumeFull
            record = HEADER.pack(cookie,key,0,0,payload_size) + payload
                     + FOOTER.pack(payload_size, cookie)
            offset = size_bytes
            written = pwrite(fd, record, offset)    # explicit offset, no O_APPEND
            if written != len(record):
                ftruncate(fd, offset)               # undo a short write
                raise WriteFailed
            if FSYNC: fsync(fd)
            size_bytes += written
            index[key] = Record(offset, payload_size, cookie, 0)
            return index[key]

    # VolumeStore.append catches VolumeFull and VolumeReadOnly, opens
    # volume_{id+1}, and writes there. Offsets are never reused.

    read(record, expected_key, expected_cookie) -> bytes:
        # record came from the directory, not from index
        hdr = pread_all(fd, HEADER_SIZE, record.offset)      # loop until filled
        if len(hdr) < HEADER_SIZE: raise Gone
        cookie, key, _alt, flags, size = HEADER.unpack(hdr)
        if flags & 1: raise Tombstoned
        if cookie != expected_cookie: raise Gone          # 404: wrong object
        if key != expected_key:       raise Gone
        if size != record.size:       raise Corrupt       # 409: directory lies
        rest = pread_all(fd, size + FOOTER_SIZE, record.offset + HEADER_SIZE)
        if len(rest) != size + FOOTER_SIZE: raise Corrupt
        data, foot = rest[:size], rest[size:]
        if FOOTER.unpack(foot) != (size, cookie): raise Corrupt
        return data

    tombstone(offset) -> None:
        with lock:
            os.pwrite(fd, b"\x01", offset + 20)   # flags byte, in place
            # update index entry if present
```

`pread_all` must loop: `os.pread` is allowed to return fewer bytes than asked,
especially near a 2 GB boundary on some filesystems. One short read that you do
not loop on is the classic bug here.

Two syscalls per read is the target (`HEADER`, then `size+12`). Do **not** read
`MAX_OBJECT_BYTES` and slice; that turns every 40 KB thumbnail into a 20 MB read
and your benchmark will be a lie.

An explicit offset plus a single process lock is enough for one writer. Do not
open with `O_APPEND`: on Linux `pwrite()` ignores its offset in that mode, so the
tombstone byte lands at EOF instead of in the header. If you ever run two store
processes on the same volume, the one-writer assumption dies — say so in the
report.

## Node B: `cache.py`

```
class BlobCache:
    redis client, enabled: bool, max_bytes

    get(photo_id) -> bytes | None:
        if not enabled: return None              # breaker open
        try: v = redis.get(f"blob:{id}")
        except RedisError: log once; open breaker for 5s; return None
        if v is None: self.misses += 1; return None
        self.hits += 1; return v

    put(photo_id, data):
        if not enabled or len(data) > max_bytes: return
        try: redis.set(f"blob:{id}", data, ex=TTL)
        except RedisError: log once; open breaker for 5s

    stats() -> {hit, miss, hit_ratio}            # from the in-process counters
```

Trip the `enabled` flag on connection errors and retry it every 5s, otherwise a
Redis restart turns every request into a 1s timeout. That is the difference
between "cache down" and "site down", and it is a demo step.

Counters are per-process integers: incrementing Redis on every read would double
the round trips just to count them.

## Node B: `main.py`

```
POST /internal/blobs:
    require_token()                          # 401
    body = await request.body()              # bounded by MAX_OBJECT_BYTES
    photo_id = header X-Photo-Id or 400
    key = first8_be(sha256(photo_id))
    cookie = randbits(64)
    rec = volume.append(key, cookie, body)   # VolumeFull -> roll to next volume
    cache.put(photo_id, body)                # write-through
    return 201 {volume_id, offset, size, cookie: hex(rec.cookie)}

GET /internal/blobs/{volume_id}/{offset}/{size}/{cookie}:
    require_token()
    photo_id = header X-Photo-Id or 400      # (a) below; keeps the store opaque
    volume = volumes[volume_id] or 404       # old volumes stay readable
    data = volume.read(offset, size, key_for(photo_id), int(cookie, 16))
```

The read path needs the expected `key`, but the URL has no photo id. We chose
**(a)** `X-Photo-Id` on the internal GET: derive `key` from it, so the store stays
ignorant of Mongo. Passing `key` as a query parameter would also work and would be
less meaningful in logs.

Exception mapping: `Gone → 404`, `Corrupt → 409`, `TooLarge → 416`.

```
DELETE /internal/blobs/{volume}/{offset}:
    volume.tombstone(offset); return 204

GET /stats:
    {status, volume_id, volume_bytes, records, volumes, blob: cache.stats()}
```

## Node A: `directory.py`

```
class Directory:
    mongo: AsyncIOMotorClient, db

    async create(photo_id, rec, content_type, sha256, byte_size):
        doc = {... cookie: f"{rec.cookie:016x}", created_at: utcnow(), deleted: False}
        await photos.insert_one(doc)
        return doc

    async get(photo_id) -> doc | None:
        return await photos.find_one({"_id": photo_id})

    async delete(photo_id) -> doc | None:
        return await photos.find_one_and_delete({"_id": photo_id})

    async page(limit, cursor) -> (items, next_cursor):
        q = {}
        if cursor:
            t, id = decode_cursor(cursor)             # base64 JSON, opaque
            q = {"$or": [{"created_at": {"$lt": t}},
                         {"created_at": t, "_id": {"$lt": id}}]}
        cur = photos.find(q).sort([("created_at",-1),("_id",-1)]).limit(limit+1)
        ...
```

Fetch `limit+1` to know whether a next page exists without a second count query.
`next_cursor` is the last returned item's `(created_at, _id)`, encoded as base64
JSON (the `|` form is simpler to read but leaks ordering internals and breaks on
ids containing the separator).

## Node A: `cache.py` (cache-aside, shared shape)

```
async def get_or_load(key, loader, ttl):
    try: raw = await redis.get(key)
    except RedisError: return await loader(), "MISS"        # degrade, don't fail
    if raw: self.hits += 1; return json.loads(raw), "HIT"
    self.misses += 1
    doc = await loader()
    if doc: await redis.set(key, json.dumps(doc, default=str), ex=ttl)
    return doc, "MISS"
```

Only cache positive results. Caching `None` for a missing id needs a negative-TTL
policy and a delete-time invalidation you do not have — skip it, and note the
consequence (a bot hammering random ids goes straight to Mongo).

## Node A: upload flow

```
async def upload(file):
    data = await file.read(MAX_UPLOAD_BYTES + 1)   # bounded, never unbounded
    if not data: 400
    if len(data) > MAX_UPLOAD_BYTES: 413
    ctype = sniff(data[:16])                      # magic bytes, not the header
    if ctype is None: 400
    photo_id = uuid4().hex
    try:
        rec = await store.post_blob(photo_id, data, ctype)     # 1s/10s, no retry
    except StoreUnreachable: 503
    except StoreCorrupt: 502
    doc = await directory.create(photo_id, rec, ctype, sha256(data), len(data))
    await cache.set(f"dir:{photo_id}", doc)       # write-through
    return 201
```

Node B already cached the blob, so step 1 of the next read is warm on both tiers.

## Node A: read flow

```
async def get(photo_id, if_none_match):
    doc, dir_state = await get_or_load(f"dir:{id}", lambda: directory.get(id), DIR_TTL)
    if doc is None: 404
    etag = '"' + doc.sha256[:8] + '"'
    if if_none_match == etag: return 304
    try:
        data = await store.get_blob(doc)            # one retry on connect error only
    except StoreUnreachable: 503
    except StoreGone: 404                            # tombstoned underneath us
    except StoreCorrupt: 502
    return Response(data, media_type=doc.content_type,
                    headers={ETag, Cache-Control, X-Cache-Dir: dir_state, ...})
```

Do not `await request.body()` into a second copy for a 20 MB upload and then also
hold it in Redis. Peak memory is `2 × size × concurrency`; cap concurrency or
stream to a temp file if you expect large images. Document whichever you choose.

## Node A: delete flow

```
async def delete(photo_id):
    doc = await directory.delete(id)          # authoritative first
    if doc is None: 404
    await store.tombstone(doc["volume_id"], doc["offset"])   # best effort, log on failure
    await cache.drop(id)
    await store.drop_cache(id)                     # DEL blob:{id}
    return 204
```

If the tombstone call fails, the directory row is already gone, so the object is
unreachable but its bytes leak forever (there is no compaction). Log it; do not
fail the request.

## Config

Read every value from the environment with a default. A missing `STORE_BASE_URL`
must fail loudly at startup, not at the first request. Print the resolved config
(secrets redacted) in one line at boot — it has saved every demo I have ever seen.

## Self-check before you call it done

- Append 3 blobs, kill -9 the container mid-4th, restart: the scan logs an
  unverifiable record, the volume goes read-only, the first 3 still read, and
  the next upload lands in `volume_002.dat` at offset 0.
- Corrupt one byte of a record's cookie: that object returns 404 `cookie
  mismatch`, not a valid image belonging to someone else.
- Read with a cookie from a *different* photo: 404, not garbage.
- Read with `size` doubled: 409 or 416, not a truncated JPEG.
- `redis-cli FLUSHALL` on B mid-run: reads still succeed, `hit` counter flat.
- Node B down: 503 in under 2s, container logs a single clear line, no traceback
  per request.
- 1 request vs 50 concurrent: p99 stays under ~5× p50. If not, you are holding
  a lock across I/O.
