"""8-byte equality, computed by Brainfuck, used as a test oracle.

An optional extra: nothing in the running system imports this. The store does
native byte comparison; this module exists so that the identity check at the
heart of the design has a second, independent implementation to be tested
against. See DESIGN.md for why the boundary is drawn here.

    python3 verifier.py 8f3a91c4d7e20b56 8f3a91c4d7e20b57
"""
from __future__ import annotations

import argparse
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bfvm import run  # noqa: E402

PROGRAM = Path(__file__).with_name("compare8.bf").read_text()
RESULT_CELL = 31


def _tape(a: bytes, b: bytes) -> list[int]:
    if len(a) != 8 or len(b) != 8:
        raise ValueError(f"compare8 takes exactly 8+8 bytes, got {len(a)}+{len(b)}")
    cells = [0] * 32
    for i in range(8):
        cells[4 * i] = a[i]
        cells[4 * i + 1] = b[i]
    return cells


@lru_cache(maxsize=8192)
def diff_count(a: bytes, b: bytes) -> int:
    """Number of differing byte positions, as computed on the BF tape."""
    out, tape, _ = run(PROGRAM, _tape(a, b))
    value = out[0] if out else tape[RESULT_CELL]
    if value != tape[RESULT_CELL]:
        raise RuntimeError(f"BF output {value} disagrees with result cell {tape[RESULT_CELL]}")
    return value


def equal(a: bytes, b: bytes) -> bool:
    return diff_count(a, b) == 0


def self_check() -> None:
    vectors = [
        (b"\x00" * 8, b"\x00" * 8, True),
        (b"\xff" * 8, b"\xff" * 8, True),
        (b"\x00" * 8, b"\xff" * 8, False),
        (bytes.fromhex("8f3a91c4d7e20b56"), bytes.fromhex("8f3a91c4d7e20b57"), False),
        (bytes.fromhex("8f3a91c4d7e20b56"), bytes.fromhex("8f3a91c4d7e20b56"), True),
    ]
    for a, b, expected in vectors:
        if equal(a, b) != expected:
            raise RuntimeError(f"self-check failed for {a.hex()} vs {b.hex()}")
    print(f"self-check ok ({len(vectors)} vectors)")


def main() -> int:
    parser = argparse.ArgumentParser(description="compare two 8-byte hex values in Brainfuck")
    parser.add_argument("a", help="16 hex characters")
    parser.add_argument("b", help="16 hex characters")
    args = parser.parse_args()

    a, b = bytes.fromhex(args.a), bytes.fromhex(args.b)
    count = diff_count(a, b)
    positions = [i for i in range(8) if a[i] != b[i]]
    verdict = "EQUAL" if count == 0 else f"DIFFER in {count} byte(s)"
    print(f"a={a.hex()}  b={b.hex()}")
    print(f"brainfuck says: {verdict}   (cell31={count}, positions={positions})")
    return 0 if count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
