# 03 — Design decisions and trade-offs

Written as decision records so the report can lift them directly. Each one names
the alternative we rejected *and* what it would have cost.

---

## D1. Append-only volume files, not one file per photo

**Decision.** All blobs live in `volume_NNN.dat`; the directory holds `(volume,
offset, size, cookie)`.

**Why.** The paper's argument, reproduced at lab scale: per-object files cost an
inode (256 B on ext4), a dirent, and a path walk per lookup. At 10⁶ objects that
is ~256 MB of inode table plus dentries competing with photo metadata for page
cache — the metadata stops being resident, which is exactly the failure Haystack
exists to avoid. One file also turns random writes into sequential appends, which
is the only write pattern spinning rust and cheap SSDs both like.

**Cost.** Deleting an object cannot free its bytes. Our tombstone leaves the
record — header, payload, footer — in place forever. With 20% deletes, the volume
is 20% dead weight and read amplification is unaffected but *space* amplification
is real. Real Haystack solves this with compaction (rewrite a volume, drop
tombstones, update the directory atomically); we did not, and we say so.

**Would change at scale.** Compaction as a background job on a *copy* of a volume,
then a directory swap keyed on `(volume_id, generation)`. That is also the point
where the cookie earns its keep — a stale directory row pointing into a compacted
volume must fail closed, not serve the wrong photo.

## D2. A per-object cookie, not just a checksum

**Decision.** 8 random bytes written to both the record header and the directory
row, compared on every read.

**Why.** A checksum answers "are these bytes intact?" It does not answer "do these
bytes belong to this photo?" Directory rows survive restores that volumes do not,
a bug can hand over an offset that now holds a different object, and a damaged
tail used to make the store reuse an address (see docs/01). In every case the
payload is a perfectly valid image, just the wrong one. The cookie makes a bad
address detectable in 8 bytes with zero I/O. The sha256 we store in Mongo is a
separate, optional end-to-end integrity check and is too expensive per read.

**Cost.** 8 bytes/object, one comparison, and a second field to keep in sync on
the write path. Trivial. This is the best trade in the whole design.

## D3. Redis as an external cache, not an in-process LRU

**Decision.** Both tiers use Redis over the network.

**Why.** Three reasons, in order of weight. (1) The cache survives an app restart
and redeploy — an in-process LRU goes to zero hits on every `docker compose up`,
which makes the demo and the benchmark meaningless. (2) Memory is accounted in
one place with `maxmemory` and LRU, instead of N replicas each with a private,
duplicated working set. (3) It is inspectable: `redis-cli INFO`, `MONITOR`,
`--bigkeys` — you can *show* a cache hit during the demo.

**Cost.** A network round trip plus a memcpy per hit. On a LAN that is ~0.2–0.5 ms
against a ~0.1 ms disk read on a warm page cache — meaning that **for small hot
files, Redis can be slower than the page cache it fronts**. This is not a bug in
our design, it is the honest reason the paper's cache is memory-local. We keep
Redis because the interesting comparison is Redis vs. a cold disk read (which is
where the 10–100× lives), not Redis vs. Linux page cache.

**Would change at scale.** A small in-process LRU *in front of* Redis for the
hottest few hundred objects, with Redis as the shared second tier.

## D4. MongoDB for the directory, not Cassandra

**Decision.** Mongo 7, single node, `haystack.photos`.

**Why.** The directory workload here is: point lookups by `_id`, ordered
pagination by `created_at`, deletes. No multi-key scans, no analytics, no
multi-datacenter. Mongo gives that with one container, a JSON schema validator so
bad documents fail at write time, and a query language we can read in a demo.
Cassandra would give write throughput and tunable consistency we do not need at
this scale, at the cost of JVM tuning, a 4 GB floor, and a data model that must be
designed around the query (which is fine — but it is *work* that buys nothing
here).

**Cost.** Single writer, single node: Mongo is a SPOF and a throughput ceiling
(~10k inserts/s on this class of box). Every read that misses the directory cache
is a network hop to a document store doing B-tree lookups for 230-byte documents —
not what it is optimized for.

**Would change at scale.** Shard on `photo_id` hash, or move to Cassandra with
`PRIMARY KEY (photo_id)` and `created_at` as a clustering column for the gallery
query. The API contract would not change; that is the point of keeping the
directory behind a module.

## D5. Blob-first write, cache-aside read, write-through on upload

**Decision.** Blob is appended before the directory row exists. Reads populate
caches lazily. Uploads populate both caches eagerly.

**Why.** Ordering picks which inconsistency we get on a crash. Blob-first leaves
an orphan (invisible, GC-able). Metadata-first leaves a promise of bytes that do
not exist (a 500 on an object the API just returned 201 for). Orphans are strictly
better. Eager population on upload means the photo a user just uploaded — the one
they will definitely look at — is served from memory on both tiers.

**Cost.** Orphaned blobs accumulate on crash; we have no GC. Accepted and listed
as future work.

## D6. One writer per volume, serialized appends

**Decision.** A lock around append; one process owns a volume. The file is opened
without `O_APPEND`, and every write uses an explicit offset.

**Why.** Appends must not interleave, and a tombstone is an in-place `pwrite` at
`offset+20`. On Linux, `O_APPEND` makes `pwrite` ignore its offset and append at
EOF — a bug the unit tests caught, and one that would have silently written
tombstone flags to the end of the file. With one writer, an explicit offset is
both safe and easier to reason about. A failed append is rolled back with
`ftruncate` to its starting offset; a damaged tail found at *startup* is not
truncated, it retires the volume (docs/01) because offsets are identity.

**Cost.** A single store process is a write-throughput ceiling and a SPOF. Scale
out by adding volumes on other nodes, not by adding writers to one volume.
Cross-process appends would need a shared lock or lease, and the tombstone path
still needs a stable offset.

## D7. No CDN, no `Range`

**Decision.** One HTTP hop from Node A to Node B; full-object responses only.

**Why.** The assignment removes the CDN. `Range` exists for video seeking and
resumable downloads; photos are fetched whole. Implementing `Range` over an
offset-addressed blob is genuinely easy (`offset+range.start`) but adds a header
matrix, `206` semantics, and multipart ranges that no part of this lab exercises.
`Accept-Ranges: none` is the honest answer.

**Cost.** A 20 MB upload re-downloads fully on a flaky link, and there is no
edge caching for geographically distant clients.

## D8. Numeric offsets over paths in the internal API

**Decision.** `/internal/blobs/{volume}/{offset}/{size}/{cookie}` — all integers.

**Why.** The path is not derived from user input, so path traversal, encoding
tricks, and filesystem-metadata attacks do not exist on this surface. The only
client-controlled component is the object id, which is used solely as a Redis key
and a Mongo `_id` — both value lookups, neither a path.

**Cost.** The URL is opaque and unreadable in logs, and debugging means correlating
with Mongo. We add `X-Photo-Id` on the internal read for exactly that reason.

## D9. TTL coherency, not a distributed invalidation protocol

**Decision.** Explicit `DEL` on the write path; 300 s / 600 s TTLs as backstop.

**Why.** Objects are immutable after upload and there is one writer. The only
invalidation events are create and delete, and the API that owns the directory
cache can reach the blob cache with one internal call. A pub/sub invalidation
channel would be correct and pointless at two nodes.

**Cost.** If a delete's `DEL` fails (Redis blip), a stale blob is served for up to
600 s, or a stale directory row for 300 s pointing at a tombstoned record — which
the cookie check turns into a 404, not a wrong photo. That failure mode is
*designed*: the cookie check is what makes TTL coherency acceptable here.

## D10. `fsync` configurable, off by default

**Decision.** `FSYNC_ON_WRITE=0` for benchmarks, `1` for the "real" run.

**Why.** `fsync` per upload turns a 200 µs append into a ~5–10 ms one on this
hardware — a 30× write-path difference that has nothing to do with Haystack. Off
means a power loss can lose the tail; our footer check detects the bad record and
retires that volume read-only, so the *failure* is contained (at the cost of the
damaged tail bytes). Measure both and report the delta; that number is more
interesting than the absolute throughput.

## D11. Shared secret on the internal hop

**Decision.** `X-Store-Token`, constant-time compare, 404 for `/internal/` at the
proxy.

**Why.** The store port is the one thing exposed across machines. The token stops
a curious classmate from writing blobs into the volume; the proxy rule stops them
from even finding it. mTLS is the production answer and is out of scope.

**Cost.** A static token in `.env`, rotated by restart, visible to anyone with
shell on either node. Fine for a lab; say so.

---

## Summary table for the report

| Decision | Chosen | Rejected | Primary cost accepted |
|---|---|---|---|
| Storage layout | append-only volume | one file per photo | no space reclaim without compaction |
| Address safety | per-object cookie | checksum only | 8 B/object, second field to sync |
| Cache location | external Redis (both tiers) | in-process LRU | LAN RTT + memcpy per hit |
| Directory | MongoDB single node | Cassandra cluster | SPOF, ~10k writes/s ceiling |
| Write order | blob then metadata | metadata then blob | orphan blobs on crash |
| Concurrency | one writer/volume + lock | multi-writer append | write throughput ceiling |
| HTTP | full objects only | Range / CDN | no partial fetch, no edge |
| Internal API | numeric offset addressing | paths | opaque logs |
| Coherency | DEL + TTL backstop | pub/sub invalidation | ≤600 s stale blob, cookie saves us |
| Durability | fsync opt-in | fsync always | tail loss on power failure |
