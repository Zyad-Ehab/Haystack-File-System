"""Single-source Brainfuck VM.

Imported by scripts/bf.py (dev CLI), scripts/bfcookie.py (harness, fuzzed) and
node-b/app/bfverify.py (the store side). One implementation means the code the
fuzzer validates is byte-for-byte the code that runs in the container.

BF has no I/O, so `run` takes the tape preloaded by the host and returns the
final tape plus whatever the program emitted with `.`. That is the whole
interface, and it is why this is safe to call from a request handler.
"""
from __future__ import annotations

OPS = "><+-.,[]"


def compile_program(src: str) -> tuple[str, dict[int, int]]:
    """Strip comments, precompute bracket jumps, reject unbalanced brackets."""
    code = "".join(ch for ch in src if ch in OPS)
    stack: list[int] = []
    match: dict[int, int] = {}
    for i, ch in enumerate(code):
        if ch == "[":
            stack.append(i)
        elif ch == "]":
            if not stack:
                raise ValueError(f"unbalanced ']' at {i}")
            j = stack.pop()
            match[i] = j
            match[j] = i
    if stack:
        raise ValueError(f"unbalanced '[' at {stack[0]}")
    return code, match


def run(
    src: str,
    cells: list[int] | None = None,
    size: int = 4096,
    max_steps: int = 50_000_000,
) -> tuple[bytes, bytearray, int]:
    code, match = compile_program(src)
    tape = bytearray(size)
    for i, v in enumerate(cells or []):
        if i >= size:
            raise ValueError(f"tape too small for {len(cells)} input cells")
        tape[i] = v & 0xFF

    ptr, pc, steps = 0, 0, 0
    out = bytearray()
    while pc < len(code):
        steps += 1
        if steps > max_steps:
            raise RuntimeError(f"step limit {max_steps} exceeded at pc={pc}")
        op = code[pc]
        if op == ">":
            ptr += 1
        elif op == "<":
            ptr -= 1
        elif op == "+":
            tape[ptr] = (tape[ptr] + 1) & 0xFF
        elif op == "-":
            tape[ptr] = (tape[ptr] - 1) & 0xFF
        elif op == ".":
            out.append(tape[ptr])
        elif op == ",":
            tape[ptr] = 0
        elif op == "[":
            if tape[ptr] == 0:
                pc = match[pc]
        elif op == "]":
            if tape[ptr] != 0:
                pc = match[pc]
        if ptr < 0 or ptr >= size:
            raise RuntimeError(f"pointer out of range: {ptr}")
        pc += 1
    return bytes(out), tape, steps
