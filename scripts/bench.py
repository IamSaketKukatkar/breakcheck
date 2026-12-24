"""Measure extraction speed on real release archives (single process).

Usage: python scripts/bench.py ARCHIVE [ARCHIVE ...]

For each wheel / sdist: unpack it safely, extract the API snapshot, and report
files, lines, public names and seconds. The total gives packages per second.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from breakcheck.archive import safe_unpack
from breakcheck.check import Options, snapshot_from_dir
from breakcheck.errors import BreakcheckError


def main() -> int:
    archives = [Path(a) for a in sys.argv[1:]]
    if not archives:
        print(__doc__)
        return 2
    total_files = total_lines = done = 0
    slowest = (0.0, "", 0, 0)
    started = time.perf_counter()
    for archive in archives:
        t0 = time.perf_counter()
        try:
            with tempfile.TemporaryDirectory(prefix="bc-bench-") as tmp:
                safe_unpack(archive, Path(tmp) / "u")
                snap = snapshot_from_dir(Path(tmp) / "u", None, Options())
        except BreakcheckError:
            continue
        seconds = time.perf_counter() - t0
        done += 1
        total_files += snap.files
        total_lines += snap.lines
        if seconds > slowest[0]:
            slowest = (seconds, archive.name, snap.files, snap.lines)
        if len(archives) <= 5:
            print(
                f"{archive.name}: {snap.files} files, {snap.lines} lines, {len(snap.paths)} public names, {seconds:.2f} s"
            )
    elapsed = time.perf_counter() - started
    print(
        f"{done} archives, {total_files} files, {total_lines} lines in {elapsed:.2f} s: "
        f"{done / elapsed:.1f} archives/s, {total_lines / elapsed:,.0f} lines/s"
    )
    print(f"slowest: {slowest[1]} ({slowest[2]} files, {slowest[3]} lines) {slowest[0]:.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
