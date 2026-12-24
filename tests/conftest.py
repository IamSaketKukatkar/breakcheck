from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from breakcheck.check import Options, compare, snapshot_from_dir
from breakcheck.diff import Finding


def write_tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")
    return root


@pytest.fixture
def tree(tmp_path):
    """Return a function that writes {relative path: source} under a fresh folder."""
    counter = iter(range(1000))

    def make(files: dict[str, str]) -> Path:
        return write_tree(tmp_path / f"tree{next(counter)}", files)

    return make


@pytest.fixture
def api(tree):
    """Snapshot of a package given as {file: source}; files live under pkg/."""

    def make(files: dict[str, str], version: str | None = None):
        root = tree({f"pkg/{name}": text for name, text in files.items()})
        return snapshot_from_dir(root / "pkg", version, Options())

    return make


@pytest.fixture
def changes(api):
    """Findings between two versions of pkg/, given as {file: source} dicts (or one module's source)."""

    def make(old, new) -> list[Finding]:
        old = {"__init__.py": old} if isinstance(old, str) else old
        new = {"__init__.py": new} if isinstance(new, str) else new
        return compare(api(old), api(new), "old", "new", Options()).findings

    return make


def rules_of(findings: list[Finding], level: str | None = None) -> list[str]:
    return sorted(f.rule for f in findings if level is None or f.level == level)
