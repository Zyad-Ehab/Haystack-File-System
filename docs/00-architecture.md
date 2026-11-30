# 00 — Architecture

## The problem Haystack solves

Photos are small (tens to hundreds of KB), extremely numerous, and read far more
often than written. A general-purpose filesystem buckles because each photo costs
an inode, a directory entry, and a metadata update; the metadata working set no
longer fits in RAM. Haystack's answer is to put *all* metadata in one lookup
structure that fits in memory and to store photo bytes in few, large,
append-only files where the metadata is a `(volume, offset, size)` triple.

This lab reproduces that split. It is not a general filesystem: one write, many
reads, objects immutable after upload.

## Two nodes, two responsibilities

**Node A — the front.** NGINX terminates client HTTP. The directory service turns
an object id into a physical address. Mongo is the durable directory. Redis is
the directory cache. Node A never touches photo bytes.

**Node B — the back.** The store service appends blobs to a volume file and
reads them back by offset. Redis is the blob cache. Node B has no idea what a
"photo" is; it serves opaque bytes addressed by `(volume, offset, size, cookie)`.

This split is deliberate. It gives us two independent scaling axes and two
independent caches, which is the whole point of the paper's design: a cache hit
on Node B still costs one network hop, but zero disk reads, and that is the
dominant win at photo-serving ratios.

## Flows

### Upload

```
client ──POST /api/photos──▶ nginx ──▶ directory-api
                                          │
                                          │ 1. validate type/size
                                          │ 2. POST /internal/blobs ──────▶ store-api
                                          │                                  3. append to volume
                                          │                                  4. fsync (optional)
                                          │◀── {volume, offset, size, cookie}
                                          │ 5. insert directory doc
                                          │ 6. SET dir:{id} (populate)
                                          │
client ◀── 201 {id, url} ────────────────┘
```

Order matters: **blob first, metadata second.** A crash between 3 and 5 leaves an
orphaned blob (invisible, reclaimable by GC). The reverse order would leave
directory entries pointing at nonexistent bytes — a user-visible 500 on a photo
the API just promised exists.

### Read

```
client ──GET /api/photos/{id}──▶ nginx ──▶ directory-api
                                              │
                                              │ 1. GET dir:{id}  (Redis)
                                              │    HIT ─────────────────┐
                                              │    MISS ─▶ Mongo ─▶ SET │
                                              │◀───────────────────────┘
                                              │ 2. GET /internal/blobs/{vol}/{off}/{size}/{cookie}
                                              │                         │
                                              │     store-api: GET blob:{id} (Redis)
                                              │        HIT ─▶ bytes
                                              │        MISS ─▶ pread(volume, off, size)
                                              │                verify header+footer
                                              │                SET blob:{id}
                                              │◀────────── bytes ───────┘
client ◀──── 200 image/jpeg ──────────────────┘
```

Two cache tiers, checked in series. Directory miss + blob hit is the common warm
state; both misses is the cold state we benchmark against.

### Delete

```
DELETE /api/photos/{id} ─▶ directory-api
                             1. find + delete the Mongo doc
                             2. DELETE /internal/blobs/{vol}/{off}  → tombstone bit
                             3. DEL dir:{id}
                             4. DEL blob:{id} on Node B
```

The directory row goes first on purpose. If the tombstone then fails, the bytes
leak but the object is already unreachable; the reverse order could leave the
directory promising bytes that are gone. Deletion is not append-only-friendly —
the record stays in the file forever. We accept that; the tombstone prevents a
reader from serving it and the directory removal makes it unreachable. Compaction
is the real answer and is out of scope.

## Trust boundaries

| Hop | Protection |
|---|---|
| client → nginx | TLS would terminate here in production; plain HTTP in the lab |
| nginx → directory-api | same host, container network |
| directory-api → store-api | `X-Store-Token` shared secret, compared in constant time |
| client → store-api | impossible: `/internal/` is 404'd at the proxy, and the token is required anyway |

The store binds `0.0.0.0:8001` because Node A must reach it. That is the one port
on the public LAN. Everything else binds loopback or an unpublished container
network.

## Failure domains

| Failure | Effect | Behaviour |
|---|---|---|
| Node B redis down | blob hits → 0 | reads fall through to disk, still correct, higher p99 |
| Node B store-api down | node A read path fails | 503 from the API after the 1s connect timeout (or instantly on refusal); no hang |
| Node A redis down | directory hits → 0 | every read hits Mongo, still correct |
| Mongo down | no new uploads, no cold reads | 503 with a clear body; warm cache still serves |
| Node A down | total outage | there is no replica in this lab (real Haystack has many) |
| Clock skew between nodes | none | no lease/TTL logic crosses machines |

Every one of these is a demo step. A system you cannot break on purpose is a
system you cannot explain.

## Why not one node

Single-host would let us skip the network entirely — no timeouts, no token, no
firewall. The assignment requires distribution, and distributing forces the two
things that actually make this hard: partial failure and cache coherency across
a wire. Keeping NGINX and Mongo on A while the bytes live on B also means the
slow hop is *inside* the request, where the caches can hide it.

## Request budget

Per cold read: 2 Redis GETs (miss, miss), 1 Mongo find, 1 HTTP call to B, 1 disk
pread, 2 Redis SETs. Per warm read: 2 Redis GETs, 1 HTTP call, 0 disk. The disk
read is ~100µs locally, the HTTP hop ~300µs–1ms on a LAN. That ratio is why the
blob cache is worth its memory **once the working set outgrows the page cache**;
while everything fits in RAM, the cache mostly buys memcpy and our own reference
run shows it (docs/05).
