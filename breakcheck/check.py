"""The pipeline: two inputs -> two snapshots -> findings -> semver verdict."""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .archive import Limits, is_archive_name, safe_unpack
from .config import apply_filters, read_limited
from .diff import Finding, count_levels, diff_snapshots
from .errors import BreakcheckError, UsageError
from .extract import extract_api
from .model import Snapshot
from .semver import Verdict, judge
from .sources import detect_version, find_roots, version_from_filename


@dataclass
class Options:
    packages: list[str] | None = None
    private_modules: tuple[str, ...] = ()
    exclude: list[str] = field(default_factory=list)
    ignore_rules: list[str] = field(default_factory=list)
    baseline: dict[str, str] = field(default_factory=dict)
    zero_policy: str = "shift"
    strict_additions: bool = False
    limits: Limits = field(default_factory=Limits)


@dataclass
class CheckResult:
    old: Snapshot
    new: Snapshot
    old_label: str
    new_label: str
    findings: list[Finding]
    suppressed: list[Finding]
    verdict: Verdict
    seconds: float = 0.0

    @property
    def counts(self) -> dict[str, int]:
        return count_levels(self.findings)

    def to_dict(self) -> dict:
        from . import __version__

        return {
            "tool": {"name": "breakcheck", "version": __version__},
            "old": _side(self.old_label, self.old),
            "new": _side(self.new_label, self.new),
            "verdict": self.verdict.to_dict(),
            "counts": self.counts,
            "suppressed": len(self.suppressed),
            "findings": [f.to_dict() for f in self.findings],
        }


def _side(label: str, snap: Snapshot) -> dict:
    return {
        "label": label,
        "version": snap.version,
        "packages": snap.packages,
        "modules": len(snap.modules),
        "public_names": len(snap.paths),
        "files": snap.files,
        "lines": snap.lines,
        "skipped_files": snap.skipped,
    }


def snapshot_from_dir(root: Path, version: str | None, options: Options) -> Snapshot:
    roots = find_roots(root, options.packages)
    # show files relative to the folder that contains the package, so paths read "pkg/mod.py"
    display = root.parent if (not root.is_dir() or any(path == root for _, path in roots)) else root
    snap = extract_api(roots, version or detect_version(root), options.private_modules, display)
    if not snap.files and snap.skipped:
        raise BreakcheckError(f"no Python file under {root} could be parsed ({snap.skipped[0]})")
    return snap


def load_snapshot(spec: str, version: str | None, options: Options) -> Snapshot:
    """Build a snapshot from a folder, a wheel/sdist, a module file or a saved snapshot JSON."""
    path = Path(spec)
    if not os.path.exists(path):
        raise UsageError(f"path not found: {spec}")
    if os.path.isdir(path):
        return snapshot_from_dir(path, version, options)
    if path.suffix == ".json":
        try:
            snap = Snapshot.from_dict(json.loads(read_limited(path, 512 * 1024 * 1024).decode("utf-8-sig")))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            raise UsageError(f"{spec} is not a breakcheck snapshot: {exc}") from None
        snap.version = version or snap.version
        return snap
    if is_archive_name(path.name):
        with tempfile.TemporaryDirectory(prefix="breakcheck-") as tmp:
            dest = Path(tmp) / "unpacked"
            safe_unpack(path, dest, options.limits)
            guessed = version or detect_version(dest) or version_from_filename(path.name)
            return snapshot_from_dir(dest, guessed, options)
    if path.suffix == ".py":
        return snapshot_from_dir(path, version, options)
    raise UsageError(f"{spec} is not a folder, a .py file, a wheel/sdist archive or a snapshot .json")


def compare(old: Snapshot, new: Snapshot, old_label: str, new_label: str, options: Options) -> CheckResult:
    started = time.perf_counter()
    findings, suppressed = apply_filters(
        diff_snapshots(old, new), options.exclude, options.ignore_rules, options.baseline
    )
    counts = count_levels(findings)
    verdict = judge(
        old.version,
        new.version,
        counts["breaking"],
        counts["minor"],
        options.zero_policy,
        options.strict_additions,
    )
    return CheckResult(
        old, new, old_label, new_label, findings, suppressed, verdict, time.perf_counter() - started
    )
