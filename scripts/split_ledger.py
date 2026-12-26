"""Split a spending ledger that is one large file into the parts `td.cost` now keeps.

Run once, on 2026-12-26, on `costs/ledger.jsonl` (92.65 MB; GitHub refuses 100 MB). Lines are
neither changed nor reordered: the closed parts, read in order, followed by what is left in
`ledger.jsonl`, are byte for byte the file as it was. Parts are cut by the rule `td.cost` uses
when it appends: a part is closed at the first line boundary at or past `config.LEDGER_PART_BYTES`.
What is left after the last full part stays in `ledger.jsonl`, the part being appended to.

    bin/td python scripts/split_ledger.py            # says what it would do
    bin/td python scripts/split_ledger.py --write

Refuses a ledger that already has closed parts. Holds the ledger's lock while it writes. It does
not go through `td.cost._locked`, which would close the whole file as one part.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
from pathlib import Path

from td import config, cost


NL = b"\n"


def cut(data: bytes, part_bytes: int) -> tuple[list[bytes], bytes]:
    """(closed parts, what is left for the part being appended to)."""
    parts, start, pos = [], 0, 0
    while True:
        end = data.find(b"\n", pos)
        if end < 0:
            break
        pos = end + 1
        if pos - start >= part_bytes:
            parts.append(data[start:pos])
            start = pos
    return parts, data[start:]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--ledger", type=Path, default=config.LEDGER_PATH)
    a = ap.parse_args()
    path: Path = a.ledger
    if cost.closed_parts(path):
        raise SystemExit(f"{path} already has closed parts; nothing to do")
    with open(path, "rb+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        data = f.read()
        if data and not data.endswith(b"\n"):
            raise SystemExit(f"{path} does not end with a line break; a line may be half written")
        parts, rest = cut(data, config.LEDGER_PART_BYTES)
        assert b"".join(parts) + rest == data
        print(f"{path}: {len(data):,} bytes, {data.count(NL):,} lines, sha256 {hashlib.sha256(data).hexdigest()}")
        for n, part in enumerate(parts, 1):
            name = path.with_name(f"{path.stem}.{n:04d}{path.suffix}")
            print(f"  {name.name}: {len(part):,} bytes, {part.count(NL):,} lines")
        print(f"  {path.name}: {len(rest):,} bytes, {rest.count(NL):,} lines (the part appended to)")
        if not a.write:
            print("nothing written; pass --write")
            return 0
        for n, part in enumerate(parts, 1):
            name = path.with_name(f"{path.stem}.{n:04d}{path.suffix}")
            with open(name, "xb") as g:
                g.write(part)
                g.flush()
                os.fsync(g.fileno())
        # The same file keeps its lock and its place; only its contents become the remainder.
        f.seek(0)
        f.write(rest)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())
    after = b"".join(p.read_bytes() for p in cost.closed_parts(path)) + path.read_bytes()
    print(f"after: sha256 of the parts in order {hashlib.sha256(after).hexdigest()}; identical: {after == data}")
    return 0 if after == data else 1


if __name__ == "__main__":
    raise SystemExit(main())
