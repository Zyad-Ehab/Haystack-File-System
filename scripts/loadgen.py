#!/usr/bin/env python3
"""Closed-loop read load generator with a Zipf access distribution.

    python3 scripts/loadgen.py --ids /tmp/haystack-photos/ids.txt \
        --base http://192.168.1.20 --concurrency 32 --duration 60

Why Zipf: uniform access makes every cache look the same. Real photo traffic is
skewed, and skew is the reason a cache exists. alpha=1.0 means the hottest
object gets roughly 1/H_n of all requests.

Requires httpx (already in node-a/app/requirements.txt).

Output: a one-line JSON summary plus a human table. Errors are counted, not
raised, so a failure scenario (store down) produces a number instead of a
traceback.
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import random
import sys
import time
from pathlib import Path

import httpx


def zipf_cdf(n: int, alpha: float) -> list[float]:
    acc, out = 0.0, []
    for k in range(1, n + 1):
        acc += 1.0 / (k ** alpha)
        out.append(acc)
    return out


def pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round(p / 100.0 * len(sorted_vals))) - 1))
    return sorted_vals[idx]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True)
    ap.add_argument("--base", default="http://localhost")
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--warmup", type=float, default=5.0)
    ap.add_argument("--alpha", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    ids = [ln.strip() for ln in Path(args.ids).read_text().splitlines() if ln.strip()]
    if not ids:
        print("empty ids file", file=sys.stderr)
        return 1

    rng = random.Random(args.seed)
    rng.shuffle(ids)                      # decouple "hot" from "uploaded last"
    cdf = zipf_cdf(len(ids), args.alpha)
    top = cdf[-1]

    lat: list[float] = []
    status_counts: dict[int, int] = {}
    bytes_out = 0
    lock = asyncio.Lock()
    stop_at = time.monotonic() + args.warmup + args.duration
    measure_from = time.monotonic() + args.warmup

    async with httpx.AsyncClient(
        base_url=args.base,
        timeout=httpx.Timeout(10.0, connect=3.0),
        limits=httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency),
    ) as client:

        async def worker(wid: int) -> None:
            nonlocal bytes_out
            local = random.Random(args.seed * 1000 + wid)
            while time.monotonic() < stop_at:
                pid = ids[bisect.bisect_left(cdf, local.random() * top)]
                t0 = time.monotonic()
                try:
                    r = await client.get(f"/api/photos/{pid}")
                    dt = (time.monotonic() - t0) * 1000.0
                    code, nbytes = r.status_code, len(r.content)
                except Exception:                              # noqa: BLE001
                    dt = (time.monotonic() - t0) * 1000.0
                    code, nbytes = 0, 0
                if t0 < measure_from:
                    continue
                async with lock:
                    lat.append(dt)
                    status_counts[code] = status_counts.get(code, 0) + 1
                    bytes_out += nbytes

        t0 = time.monotonic()
        await asyncio.gather(*(worker(i) for i in range(args.concurrency)))
        elapsed = time.monotonic() - t0

    lat.sort()
    n = len(lat)
    ok = status_counts.get(200, 0) + status_counts.get(304, 0)
    # Only requests inside the measurement window are counted, so divide by that
    # window — not by total wall time, which includes the discarded warmup.
    window = args.duration if args.duration > 0 else 1.0
    summary = {
        "concurrency": args.concurrency,
        "alpha": args.alpha,
        "objects": len(ids),
        "requests": n,
        "wall_s": round(elapsed, 1),
        "rps": round(n / window, 1),
        "ok_rps": round(ok / window, 1),
        "p50_ms": round(pct(lat, 50), 2),
        "p95_ms": round(pct(lat, 95), 2),
        "p99_ms": round(pct(lat, 99), 2),
        "max_ms": round(lat[-1], 2) if n else 0,
        "error_pct": round(100.0 * (n - ok) / n, 2) if n else 0,
        "mbps": round(bytes_out / window / 1e6, 2),
        "status": {str(k): v for k, v in sorted(status_counts.items())},
    }
    print(json.dumps(summary))
    print(
        f"  conc={summary['concurrency']:>3}  rps={summary['rps']:>7}  "
        f"p50={summary['p50_ms']:>6}  p95={summary['p95_ms']:>7}  p99={summary['p99_ms']:>7}  "
        f"err={summary['error_pct']:>5}%  {summary['mbps']:>6} MB/s",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
