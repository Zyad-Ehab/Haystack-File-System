#!/usr/bin/env python3
"""Differential test: compare8.bf vs Python byte equality.

Two independent implementations of the same predicate must agree on every
input. If they ever disagree, one of them is wrong, and this prints the input
that proves it.

    python3 fuzz.py --random 3000
"""
from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verifier import diff_count  # noqa: E402


def reference(a: bytes, b: bytes) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if x != y)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--random", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    cases: list[tuple[bytes, bytes, str]] = []

    # exact equality
    for _ in range(args.random // 6):
        value = rng.randbytes(8)
        cases.append((value, value, "equal"))

    # one byte different, every position, every direction that can carry
    for position in range(8):
        for delta in (1, -1, 128, 255):
            a = rng.randbytes(8)
            b = bytearray(a)
            b[position] = (b[position] + delta) & 0xFF
            cases.append((a, bytes(b), f"pos{position}{delta:+d}"))

    # the edges naive subtraction gets wrong
    for x, y in [(0, 0), (255, 255), (0, 255), (255, 0), (0, 1), (1, 0)]:
        cases.append((bytes([x] * 8), bytes([y] * 8), f"edge{x}-{y}"))

    # exhaustive single-byte sweep
    for position in range(8):
        for value in range(256):
            a = bytearray(8)
            a[position] = value
            cases.append((bytes(a), bytes(8), f"sweep{position}={value}"))

    # controlled mismatch counts 0..8
    for target in range(9):
        for _ in range(args.random // 12):
            a = rng.randbytes(8)
            b = bytearray(a)
            for position in rng.sample(range(8), target):
                b[position] = (b[position] + rng.randint(1, 255)) & 0xFF
            cases.append((a, bytes(b), f"k{target}"))

    started = time.monotonic()
    bad = 0
    for a, b, label in cases:
        want = reference(a, b)
        got = diff_count(a, b)
        if got != want:
            bad += 1
            if bad <= 10:
                print(f"MISMATCH [{label}] a={a.hex()} b={b.hex()} bf={got} py={want}",
                      file=sys.stderr)

    elapsed = time.monotonic() - started
    count = len(cases)
    print(f"cases        : {count}")
    print(f"disagreements: {bad}")
    print(f"wall time    : {elapsed:.2f}s  ({count / elapsed:,.0f} compares/s)")
    if bad == 0:
        print("OK  brainfuck and python agree on every case")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
