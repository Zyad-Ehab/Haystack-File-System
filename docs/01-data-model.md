# 01 — Data model

Three stores, three shapes. The directory says *where*, the volume holds *what*,
Redis holds *hot copies of both*.

## 1. Photo identity

```
photo_id = uuid.uuid4().hex        # 32 lowercase hex chars, URL-safe, no collisions in practice
```

The directory `_id` *is* the photo id. No separate surrogate key, no sequence to
coordinate across nodes.

The store file uses a 64-bit `key` derived deterministically so the store can
reject a read addressed to the wrong object:

```
key = int.from_bytes(sha256(photo_id.encode()).digest()[:8], "big")
```

Collision probability at 10⁶ objects is n²/2⁶⁵ ≈ 2.7×10⁻⁸. If you ever exceed
that, hash the full 32 bytes into the record instead and widen the field. Say
this out loud in the report — it is a real, quantified trade-off.

`cookie` is `secrets.randbits(64)` per upload, never reused, stored in **both**
the directory and the record. It is what makes an offset safe to trust.

## 2. Mongo: `haystack.photos`

```json
{
  "_id":          "9f2c8a1b4e6d4c0fa3b5e7d9c1f20014",
  "volume_id":    1,
  "offset":       4096,
  "size":         204800,
  "cookie":       "8f3a91c4d7e20b56",
  "content_type": "image/jpeg",
  "sha256":       "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "byte_size":    204800,
  "created_at":   { "$date": "2026-11-30T10:00:00Z" },
  "deleted":      false
}
```

**`cookie` is a 16-char hex string, not a BSON int64.** BSON keeps int64 exactly,
but the Mongo shell and every JavaScript client silently round anything above
2⁵³, and `init.js` validators are JS. Hex strings compare as strings, survive
round-trips through any driver, and cost 14 extra bytes per document. The volume
file still stores it as a real `uint64`; conversion happens at the boundary.

Indexes:

| Index | Why |
|---|---|
| `_id` (default) | the read path |
| `{created_at: -1, _id: -1}` | gallery keyset pagination |
| `{volume_id: 1, offset: 1}` unique | two docs must never claim the same bytes |
| `{cookie: 1}` | debugging; makes accidental cookie reuse visible |

Validator (in `node-a/mongo/init.js`) requires `_id, volume_id, offset, size,
cookie, content_type, sha256, byte_size, created_at, deleted` and forbids extra
fields, so a typo in the app fails at write time rather than on the read path at
demo time.

Sizing: ~230 bytes/doc. 10⁶ photos ≈ 230 MB, comfortably resident. That is the
paper's central bet, and the reason the directory cache is a *cache* and not a
correctness requirement.

## 3. Volume file: `volume_001.dat`

One append-only file per volume. Records are never rewritten or moved; the one
in-place write is the tombstone flag (one byte at `offset+20`). Written by exactly
one process (a lock in the store service), so appends are serialized without
needing file locking.

### Record layout (little-endian, no padding)

| Offset | Size | Field | Type | Meaning |
|---:|---:|---|---|---|
| 0 | 8 | `cookie` | uint64 | random per write; validated on read |
| 8 | 8 | `key` | uint64 | `sha256(photo_id)[:8]` |
| 16 | 4 | `alt_key` | uint32 | reserved: logical-volume/group id, 0 in this lab |
| 20 | 1 | `flags` | uint8 | bit0 = deleted (tombstone) |
| 21 | 4 | `size` | uint32 | payload length in bytes |
| 25 | `size` | `data` | bytes | the photo |
| 25+`size` | 4 | `footer_size` | uint32 | must equal `size` |
| 29+`size` | 8 | `footer_cookie` | uint64 | must equal `cookie` |

Python: header `struct.pack("<QQIBI", ...)` → 25 bytes; footer
`struct.pack("<IQ", ...)` → 12 bytes. Overhead is 37 bytes per object.

```
00000000  56 0b e2 d7 c4 91 3a 8f  31 55 0f 9b 2c 7a 4e 1d  |V.....:.1U..,zN.|
00000010  07 00 00 00 01 00 20 03  00 ff d8 ff e0 00 10 4a  |...... ........J|
          └─alt_key─┘ f  └─size──┘  └──── payload (JPEG SOI) ────
```

(The cookie/key bytes above are illustrative; read them back with the same
struct format, never by eye.)

### Why a footer

The header alone cannot distinguish "record written completely" from "process
died mid-append". A read that finds `footer_size != header.size` or
`footer_cookie != header.cookie` knows the record is damaged, and returns 409
instead of serving a half-image. The footer also lets the startup scanner stop
at the first unverifiable record instead of trusting a length it has not
checked.

### Why the cookie and not a checksum

A checksum proves the *bytes* are intact; it cannot prove those bytes belong to
*this* photo. Offsets get reused, volumes get swapped, directory rows go stale
after a restore — in every one of those cases the payload is a perfectly valid
image, just the wrong one. The cookie is an identity check on the address, and
it costs 8 bytes. Keep the sha256 in Mongo as an *additional*, opt-in integrity
check; it is too expensive to compute on every read.

### Read algorithm (two syscalls)

The directory already knows `size`, so:

1. `pread(fd, 25, offset)` → header
2. verify `header.cookie == doc.cookie` and `header.key == key(doc._id)`
3. verify `header.size == doc.size`
4. `pread(fd, size + 12, offset + 25)` → payload + footer
5. verify footer, return payload

Step 3 also protects against a truncated file: a short read at step 4 becomes a
clean 409 instead of a corrupt response.

### Volume lifecycle

- Name: `volume_{id:03d}.dat`, id starts at 1.
- Roll to the next volume when `MAX_VOLUME_BYTES` would be exceeded by the next
  append. An object never spans volumes.
- Startup: sequentially scan the volume's records, verifying each footer, and
  build `key → (offset, size, cookie, flags)` in memory. Stop at the first record
  that does not verify. That volume becomes **read-only**: the file is left
  untouched and new appends roll to the next volume.
- The read-only rule matters because offsets are identity. Truncating a damaged
  tail would hand the same `(volume_id, offset)` to a later write while a
  directory row may still point at it — the unique `volume_offset` index exists
  because that happened once, during a concurrent seed. A damaged record therefore
  fails its cookie check on read (a clean 404) instead of becoming somebody
  else's photo. The cost is that the damaged tail bytes are never reclaimed —
  there is no compaction.
- Deletion sets `flags |= 1` **in place** (one byte at `offset+20`), leaves the
  bytes in the file, and drops the directory row.

## 4. Redis

Two logical databases on Node A? No — one Redis per node, different keyspaces.

**Node A (directory cache), DB 0**

| Key | Value | TTL |
|---|---|---|
| `dir:{photo_id}` | JSON of the Mongo doc, cookie as hex string | 300s |

**Node B (blob cache), DB 0**

| Key | Value | TTL |
|---|---|---|
| `blob:{photo_id}` | raw payload bytes | 600s |

Hit and miss counters are **per-process integers, not Redis keys**. Incrementing
Redis on every read would double the round trips just to count them, and a cold
run starts with `FLUSHALL` — which would erase the numbers the run is trying to
produce. Each service runs exactly one worker, so `/stats` is the whole story;
restarting a service resets its counters, so read `/stats` before you restart it.

Eviction: `allkeys-lru`, `maxmemory 256mb` on A and `512mb` on B. Never cache a
blob larger than `BLOB_CACHE_MAX_BYTES` (default 1 MiB): a single 20 MB upload
would otherwise flush the working set.

Redis is configured with `--save ""` — **no persistence**. It is a cache; a
restart must be safe (it is: every miss is served from Mongo/disk). Say so in
the report, and mean it.

## 5. Consistency contract

| Event | Directory cache | Blob cache |
|---|---|---|
| upload | set (write-through) | set at store node |
| read miss | set | set |
| delete | `DEL` | `DEL` + tombstone |
| any TTL expiry | harmless refetch | harmless refetch |

There is no invalidation protocol beyond these explicit `DEL`s on the write path,
because this lab has a single writer per object and objects are immutable after
upload. That assumption is doing a lot of work — name it in the trade-offs.
