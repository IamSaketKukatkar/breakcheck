"""Turn the survey's raw result into the small summary that is committed.

Usage: python scripts/summarize.py /path/to/scratch/survey.json examples/survey

Writes summary.json (the numbers quoted in the README) and
flagged_releases.json (every flagged release pair with its findings, so each
one can be checked against the project's own changelog).
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path


def group(pair: dict) -> str:
    return ("0.x " if pair["zero"] else "1.0+ ") + pair["bump"]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    survey = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    pairs = survey["pairs"]
    clean = [p for p in pairs if not p["unparsed_files"]]
    by_group: dict[str, dict[str, int]] = {}
    for pair in clean:
        row = by_group.setdefault(group(pair), {"pairs": 0, "with_breaking_finding": 0})
        row["pairs"] += 1
        row["with_breaking_finding"] += 1 if pair["counts"]["breaking"] else 0
    flagged = [p for p in clean if p["verdict"] == "violation"]
    rules = collections.Counter(b["rule"] for p in flagged for b in p["breaking"])
    pairs_per_rule = collections.Counter(r for p in flagged for r in {b["rule"] for b in p["breaking"]})
    libraries = {}
    for name in survey["libraries"]:
        mine = [p for p in clean if p["library"] == name]
        libraries[name] = {
            "pairs_checked": len(mine),
            "flagged": sum(1 for p in mine if p["verdict"] == "violation"),
        }
    summary = {
        "date": survey["date"],
        "libraries": len(survey["libraries"]),
        "releases_analysed": survey["releases"],
        "releases_not_analysable": len(survey["failures"]),
        "pairs_compared": len(pairs),
        "pairs_set_aside_unparsed_files": len(pairs) - len(clean),
        "pairs_checked": len(clean),
        "by_bump": dict(sorted(by_group.items())),
        "flagged_pairs_default_policy": len(flagged),
        "libraries_with_a_flagged_pair": sum(1 for v in libraries.values() if v["flagged"]),
        "breaking_findings_in_flagged_pairs": sum(rules.values()),
        "findings_by_rule": dict(rules.most_common()),
        "flagged_pairs_by_rule": dict(pairs_per_rule.most_common()),
        "by_library": libraries,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    listing = [
        {
            "library": p["library"],
            "old": p["old"],
            "new": p["new"],
            "bump": p["bump"],
            "findings": [{"rule": b["rule"], "symbol": b["symbol"]} for b in p["breaking"]],
        }
        for p in flagged
    ]
    (out / "flagged_releases.json").write_text(json.dumps(listing, indent=0) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("by_library",)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
