"""Offline evaluation only: prove a sample of static findings by running code.

breakcheck itself never imports or runs the code it analyses. This script is
a separate check on the tool's output. For each case in
examples/evaluation/dynamic_cases.json it

1. installs the OLD release into a throwaway virtual environment,
2. runs a tiny caller script (it should pass),
3. installs the NEW release into the same environment,
4. runs the same script again (it should now fail).

The releases come from the survey's download folder, so run
scripts/survey.py first. Run this only in a scratch folder you can delete.

Usage: python scripts/dynamic_proof.py --work /path/to/scratch/survey --venv /path/to/scratch/venv
"""

from __future__ import annotations

import argparse
import json
import shutil

# fixed argument lists, no shell
import subprocess  # nosec B404
import sys
import venv
from pathlib import Path


def find_file(survey: dict, library: str, version: str) -> str | None:
    for pair in survey["pairs"]:
        if pair["library"] == library:
            if pair["old"] == version:
                return pair["old_file"]
            if pair["new"] == version:
                return pair["new_file"]
    return None


def run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=300, check=False)  # nosec B603


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--venv", required=True, type=Path)
    parser.add_argument("--cases", type=Path, default=Path("examples/evaluation/dynamic_cases.json"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    survey = json.loads((args.work / "survey.json").read_text(encoding="utf-8"))
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    rows = []
    for number, case in enumerate(cases, 1):
        env_dir = args.venv / f"case{number}"
        venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
        python = env_dir / ("Scripts" if sys.platform == "win32" else "bin") / "python"
        script = env_dir / "caller.py"
        script.write_text(case["script"], encoding="utf-8")
        outcome = {}
        for side in ("old", "new"):
            name = find_file(survey, case["library"], case[side])
            cached = next(iter((args.work / "cache" / "files").rglob(f"*-{name}")), None) if name else None
            if cached is None:
                outcome[side] = "release file not found"
                continue
            archive = env_dir / name  # pip needs the original file name
            shutil.copyfile(cached, archive)
            install = [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
            install += ["--force-reinstall"] if case.get("with_deps") else ["--force-reinstall", "--no-deps"]
            done = run([*install, str(archive)], env_dir)
            if done.returncode != 0:
                outcome[side] = "install failed"
                continue
            done = run([str(python), str(script)], env_dir)
            last = done.stderr.strip().splitlines()[-1] if done.stderr.strip() else ""
            last = last.split(" (/")[0].split(" (C:")[0]  # drop the local install path
            outcome[side] = "passes" if done.returncode == 0 else f"fails: {last[:150]}"
        broke = outcome.get("old") == "passes" and str(outcome.get("new", "")).startswith("fails")
        same = outcome.get("old") == "passes" and outcome.get("new") == "passes"
        if outcome.get("old") != "passes":
            verdict = "inconclusive"  # the old release does not run on this Python at all
        elif case["expect"] == "breaks":
            verdict = "confirmed" if broke else "not confirmed"
        else:
            verdict = "false positive confirmed" if same else "unexpected"
        row = {k: case[k] for k in ("library", "old", "new", "rule", "symbol", "expect")}
        row.update(old_run=outcome.get("old"), new_run=outcome.get("new"), verdict=verdict)
        rows.append(row)
        print(f"{verdict:<25} {case['library']} {case['old']} -> {case['new']} {case['symbol']}")
        print(f"    old: {row['old_run']}\n    new: {row['new_run']}")
    if args.out:
        args.out.write_text(
            json.dumps({"python": sys.version.split()[0], "rows": rows}, indent=1), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
