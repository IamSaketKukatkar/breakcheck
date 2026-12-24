"""Unpack wheels and sdists without trusting them.

Archives come from the internet, so every member is checked before anything
is written:

* a name that is absolute (``/etc/x``, ``C:\\x``) or climbs out with ``..``
  stops the whole unpack with an error (the classic "zip slip" attack);
* symbolic links, hard links, devices and FIFOs are never created; they are
  counted and skipped;
* each member and the archive as a whole have size caps, checked against the
  declared sizes first and again against the bytes actually produced while
  decompressing (so a "zip bomb" with a lying header is cut off);
* the number of members is capped;
* only the files breakcheck reads are written at all: ``*.py`` and a few
  metadata files. ``tarfile.extractall`` / ``ZipFile.extractall`` are never used.
"""

from __future__ import annotations

import os
import re
import stat
import tarfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from .errors import BreakcheckError, UnsafeArchiveError

_DRIVE = re.compile(r"^[A-Za-z]:")
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)
_KEEP_NAMES = frozenset({"PKG-INFO", "METADATA", "top_level.txt", "pyproject.toml"})
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_archive_bytes: int = 256 * 1024 * 1024  # the compressed file on disk
    max_member_bytes: int = 64 * 1024 * 1024  # one unpacked member
    max_total_bytes: int = 1024 * 1024 * 1024  # all unpacked members together
    max_members: int = 100_000


@dataclass
class UnpackReport:
    written: int = 0
    bytes_written: int = 0
    members: int = 0
    skipped_links: int = 0
    skipped_special: int = 0


def safe_parts(name: str) -> list[str] | None:
    """Split an archive member name into safe path parts.

    Raises ``UnsafeArchiveError`` for absolute paths and ``..``; returns None
    for names that are merely unusable (empty, reserved on Windows).
    """
    if "\x00" in name:
        raise UnsafeArchiveError("archive member name contains a NUL byte")
    unified = name.replace("\\", "/")
    if unified.startswith("/") or _DRIVE.match(unified):
        raise UnsafeArchiveError(f"archive member has an absolute path: {name!r}")
    parts = [p for p in unified.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UnsafeArchiveError(f"archive member climbs out of the folder with '..': {name!r}")
    if not parts:
        return None
    for part in parts:
        if ":" in part or _WINDOWS_RESERVED.match(part) or part.endswith((" ", ".")) or len(part) > 240:
            return None
        if any(ord(ch) < 32 for ch in part):
            return None
    return parts


def _wanted(parts: list[str]) -> bool:
    last = parts[-1]
    return last.endswith(".py") or last in _KEEP_NAMES


def _target(dest: Path, parts: list[str]) -> Path:
    target = dest.joinpath(*parts)
    # Belt and braces: after joining, the path must still be inside dest.
    root = os.path.realpath(dest)
    parent = os.path.realpath(target.parent)
    if os.path.commonpath([root, parent]) != root:
        raise UnsafeArchiveError(f"archive member would be written outside the folder: {'/'.join(parts)!r}")
    return target


def _copy_capped(src, target: Path, cap: int, name: str) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.is_dir():
        raise UnsafeArchiveError(f"archive member collides with an existing folder or link: {name!r}")
    written = 0
    with open(target, "wb") as out:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > cap:
                raise UnsafeArchiveError(f"archive member {name!r} unpacks to more than {cap} bytes")
            out.write(chunk)
    return written


class _Budget:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.report = UnpackReport()
        self.declared = 0

    def member(self, name: str, size: int) -> None:
        self.report.members += 1
        if self.report.members > self.limits.max_members:
            raise UnsafeArchiveError(f"archive has more than {self.limits.max_members} members")
        if size > self.limits.max_member_bytes:
            raise UnsafeArchiveError(
                f"archive member {name!r} is {size} bytes, over the {self.limits.max_member_bytes} byte cap"
            )
        self.declared += max(size, 0)
        if self.declared > self.limits.max_total_bytes:
            raise UnsafeArchiveError(
                f"archive unpacks to more than {self.limits.max_total_bytes} bytes in total"
            )

    def wrote(self, count: int) -> None:
        self.report.written += 1
        self.report.bytes_written += count
        if self.report.bytes_written > self.limits.max_total_bytes:
            raise UnsafeArchiveError(
                f"archive unpacks to more than {self.limits.max_total_bytes} bytes in total"
            )


def _unpack_zip(archive: Path, dest: Path, budget: _Budget) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = safe_parts(info.filename)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                budget.report.skipped_links += 1
                continue
            if info.is_dir() or (mode and not stat.S_ISREG(mode) and stat.S_IFMT(mode)):
                budget.report.skipped_special += 0 if info.is_dir() else 1
                continue
            budget.member(info.filename, info.file_size)
            if parts is None or not _wanted(parts) or info.flag_bits & 0x1:  # 0x1 = encrypted
                continue
            with zf.open(info) as src:
                budget.wrote(
                    _copy_capped(src, _target(dest, parts), budget.limits.max_member_bytes, info.filename)
                )


def _unpack_tar(archive: Path, dest: Path, budget: _Budget) -> None:
    with tarfile.open(archive, mode="r:*") as tf:
        for member in tf:
            parts = safe_parts(member.name)
            if member.issym() or member.islnk():
                budget.report.skipped_links += 1
                continue
            if not member.isfile():
                if not member.isdir():
                    budget.report.skipped_special += 1
                continue
            budget.member(member.name, member.size)
            if parts is None or not _wanted(parts):
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            with src:
                budget.wrote(
                    _copy_capped(src, _target(dest, parts), budget.limits.max_member_bytes, member.name)
                )


def is_archive_name(name: str) -> bool:
    lowered = name.lower()
    return lowered.endswith((".whl", ".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar", ".egg"))


def safe_unpack(archive: Path, dest: Path, limits: Limits | None = None) -> UnpackReport:
    """Unpack the Python sources of a wheel or sdist into ``dest`` (an empty folder)."""
    limits = limits or Limits()
    if os.path.isdir(archive):
        raise BreakcheckError(f"{archive} is a folder, not an archive")
    try:
        size = os.path.getsize(archive)
    except FileNotFoundError:
        raise BreakcheckError(f"file not found: {archive}") from None
    except OSError as exc:
        raise BreakcheckError(f"cannot read {archive}: {exc.strerror or exc}") from None
    if size > limits.max_archive_bytes:
        raise UnsafeArchiveError(
            f"{archive.name} is {size} bytes, over the {limits.max_archive_bytes} byte cap"
        )
    budget = _Budget(limits)
    try:
        dest.mkdir(parents=True, exist_ok=True)
        if zipfile.is_zipfile(archive):
            _unpack_zip(archive, dest, budget)
        elif tarfile.is_tarfile(archive):
            _unpack_tar(archive, dest, budget)
        else:
            raise BreakcheckError(f"{archive.name} is not a zip or tar archive")
    except PermissionError:
        raise BreakcheckError(f"permission denied while unpacking {archive.name}") from None
    except (
        zipfile.BadZipFile,
        tarfile.TarError,
        zlib.error,
        EOFError,
        NotImplementedError,
        RuntimeError,
    ) as exc:
        raise BreakcheckError(
            f"{archive.name} is damaged or not a valid archive ({exc.__class__.__name__})"
        ) from None
    except OSError as exc:
        raise BreakcheckError(f"cannot unpack {archive.name}: {exc.strerror or exc}") from None
    return budget.report
