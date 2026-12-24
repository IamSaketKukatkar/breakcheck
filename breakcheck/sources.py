"""Turn a folder that holds a distribution into (import name, path) roots.

Handles the three shapes people have on disk: an unpacked wheel
(``pkg/ pkg-1.0.dist-info/``), an unpacked sdist or repository checkout
(``pkg-1.0/ {pkg/ | src/pkg/ | pkg.py} PKG-INFO``), or the package folder itself.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .errors import BreakcheckError, UsageError
from .pep440 import InvalidVersion, Version

SKIP_TOP = frozenset(
    {
        "tests", "test", "testing", "docs", "doc", "examples", "example", "benchmarks", "benchmark",
        "bench", "scripts", "tools", "build", "dist", "ci", "samples", "demo", "demos", "site-packages",
        "node_modules", "venv", "env",
    }
)  # fmt: skip
SKIP_FILES = frozenset(
    {
        "setup", "conftest", "noxfile", "fabfile", "tasks", "versioneer", "ez_setup", "distribute_setup",
        "bootstrap", "runtests", "run_tests", "manage", "dodo", "release", "make", "test", "tests", "docs",
    }
)  # fmt: skip
_METADATA_CAP = 256 * 1024


def _read_small(path: Path) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read(_METADATA_CAP).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _listdir(path: Path) -> list[Path]:
    try:
        return sorted(p for p in path.iterdir() if not p.name.startswith("."))
    except OSError as exc:
        raise BreakcheckError(f"cannot list {path}: {exc.strerror or exc}") from None


def _unwrap(root: Path) -> Path:
    """Step into the single ``name-version/`` folder an sdist wraps everything in."""
    entries = _listdir(root)
    dirs = [p for p in entries if p.is_dir() and not p.is_symlink()]
    has_python = any(p.suffix == ".py" for p in entries if p.is_file())
    if (
        len(dirs) == 1
        and not has_python
        and not (dirs[0] / "__init__.py").exists()
        and not dirs[0].name.endswith((".dist-info", ".data", ".egg-info"))
    ):
        return dirs[0]
    return root


def _metadata_dirs(bases: list[Path]) -> list[Path]:
    found = []
    for base in bases:
        if base.is_dir():
            found += [
                p for p in _listdir(base) if p.is_dir() and p.name.endswith((".dist-info", ".egg-info"))
            ]
    return found


def detect_version(root: Path) -> str | None:
    """Read ``Version:`` from PKG-INFO / METADATA if the folder has one."""
    base = _unwrap(root) if root.is_dir() else root.parent
    candidates = [base / "PKG-INFO"]
    for meta in _metadata_dirs([base, base / "src"]):
        candidates += [meta / "METADATA", meta / "PKG-INFO"]
    for path in candidates:
        if path.is_file():
            for line in _read_small(path).splitlines()[:300]:
                if line.lower().startswith("version:"):
                    return line.split(":", 1)[1].strip() or None
                if not line.strip():
                    break
    return None


def version_from_filename(name: str) -> str | None:
    """``requests-2.31.0-py3-none-any.whl`` or ``requests-2.31.0.tar.gz`` -> ``2.31.0``."""
    lowered = name.lower()
    for suffix in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".zip", ".tar", ".whl", ".egg"):
        if lowered.endswith(suffix):
            stem = name[: -len(suffix)]
            break
    else:
        return None
    pieces = stem.split("-")
    candidates = pieces[1:2] if lowered.endswith(".whl") else pieces[:0:-1]
    for piece in candidates:
        try:
            Version.parse(piece)
            return piece
        except InvalidVersion:
            continue
    return None


def version_from_ref(ref: str) -> str | None:
    """``v2.31.0``, ``release-1.2`` or ``refs/tags/1.0`` -> the version, if the ref has one."""
    tail = ref.rsplit("/", 1)[-1]
    match = re.search(r"\d", tail)
    if not match:
        return None
    text = tail[match.start() :]
    try:
        Version.parse(text)
        return text
    except InvalidVersion:
        return None


def _package_at(base: Path, name: str) -> Path | None:
    folder = base / name
    if folder.is_dir() and not folder.is_symlink():
        return folder
    module = base / f"{name}.py"
    if module.is_file() and not module.is_symlink():
        return module
    return None


def find_roots(root: Path, wanted: list[str] | None = None) -> list[tuple[str, Path]]:
    """Find the importable top-level packages / modules of the distribution at ``root``."""
    if not os.path.exists(root):
        raise UsageError(f"path not found: {root}")
    if root.is_file():
        if root.suffix != ".py" or not root.stem.isidentifier():
            raise UsageError(f"{root} is not a Python module, a folder or an archive")
        return [(root.stem, root)]
    if (root / "__init__.py").is_file():
        name = root.resolve().name
        if not name.isidentifier():
            raise UsageError(f"folder name {name!r} is not a valid package name")
        return [(name, root)]
    base = _unwrap(root)
    entries = _listdir(base)
    is_wheel = any(p.is_dir() and p.name.endswith(".dist-info") for p in entries)
    bases = [base] if is_wheel else [base, base / "src", base / "lib"]
    bases = [b for b in bases if b.is_dir()]

    names = list(wanted or [])
    if not names:
        for meta in _metadata_dirs(bases):
            top = meta / "top_level.txt"
            if top.is_file():
                names += [n.strip() for n in _read_small(top).splitlines() if n.strip().isidentifier()]
        names = [n for n in dict.fromkeys(names) if n not in SKIP_TOP or is_wheel]
    roots: list[tuple[str, Path]] = []
    for name in names:
        for candidate in bases:
            found = _package_at(candidate, name)
            if found is not None:
                roots.append((name, found))
                break
        else:
            if wanted:
                raise UsageError(f"package '{name}' not found under {root}")
    if roots:
        return roots

    modules: list[tuple[str, Path]] = []
    for candidate in bases:
        inner = candidate != base or is_wheel
        for path in _listdir(candidate):
            if path.is_symlink():
                continue
            if path.is_dir():
                if not path.name.isidentifier() or (path.name in SKIP_TOP and not is_wheel):
                    continue
                if (path / "__init__.py").is_file() or (is_wheel and any(path.rglob("*.py"))):
                    roots.append((path.name, path))
            elif path.suffix == ".py" and path.stem.isidentifier() and path.stem not in SKIP_FILES:
                (roots if inner else modules).append((path.stem, path))
    if not roots:
        roots = modules  # a single-file distribution such as six.py
    if not roots:
        raise BreakcheckError(f"no Python package found under {root} (use --package NAME to point at one)")
    return roots
