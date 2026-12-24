"""Measure recall on documented breaking changes.

Reads examples/evaluation/known_breaks.json, and for each entry compares the
named release with the release just before it (using the snapshots that
scripts/survey.py saved) and checks whether breakcheck reports a finding on
the named symbol.

Usage: python scripts/recall.py --work /path/to/scratch/survey [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from breakcheck.check import Options, compare
from breakcheck.model import Snapshot
from breakcheck.pep440 import Version


def load(path: Path) -> Snapshot:
    return Snapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--known", type=Path, default=Path("examples/evaluation/known_breaks.json"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    known = json.loads(args.known.read_text(encoding="utf-8"))
    rows = []
    for entry in known["entries"]:
        folder = args.work / "snapshots" / entry["library"]
        versions = sorted(Version.parse(p.stem) for p in folder.glob("*.json"))
        target = Version.parse(entry["version"])
        row = dict(entry)
        if entry.get("excluded"):
            row.update(result="excluded", previous=None, found=[])
            rows.append(row)
            continue
        if target not in versions or versions.index(target) == 0:
            row.update(result="not-checked", previous=None, found=[])
            rows.append(row)
            continue
        previous = versions[versions.index(target) - 1]
        old = load(folder / f"{previous.text}.json")
        new = load(folder / f"{target.text}.json")
        result = compare(old, new, previous.text, target.text, Options())
        hits = [
            f
            for f in result.findings
            if f.level != "minor"
            and (entry["needle"] in f.symbol or any(entry["needle"] in a for a in f.aliases))
            and entry.get("detail", "") in f.message
        ]
        existed = any(entry["needle"] in path for path in old.paths) or any(
            entry["needle"].rsplit(".", 1)[0] in path for path in old.paths
        )
        if any(f.level == "breaking" for f in hits):
            outcome = "detected"
        elif hits:
            outcome = "warning-only"
        else:
            outcome = "missed"
        row.update(
            result=outcome,
            previous=previous.text,
            symbol_in_old_api=existed,
            found=[f"{f.rule} {f.symbol}" for f in hits][:3],
        )
        rows.append(row)
    for row in rows:
        print(
            f"{row['result']:<13} {row['library']} {row.get('previous')} -> {row['version']}: {row['needle']} {row['found'][:1]}"
        )
    counted = [r for r in rows if r["result"] not in ("not-checked", "excluded")]
    detected = sum(1 for r in counted if r["result"] == "detected")
    warned = sum(1 for r in counted if r["result"] == "warning-only")
    print(
        f"detected as breaking: {detected}/{len(counted)}; as warning only: {warned}; missed: {len(counted) - detected - warned}"
    )
    if args.out:
        summary = {"entries": len(counted), "detected": detected, "warning_only": warned}
        summary["missed"] = len(counted) - detected - warned
        args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
