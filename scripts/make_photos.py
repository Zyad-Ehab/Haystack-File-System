#!/usr/bin/env python3
"""Generate N valid PNGs with a lognormal size distribution.

Stdlib only — no Pillow. The pixels are pure noise so they barely compress,
which makes the on-disk size predictable from the dimensions: a random RGB
image costs about w*h*3 bytes.

    python3 scripts/make_photos.py --count 500 --out /tmp/haystack-photos
"""
from __future__ import annotations

import argparse
import random
import struct
import sys
import zlib
from pathlib import Path


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def png(width: int, height: int, rng: random.Random) -> bytes:
    row = width * 3
    raw = bytearray()
    for _ in range(height):
        raw.append(0)                       # filter: none
        raw += rng.randbytes(row)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 1))
        + _chunk(b"IEND", b"")
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=500)
    ap.add_argument("--out", default="/tmp/haystack-photos")
    ap.add_argument("--median", type=int, default=200_000, help="median bytes")
    ap.add_argument("--sigma", type=float, default=0.8, help="lognormal sigma")
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)

    total = 0
    for i in range(args.count):
        target = rng.lognormvariate(0.0, args.sigma) * args.median
        target = max(20_000, min(2_000_000, target))
        side = max(8, int((target / 3) ** 0.5))
        # jitter the aspect ratio so the images are not all square
        w = side + rng.randrange(max(1, side // 4))
        h = side
        data = png(w, h, rng)
        (out / f"{i:05d}.png").write_bytes(data)
        total += len(data)

    files = args.count
    print(f"{files} PNGs in {out}  ({total/1e6:.1f} MB, mean {total/files/1024:.0f} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
