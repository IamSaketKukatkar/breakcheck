"""Read the files of a git commit without checking it out.

``git archive`` writes the tree of one commit as a tar stream; that stream is
saved (with a size cap) and unpacked by the same careful code used for
sdists. ``git`` is always called with an argument list, never through a shell,
and refs are validated so one cannot be mistaken for an option.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil

# git is run with fixed argument lists and no shell, so the subprocess import is safe here
import subprocess  # nosec B404
from pathlib import Path

from .archive import Limits, safe_unpack
from .errors import BreakcheckError, UsageError

GIT_TIMEOUT = 120.0
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def check_ref(ref: str) -> str:
    if not ref or len(ref) > 255:
        raise UsageError("git ref is empty or too long")
    if ref.startswith("-"):
        raise UsageError(f"git ref may not start with '-': {ref!r}")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in ref):
        raise UsageError("git ref contains control characters")
    return ref


def _git() -> str:
    path = shutil.which("git")
    if not path:
        raise BreakcheckError("git was not found on PATH")
    return path


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"})
    return env


def resolve_commit(repo: Path, ref: str, timeout: float = GIT_TIMEOUT) -> str:
    """Turn a branch, tag or short hash into a full commit hash."""
    check_ref(ref)
    if not os.path.isdir(repo):
        raise UsageError(f"repository folder not found: {repo}")
    cmd = [_git(), "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, env=_env(), check=False)  # nosec B603
    except subprocess.TimeoutExpired:
        raise BreakcheckError(f"git took longer than {timeout:.0f} s to answer") from None
    except OSError as exc:
        raise BreakcheckError(f"cannot run git: {exc.strerror or exc}") from None
    sha = done.stdout.decode("ascii", errors="replace").strip()
    if done.returncode != 0 or not _SHA.match(sha):
        raise UsageError(f"'{ref}' is not a commit in {repo} (or {repo} is not a git repository)")
    return sha


def export_commit(
    repo: Path, sha: str, dest: Path, limits: Limits | None = None, timeout: float = GIT_TIMEOUT
) -> None:
    """Write the Python files of commit ``sha`` into ``dest``."""
    limits = limits or Limits()
    if not _SHA.match(sha):
        raise UsageError("not a full commit hash")
    dest.mkdir(parents=True, exist_ok=True)
    tar_path = dest.parent / (dest.name + ".tar")
    cmd = [_git(), "-C", str(repo), "-c", "core.fsmonitor=", "archive", "--format=tar", sha]
    try:
        with open(tar_path, "wb") as out:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env())  # nosec B603
            try:
                total = 0
                # stdout=PIPE guarantees a stream; the assert only narrows the type
                assert proc.stdout is not None  # nosec B101
                while chunk := proc.stdout.read(1024 * 1024):
                    total += len(chunk)
                    if total > limits.max_archive_bytes:
                        raise BreakcheckError(
                            f"the commit is larger than {limits.max_archive_bytes} bytes as a tar archive"
                        )
                    out.write(chunk)
                code = proc.wait(timeout=timeout)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                if proc.stdout:
                    proc.stdout.close()
        if code != 0:
            raise BreakcheckError(f"git archive failed for commit {sha[:12]}")
        safe_unpack(tar_path, dest, limits)
    except subprocess.TimeoutExpired:
        raise BreakcheckError(f"git archive took longer than {timeout:.0f} s") from None
    except OSError as exc:
        raise BreakcheckError(f"cannot export commit {sha[:12]}: {exc.strerror or exc}") from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tar_path)
