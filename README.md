# Haystack File System


| Name | Student ID | Email |
|---|---|---|
| Zyad Ehab Mohamed | 2305147 | zyadehab2005@gmail.com |
| Mohamed Adel Refaat | 2305184 | rtashen87@gmail.com |
| Abdelrhman El-Naggar | 2305409 | naggar023@proton.me |

A two-node, caching object store built in the shape of Facebook's
[Haystack](https://www.usenix.org/legacy/event/osdi10/tech/full_papers/Beaver.pdf).
Photos are stored as opaque bytes in large append-only volume files; a separate
directory maps an object id to a physical address; each side keeps an in-memory
cache in front of its store. NGINX is the only public entry point.

The point of the design is that metadata stays small enough to be resident. One
`(volume, offset, size, cookie)` tuple replaces an inode, a directory entry and
a path walk, which is what lets the directory serve millions of objects from
memory instead of from disk.

```
                    ┌─────────────────────────────────────────────────┐
                    │                  NODE A                         │
  browser ──80──▶ [NGINX] ──/api/──▶ [directory-api] ──▶ [Redis]     │
                    │                     │                 dir:{id}  │
                    │                     └──▶ [MongoDB] ──────┘       │
                    │                          photos collection      │
                    └──────────────────────┬──────────────────────────┘
                                           │  HTTP :8001 (LAN)
                                           ▼
                    ┌─────────────────────────────────────────────────┐
                    │                  NODE B                         │
                    │   [store-api] ──▶ [Redis]  blob:{id}            │
                    │        │                                        │
                    │        └──▶ /data/volumes/volume_001.dat        │
                    │             append-only, addressed by offset    │
                    └─────────────────────────────────────────────────┘
```

Node A owns *where* an object is. Node B owns *what* it is. Neither can serve a
request alone, and every request arrives at Node A.

## How a request flows

**Read.** NGINX forwards `/api/photos/{id}` to the directory service. It checks
Redis, then Mongo, then calls the store with the physical address. The store
checks its own Redis, then does a `pread` at the offset, verifies the record
header and footer, and returns the bytes. Two cache tiers, checked in series.

**Write.** The directory service validates the image, writes the blob to Node B,
gets back `(volume, offset, size, cookie)`, then writes the metadata to Mongo. If
the process dies between the two, the result is an orphaned blob — invisible and
reclaimable — rather than a directory entry pointing at nothing.

**Delete.** The directory row is removed first, then the record is tombstoned in
place and both caches are purged. A failed tombstone leaks bytes; it cannot
resurrect an object.

## Design highlights

- **Append-only volumes.** Records are written back to back; the directory holds
  the offset. Sequential writes, one file, no per-object inode.
- **Per-object cookie.** Eight random bytes stored in both the record and the
  directory. A mismatched cookie means "this offset is not this object" — a
  corrupted or stale address fails closed instead of serving someone else's
  photo. A checksum cannot answer that question.
- **Footer on every record.** Detects a torn append. The startup scan stops at
  the first unverifiable record and retires that volume read-only; new appends
  roll to the next file. Offsets are never reused, so a stale directory row can
  fail with a clean 404 instead of pointing at a different photo.
- **Two caches, two failure modes.** Redis on both nodes, with a circuit breaker.
  Losing a cache costs latency, never correctness.
- **One writer per volume.** Appends are serialized by a lock, and the store
  process is pinned to one worker. Scale by adding volumes, not writers.
- **Bounded failure.** A dead store node returns 503 in milliseconds (or after the
  1 s connect timeout if the host is a black hole); a dead cache falls through to
  disk. Both are demo steps, not accidents.

The reasoning behind each decision, including what we rejected and what it cost,
is in [`docs/04-tradeoffs.md`](docs/04-tradeoffs.md).

## Quickstart

Prerequisites: Docker 24+ with Compose v2 on both machines, on the same network.

**Node B — the store.** It has no dependencies, so start it first.

```bash
cd node-b
cp .env.example .env
# set STORE_TOKEN:  openssl rand -hex 32
docker compose up -d --build
curl http://localhost:8001/healthz
```

Note Node B's LAN address (`ip -4 addr show | grep 'inet '`). On Node B's
firewall, allow that one port from Node A only:

```bash
sudo ufw allow from <NODE_A_IP> to any port 8001 proto tcp
```

**Node A — the front end.**

```bash
cd node-a
cp .env.example .env
# STORE_BASE_URL=http://<NODE_B_LAN_IP>:8001
# STORE_TOKEN=<same value as Node B>
docker compose up -d --build
curl http://localhost/healthz
```

Open `http://<NODE_A_IP>/` for the gallery page, then upload something.

> Inside a container, `localhost` is the container. If both nodes run on one
> machine, `STORE_BASE_URL` still needs the host's LAN address, not `127.0.0.1`.

`compose up` refuses to start with placeholder values in `.env` — the config
loader raises at boot rather than serving with a fake token.

## API

| Method | Path | What it does |
|---|---|---|
| `POST` | `/api/photos` | upload one image, multipart field `file` |
| `GET` | `/api/photos/{id}` | fetch the image; supports `If-None-Match` |
| `GET` | `/api/photos/{id}/meta` | metadata and physical location, no bytes |
| `GET` | `/api/photos?limit=&cursor=` | keyset-paginated listing |
| `DELETE` | `/api/photos/{id}` | remove metadata and tombstone the record |
| `GET` | `/healthz` | dependency status |
| `GET` | `/stats` | cache hit ratios, object count, volume usage |

Errors are uniform: `{"error": {"code": "...", "message": "..."}}`. The internal
store API (`/internal/*`) is token-gated and 404'd at the proxy. Full contract,
including status codes and headers, in [`docs/02-api-contract.md`](docs/02-api-contract.md).

## Tests and benchmarks

```bash
pip install -r requirements-dev.txt

make test      # 51 unit tests: volume format, recovery, keys, sniffing, cursors
make lint      # ruff
make photos    # 500 PNGs, lognormal sizes, median ~200 KB
make seed BASE=http://<node-a>      # upload them
make bench  BASE=http://<node-a>    # 60 s Zipf reads at 32 connections
make smoke  BASE=http://<node-a>    # 11 contract checks, including 404s and deletes
```

The load generator uses a Zipf(α=1.0) access distribution rather than uniform.
Uniform traffic makes every cache look equally mediocre; real photo traffic is
skewed, and skew is the reason a cache exists. Measurement pitfalls — the Linux
page cache, the 1 Gbps ceiling at ~625 images/s, warmup contamination — are
written up in [`docs/05-benchmark-plan.md`](docs/05-benchmark-plan.md).

## Repository layout

```
docs/                 design, data model, API contract, trade-offs, evaluation
node-a/               front end: nginx.conf, compose, FastAPI app, mongo init
node-b/               store: compose, FastAPI app, volume format, caches
tests/                unit tests (no Docker required)
scripts/              photo generator, seeder, load generator, smoke test
extras/brainfuck/     optional: an 8-byte comparator in Brainfuck, fuzz-tested
```

| Module | Responsibility |
|---|---|
| `node-b/app/volume.py` | record format, append, verify-and-read, tombstone, scan, roll |
| `node-b/app/cache.py` | blob cache with circuit breaker |
| `node-b/app/main.py` | internal HTTP surface |
| `node-a/app/directory.py` | Mongo access and cursor paging |
| `node-a/app/store_client.py` | the only module that knows the store speaks HTTP |
| `node-a/app/main.py` | public API |
| `node-a/nginx/nginx.conf` | proxy, timeouts, `/internal/` lockdown |

## Configuration

Both nodes read `.env`; nothing is hardcoded. The two values that must agree are
`STORE_TOKEN` on both sides, and `STORE_BASE_URL` on Node A pointing at Node B.

| Node | Variable | Default | Notes |
|---|---|---|---|
| A | `STORE_BASE_URL` | — | Node B's LAN address |
| A | `STORE_TOKEN` | — | shared secret, `openssl rand -hex 32` |
| A | `DIR_CACHE_TTL` | 300 | seconds |
| A | `MAX_UPLOAD_BYTES` | 20 MiB | also set `client_max_body_size` in nginx |
| A | `STORAGE_TIMEOUT_UPLOAD` | 10 | seconds; distinct from the 3 s metadata read |
| B | `MAX_VOLUME_BYTES` | 10 GiB | rolls to the next volume file |
| B | `BLOB_CACHE_TTL` | 600 | seconds |
| B | `BLOB_CACHE_MAX_BYTES` | 1 MiB | larger blobs are never cached |
| B | `FSYNC_ON_WRITE` | 0 | 1 costs ~5–10 ms per upload |

## Limitations

Honest list, not a wish list:

- **No compaction.** Tombstoned records keep their bytes. Deleted data is
  unreachable, not reclaimed.
- **Single directory node.** Mongo is a single point of failure and a write
  ceiling; the API layer is stateless but the data is not replicated.
- **Single writer per volume.** Write throughput scales by adding volumes and
  nodes, not by adding writers.
- **No HTTP `Range`.** Photos are fetched whole. `Accept-Ranges: none` says so.
- **No upload idempotency.** A client retry after a timeout creates a second
  object.
- **Orphaned blobs** from a crash between blob write and metadata write are
  never garbage collected.

Each one is a deliberate trade with its cost written down in
[`docs/04-tradeoffs.md`](docs/04-tradeoffs.md).

## Documentation

| File | Contents |
|---|---|
| [`docs/00-architecture.md`](docs/00-architecture.md) | topology, flows, failure domains |
| [`docs/01-data-model.md`](docs/01-data-model.md) | Mongo schema, Redis keys, record layout |
| [`docs/02-api-contract.md`](docs/02-api-contract.md) | every endpoint and status code |
| [`docs/04-tradeoffs.md`](docs/04-tradeoffs.md) | decision records |
| [`docs/05-benchmark-plan.md`](docs/05-benchmark-plan.md) | evaluation protocol |
| [`docs/06-report-skeleton.md`](docs/06-report-skeleton.md) | report draft |

`docs/03-pseudocode.md` is a build-order guide kept from development; it is not
part of the system's documentation.

## License

MIT — see [LICENSE](LICENSE).
