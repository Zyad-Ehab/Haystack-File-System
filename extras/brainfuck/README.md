# Brainfuck verifier (optional)

Not part of the running system. This directory contains a 366-character
Brainfuck program that compares two 8-byte values, the Python host it runs on,
and a differential test that checks it against a native implementation.

The store compares bytes natively (`VERIFY_MODE` in the main app was removed);
this is here as a self-contained exercise in writing the same predicate twice
and proving the two agree.

```bash
python3 verifier.py 8f3a91c4d7e20b56 8f3a91c4d7e20b57   # DIFFER in 1 byte(s)
python3 verifier.py 8f3a91c4d7e20b56 8f3a91c4d7e20b56   # EQUAL
python3 fuzz.py --random 3000                           # 0 disagreements
```

| File | What it is |
|---|---|
| `compare8.bf` | the program: 8 groups + an accumulator, pure BF |
| `bfvm.py` | a 76-line interpreter; `.` emits, everything else is tape work |
| `verifier.py` | tape layout, result extraction, CLI |
| `fuzz.py` | differential test against `sum(a[i] != b[i])` |
| `DESIGN.md` | why the boundary sits where it does, and the cost measurements |

The short version: Brainfuck cannot own a syscall, so it cannot host the
service. It can compute a pure function over a byte buffer, which is exactly
what an identity check is. `DESIGN.md` has the tape ABI and the correctness
argument.
