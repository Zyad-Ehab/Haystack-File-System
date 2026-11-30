# 05 — Evaluation plan

The report needs numbers, and the numbers need to be defensible. This is the
protocol.

## Workload

Generate 500 images, lognormal size distribution, median ~200 KB, tail to 2 MB:

```bash
python3 scripts/make_photos.py --count 500 --out /tmp/haystack-photos
```

Access pattern is **Zipf(α=1.0) over the 500 ids**, not uniform. Uniform access
makes every cache look mediocre and every design look the same; real photo
traffic is heavily skewed toward recent and popular objects, and skew is the
entire reason a cache exists. This is the single most important methodological
choice in the evaluation. State it in the report.

## Scenarios

| # | Scenario | Setup | What it isolates |
|---|---|---|---|
| S1 | Cold read | `FLUSHALL` on A and B, `drop_caches` on B, then run | worst case: every read is rule+disk |
| S2 | Warm read | run the same workload twice; measure the 2nd | steady state, both tiers hot |
| S3 | Directory cache only | stop Redis on B | cost of the blob-miss path alone |
| S4 | No cache | stop Redis on A and B | the "why bother" baseline |
| S5 | Write path | 200 uploads, `FSYNC` 0 vs 1 | durability cost |
| S6 | Failure | kill store-api mid-run | error rate, latency of failures |

Each run: 30 s warmup (discarded), 60 s measured, 3 repetitions, report the
**median** run and note variance. Never report a single run.

## Metrics

Per scenario:

| Metric | Source |
|---|---|
| throughput (req/s) | load generator |
| p50 / p95 / p99 latency (ms) | load generator |
| error rate (%) | status codes |
| directory cache hit ratio | `GET /stats` on A |
| blob cache hit ratio | `GET /stats` on B |
| bytes served | load gen (independent check) |
| disk reads on B | `/proc/diskstats` delta, or `iostat -x 1` |

The disk-read delta is the number that proves the cache works. Throughput alone
can hide a broken cache behind a fast page cache.

## Concurrency sweep

Run S2 at 1, 8, 32, 128 concurrent connections. Plot throughput and p99 against
concurrency; the knee is the story. If p99 at 128 is >10× p50, something is
serialized that should not be (the append lock, a global Mongo connection, a
single-threaded server).

## How to not fool yourself

1. **The Linux page cache will lie to you.** After one read, the 2 MB blob is in
   RAM and your "disk" read is a memcpy. For cold runs on Node B:
   ```bash
   sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
   ```
   Verify it worked: `grep -E 'read|miss' /proc/diskstats` before and after.
   If you cannot get root, say "page-cache-warm" in the report instead of
   pretending it was cold. Never claim a cold number you did not verify.

2. **The network is a ceiling, not a detail.** 1 Gbps ≈ 125 MB/s. At 200 KB per
   image that is ~625 images/s absolute maximum, before any software cost. If
   your result sits near that, you measured the switch, not Haystack. Report it,
   and either lower payload size or accept "network-bound" as the finding.

3. **Counters are per-process.** `FLUSHALL` clears the cache (which is the point
   of a cold run) but leaves the counters alone, because they are integers in the
   API process, not Redis keys. Both services run one worker, so `/stats` is not
   a partial sample. A service restart *does* reset them, so read `/stats` before
   restarting and note both numbers in the report.

4. **Warmup matters** — JIT, connection pools, and Mongo plan cache all cost the
   first second. Discard it.

5. **Docker's default bridge adds NAT overhead.** Note the network mode; if you
   use host networking, say so, because it changes the absolute numbers.

6. **Report hardware and topology.** CPU, RAM, disk type, link speed, and which
   node ran what. A number without its box is not a measurement.

## Result table to fill

```
| Scenario | conc | req/s | p50 ms | p95 ms | p99 ms | err % | dir hit % | blob hit % | disk rd/s |
|----------|-----:|------:|-------:|-------:|-------:|------:|----------:|-----------:|----------:|
| S1 cold  |   32 |       |        |        |        |       |           |            |           |
| S2 warm  |   32 |       |        |        |        |       |           |            |           |
| S3 dir   |   32 |       |        |        |        |       |           |            |           |
| S4 none  |   32 |       |        |        |        |       |           |            |           |
| S2 warm  |    1 |       |        |        |        |       |           |            |           |
| S2 warm  |    8 |       |        |        |        |       |           |            |           |
| S2 warm  |  128 |       |        |        |        |       |           |            |           |
| S5 write |   -- |       |        |        |        |       |           |            |           |
| S6 fail  |   32 |       |        |        |        |  100? |           |            |           |
```

## What good looks like

- S2 vs S4: **≥3× throughput**, blob hit ratio >0.9 under Zipf.
- S3 vs S2: shows what the blob cache alone buys — expect the largest jump.
- S1 error rate 0%, p99 within ~5× of S2's p99 (disk adds latency, not failures).
- S6: 100% of requests during the outage return 502/503 in <3 s. No hangs, no 200s.
- S5: fsync on/off delta documented, not judged.

If S2 is only marginally better than S4, the cache is not being hit — check that
the keys are the photo id on both tiers, that TTLs are longer than the run, and
that `maxmemory` is not evicting everything (watch `evicted_keys` in `INFO`).

## Failure results

Record, per injected failure, the observed status code, the observed latency of
failure, and one log line. That table is frequently the most convincing page in
a distributed-systems report. Use the steps from the README demo runbook.

## Reference run (single host — harness check, not a result)

These numbers exist so you can tell "the harness works" from "the design works".
They were taken with **both nodes and the load generator on one 4-core laptop**,
so the client, Docker, Mongo, Redis and both APIs share four cores. They are
*not* a substitute for the two-machine run the assignment asks for.

Setup: i7-13620H, 4 vCPU / 4.7 GiB visible to Docker, Docker bridge network,
500 PNGs (152 MB total, mean 298 KiB), Zipf α=1.0, warmup discarded, one run per
row. Page cache was *not* dropped (no host root), so "cold" below means
"Redis-cold, page-cache-warm".

| Scenario | conc | req/s | p50 ms | p95 ms | p99 ms | err % |
|---|---:|---:|---:|---:|---:|---:|
| warm | 1 | 226 | 4.1 | 6.6 | 10.3 | 0 |
| warm | 8 | 401 | 18.2 | 33.4 | 50.7 | 0 |
| warm | 32 | 271 | 94.4 | 269.5 | 391.6 | 0 |
| warm | 64 | 247 | 203.3 | 602.4 | 899.6 | 0 |
| warm | 128 | 260 | 442.8 | 828.6 | 1106.2 | 0 |
| Redis-cold | 8 | 385 | 18.8 | 34.4 | 50.2 | 0 |
| blob cache off | 8 | 392 | 18.3 | 33.8 | 52.0 | 0 |
| no cache | 8 | 324 | 22.5 | 39.7 | 57.5 | 0 |
| 500 writes | 32 | 189 | — | — | — | 0 |

What this run says, and what it does not:

- **Throughput peaks around 8 connections (~400 req/s) and plateaus near 250–270
  after that.** p99 grows from 51 ms at 8 connections to 1.1 s at 128. The client,
  both APIs, Mongo and Redis all share four cores here, so this is mostly queueing
  on one box. Measure the knee on your two machines; do not assume this shape.
- **The caches are nearly invisible here**, because the entire 152 MB data set
  is in the host page cache and Mongo is on the same box. Turning both caches off
  costs about 20% throughput (324 vs 401 req/s); turning only the blob cache off
  changes almost nothing, because a `pread` from page cache is already a memcpy.
  That is the honest result for a working set smaller than RAM. To measure a
  cache, the working set must exceed RAM, or the page cache must actually be
  dropped on Node B (requires root).
- **Writes are fast and boring**: 500 uploads through NGINX → FastAPI → the store
  at concurrency 32 in 2.6 s end-to-end (~190/s), zero errors, one
  `volume_001.dat`. `FSYNC_ON_WRITE=0`; see S5 for the durable variant.
- p99/p50 at 128 is ~2.5×, and the throughput curve is flat, so the limit is
  queueing, not a lock: this is a read run, and the append lock is never taken.
