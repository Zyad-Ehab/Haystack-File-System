# 06 — Report skeleton

Markdown draft. Fill the brackets, delete the guidance blocks, export to PDF. Target
8–12 pages, including figures.

---

# Haystack File System — Lab 3

**Course:** [course code] · **Submitted:** [date]

| Name | Email | Student ID |
|---|---|---|
| [member 1] | [email] | [ID] |
| [member 2] | [email] | [ID] |
| [member 3] | [email] | [ID] |

## 1. Introduction

Haystack is Facebook's object store for photos: billions of small,
write-once, read-many objects, at a ratio of roughly 1 write to 100+ reads. The
hard part is not bytes, it is metadata — the working set of inodes and directory
entries stops fitting in memory long before the photos do.

We implement a two-node version: a **directory** that maps an object id to a
physical address, and an **object store** that keeps those bytes in large
append-only volume files, each behind its own in-memory cache. A web proxy is the
single entry point; there is no CDN.

[One paragraph: what we built, what we measured, headline result.]

## 2. Design

![architecture](figures/architecture.png)

*Figure 1: NGINX on Node A terminates client HTTP. The directory service resolves
ids through a Redis cache to MongoDB. Photo bytes live on Node B, addressed by
`(volume, offset, size, cookie)` and cached in a second Redis.*

### 2.1 Node split

Node A owns *where*, Node B owns *what*. Neither serves a request alone. The split
gives two independent scaling axes and two independent caches — a hit on Node B
still costs a LAN round trip but zero disk reads, and at photo-serving ratios that
is the dominant win.

### 2.2 The volume format

[take §3 of docs/01: header table, footer rationale, why the cookie]

### 2.3 Two-tier caching

[take §2.2 of docs/00: request budget, directory-miss-blob-hit as the common warm
state]

### 2.4 Write and delete paths

[blob-first ordering and *why*; tombstone; orphan-on-crash; no compaction]

## 3. Implementation

- Node A: NGINX 1.26, FastAPI, Motor/MongoDB 7, Redis 7
- Node B: FastAPI, Redis 7, append-only volumes on local disk
- Deployment: two machines, Docker Compose per node, one published port between
  them (`8001`), shared-secret auth on the internal hop
- [Loc: language, LOC per module — a table. Graders like this.]

| Module | LOC | Owner |
|---|---:|---|
| `node-b/app/volume.py` | | |
| `node-b/app/cache.py` | | |
| `node-a/app/directory.py` | | |
| `node-a/app/main.py` | | |
| `nginx.conf`, compose, scripts | | |

## 4. Evaluation

### 4.1 Setup

[hardware, link speed, payload distribution, Zipf α, run length, repetitions —
lift §5 of docs/05 verbatim, it is already written for this purpose]

### 4.2 Results

[the filled table from docs/05]

> docs/05 ends with a **single-host reference run** used to check the harness.
> It is not the two-machine result and must not be presented as one.

### 4.3 Discussion

- Cold vs warm: [X× throughput, and where the time went]
- Directory cache alone: [contribution]
- Cache disabled: [the baseline, and what it says about doing nothing]
- Concurrency knee at [N]: [what serializes — lock, Mongo pool, uvicorn workers]
- Network ceiling: [if you hit 625 img/s, say so]

### 4.4 Failure behaviour

Observed with both nodes on one host (the same run as the reference numbers in
docs/05). Re-check on the two lab machines; the qualitative result should not
change, the latencies will.

| Injected failure | Observed | Latency to failure | Log line |
|---|---|---|---|
| Node B Redis stopped | reads still 200, `X-Cache-Blob: MISS`; `/healthz` 200 `degraded`, `store_redis: down` | none added | `redis unavailable, falling through to disk for 5s` |
| Node B store-api stopped | read 503, `/healthz` 503 `store: down` | 3.6 ms (connection refused) | `httpx.ConnectError` / `store_unavailable` |
| Node A Redis stopped | reads still 200, `X-Cache-Dir: MISS`; `/healthz` 200 `degraded` | none added | `directory cache unavailable for 5s` |
| Mongo stopped | cold read/list 503 `directory_unavailable`; warm read still 200 from the directory cache; `/healthz` 503 after 1.5 s | 1.5 s (bounded ping) | `mongo ping failed` |
| One record's cookie corrupted | that object 404 `cookie mismatch`; neighbours unaffected | — | `Gone: cookie mismatch` |
| Damaged volume tail at restart | volume 1 read-only, good records still readable, next upload at `volume_002` offset 0 | restart scan | `unverifiable record at offset ...` |

## 5. Trade-offs

[run D1–D11 from docs/04 in prose, or keep the summary table plus three
paragraphs on the three biggest: append-only vs per-file, cookie vs checksum,
Redis vs in-process LRU. Do not dump all eleven.]

The decision we would revisit first is **[D?]**, because [reason grounded in a
measurement from §4, not an opinion].

## 6. Challenges

Replace these with what actually happened to you — the report loses credibility
if the challenges are generic, and gains it if they are specific enough that a
reader winces.

- **Why is 127.0.0.1 wrong in two places at once.** [compose service names vs the
  LAN address of the other machine; the one env var that must be the other node's
  IP, and how UFW silently accepted the connection and dropped it]
- **Endianness and the 25-byte header.** [the first record read back as garbage;
  what the hexdump looked like; `struct` format string]
- **Torn writes.** [a container killed mid-append; the startup scan finding the
  tail; why the footer exists]
- **Measuring a cold cache honestly.** [page cache; `drop_caches`; the first
  numbers that were wrong and how you knew]
- **The tail.** [p99 blowing up at concurrency N; what was serialized]

## 7. Limitations and future work

- No compaction: tombstoned bytes are never reclaimed. [space cost measured/estimated]
- Single directory node: Mongo is a SPOF and a write ceiling.
- Single writer per volume: write throughput scales by adding volumes, not writers.
- No HTTP `Range`: no video, no resumable download.
- No CDN: the assignment removes it; a real deployment puts an edge in front and
  the blob cache becomes the origin shield.
- No upload idempotency: a client retry duplicates an object.
- No orphan GC after a crash between blob write and metadata write.

## 8. Team contributions

Everyone must be able to explain the whole design; this table documents the
primary ownership, not the boundary of understanding.

| Member | Primary modules | Also did |
|---|---|---|
| [1] | | |
| [2] | | |
| [3] | | |

## Appendix A — Reproducing

[the README quickstart, verbatim, plus the exact benchmark commands]

## Appendix B — Volume record dump

[the annotated hexdump from docs/01 — it is the single most convincing artifact
that you actually built the format rather than a key-value wrapper]
