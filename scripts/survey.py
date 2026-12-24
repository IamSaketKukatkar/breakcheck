"""Run breakcheck over the release history of many PyPI libraries.

For every library in the list: ask PyPI for its releases, keep the final
releases (no pre/dev/post releases, nothing yanked) that have a pure-Python
wheel or an sdist, download each one (hash-verified, cached), extract its API
snapshot statically, and compare every pair of neighbours in version order.

Usage:
    python scripts/survey.py --work /path/to/scratch [--libs scripts/survey_libraries.txt]

Everything downloaded stays under --work. The result is --work/survey.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from breakcheck.archive import safe_unpack
from breakcheck.check import Options, compare
from breakcheck.errors import BreakcheckError
from breakcheck.extract import extract_api
from breakcheck.model import Snapshot
from breakcheck.pep440 import InvalidVersion, Version, classify_bump
from breakcheck.pypi import PyPIClient, pick_file
from breakcheck.sources import find_roots


def read_libs(path: Path) -> list[tuple[str, int | None, list[str]]]:
    """Lines look like ``project [<MAJOR] [import=name1,name2]``."""
    libs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split("#")[0].split()
        if not words:
            continue
        name, bound, imports = words[0], None, [words[0].replace("-", "_")]
        for word in words[1:]:
            if word.startswith("<"):
                bound = int(word[1:])
            elif word.startswith("import="):
                imports = word[7:].split(",")
        libs.append((name, bound, imports))
    return libs


def final_releases(project: dict, below_major: int | None) -> list[tuple[Version, dict]]:
    out = []
    for text, files in project.get("releases", {}).items():
        try:
            version = Version.parse(text)
        except InvalidVersion:
            continue
        if not version.is_final or version.local:
            continue
        if below_major is not None and version.part(0) >= below_major:
            continue
        files = [f for f in files if not f.get("yanked")]
        try:
            out.append((version, pick_file(files)))
        except BreakcheckError:
            continue
    out.sort(key=lambda item: item[0])
    return out


def extract_one(job: tuple[str, str, str, str, list[str]]) -> tuple[str, str, float, str | None]:
    name, version, archive, snap_path, imports = job
    if Path(snap_path).is_file():
        return name, version, 0.0, None
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="bc-survey-") as tmp:
            dest = Path(tmp) / "u"
            safe_unpack(Path(archive), dest)
            roots = []
            for import_name in imports:
                try:
                    roots += find_roots(dest, [import_name])
                except BreakcheckError:
                    continue  # older releases may not ship every import name
            if not roots:
                raise BreakcheckError(f"none of the import names {imports} found in {Path(archive).name}")
            snap = extract_api(roots, version, display_root=dest)
            if not snap.files:
                raise BreakcheckError(f"no file of {Path(archive).name} could be parsed: {snap.skipped[:1]}")
    except BreakcheckError as exc:
        return name, version, 0.0, str(exc)
    Path(snap_path).parent.mkdir(parents=True, exist_ok=True)
    Path(snap_path).write_text(json.dumps(snap.to_dict()), encoding="utf-8")
    return name, version, time.perf_counter() - started, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--libs", type=Path, default=Path(__file__).with_name("survey_libraries.txt"))
    parser.add_argument("--threads", type=int, default=6)
    args = parser.parse_args()
    work: Path = args.work
    client = PyPIClient(cache_dir=work / "cache", timeout=60)
    libs = read_libs(args.libs)

    plan: dict[str, list[tuple[Version, dict]]] = {}
    imports_of = {name: imports for name, _, imports in libs}
    for name, bound, _ in libs:
        plan[name] = final_releases(client.project(name), bound)
        print(f"{name}: {len(plan[name])} final releases", flush=True)

    downloads = [(name, version, info) for name, items in plan.items() for version, info in items]
    archives: dict[tuple[str, str], str] = {}
    failures: list[dict] = []

    def fetch(item):
        name, version, info = item
        try:
            return name, str(version), str(client.download(info)), None
        except BreakcheckError as exc:
            return name, str(version), None, str(exc)

    with ThreadPoolExecutor(args.threads) as pool:
        for name, version, path, error in pool.map(fetch, downloads):
            if error:
                failures.append({"library": name, "version": version, "stage": "download", "error": error})
            else:
                archives[(name, version)] = path
    print(f"downloaded/cached {len(archives)} files, {len(failures)} failures", flush=True)

    jobs = [
        (name, version, path, str(work / "snapshots" / name / f"{version}.json"), imports_of[name])
        for (name, version), path in archives.items()
    ]
    usable: set[tuple[str, str]] = set()
    with ProcessPoolExecutor() as pool:
        for name, version, _seconds, error in pool.map(extract_one, jobs, chunksize=4):
            if error:
                failures.append({"library": name, "version": version, "stage": "extract", "error": error})
            else:
                usable.add((name, version))
    print(f"snapshots: {len(usable)}", flush=True)

    pairs = []
    for name, items in plan.items():
        versions = [str(v) for v, _ in items if (name, str(v)) in usable]
        file_of = {str(v): info["filename"] for v, info in items}
        previous = None
        for version in versions:
            snap = Snapshot.from_dict(
                json.loads((work / "snapshots" / name / f"{version}.json").read_text(encoding="utf-8"))
            )
            if previous is not None:
                old_version, old_snap = previous
                result = compare(old_snap, snap, old_version, version, Options())
                bump = classify_bump(Version.parse(old_version), Version.parse(version))
                pairs.append(
                    {
                        "library": name,
                        "old": old_version,
                        "new": version,
                        "old_file": file_of[old_version],
                        "new_file": file_of[version],
                        "bump": bump,
                        "zero": Version.parse(version).part(0) == 0,
                        "verdict": result.verdict.status,
                        "unparsed_files": len(old_snap.skipped) + len(snap.skipped),
                        "counts": result.counts,
                        "public_names": len(snap.paths),
                        "breaking": [
                            {
                                "rule": f.rule,
                                "symbol": f.symbol,
                                "old": f.old,
                                "new": f.new,
                                "message": f.message,
                            }
                            for f in result.findings
                            if f.level == "breaking"
                        ],
                        "warning_rules": sorted(f.rule for f in result.findings if f.level == "warning"),
                    }
                )
            previous = (version, snap)
    out = {
        "date": time.strftime("%Y-%m-%d"),
        "libraries": [name for name, _, _ in libs],
        "releases": len(usable),
        "failures": failures,
        "pairs": pairs,
    }
    (work / "survey.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"pairs: {len(pairs)}; wrote {work / 'survey.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
