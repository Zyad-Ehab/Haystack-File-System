#!/usr/bin/env python3
"""Upload a directory of images to the front end; write the resulting ids.

    python3 scripts/seed.py --dir /tmp/haystack-photos --base http://192.168.1.20
    # -> writes /tmp/haystack-photos/ids.txt

The ids file is what loadgen.py consumes, in upload order. loadgen shuffles and
applies Zipf on top, so "uploaded last" does not mean "hottest".
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="/tmp/haystack-photos")
    ap.add_argument("--base", default="http://localhost")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--ids-out", default=None)
    args = ap.parse_args()

    src = Path(args.dir)
    files = sorted(p for p in src.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"})
    if not files:
        print(f"no images in {src}", file=sys.stderr)
        return 1

    ids_out = Path(args.ids_out) if args.ids_out else src / "ids.txt"
    sem = asyncio.Semaphore(args.concurrency)
    done = 0
    failed: list[str] = []
    ids: list[str] = []
    lock = asyncio.Lock()

    async with httpx.AsyncClient(base_url=args.base, timeout=60.0) as client:

        async def one(path: Path) -> None:
            nonlocal done
            async with sem:
                try:
                    with path.open("rb") as fh:
                        r = await client.post(
                            "/api/photos",
                            files={"file": (path.name, fh, "image/png")},
                        )
                    if r.status_code != 201:
                        failed.append(f"{path.name}: {r.status_code} {r.text[:120]}")
                        return
                    pid = r.json()["id"]
                    async with lock:
                        ids.append(pid)
                        done += 1
                        if done % 50 == 0:
                            print(f"  {done}/{len(files)}", flush=True)
                except Exception as exc:                       # noqa: BLE001
                    failed.append(f"{path.name}: {exc!r}")

        await asyncio.gather(*(one(p) for p in files))

    ids_out.write_text("\n".join(ids) + "\n")
    print(f"uploaded {len(ids)}/{len(files)}  ids -> {ids_out}")
    for f in failed[:10]:
        print("  FAIL", f, file=sys.stderr)
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
