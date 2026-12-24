"""Settings from ``[tool.breakcheck]`` in pyproject.toml, and the baseline file.

Example::

    [tool.breakcheck]
    exclude = ["mypkg.experimental.*"]      # symbol globs to ignore
    private-modules = ["mypkg.internal*"]   # extra modules to treat as private
    ignore-rules = ["BC101", "default-value-changed"]
    zero-policy = "shift"
    fail-on = "semver-violation"
    baseline = "breakcheck-baseline.json"

A baseline is a JSON file listing findings that were reviewed and accepted
(``breakcheck ... --write-baseline FILE`` creates it). Each entry is matched by
its fingerprint, a hash of rule id + symbol + detail.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .diff import Finding
from .errors import UsageError
from .rules import find_rule
from .semver import ZERO_POLICIES

MAX_CONFIG_BYTES = 2 * 1024 * 1024
FAIL_ON = ("breaking", "semver-violation", "never")
BASELINE_FORMAT = 1


@dataclass
class Config:
    exclude: list[str] = field(default_factory=list)
    private_modules: list[str] = field(default_factory=list)
    ignore_rules: list[str] = field(default_factory=list)  # rule ids
    zero_policy: str | None = None
    fail_on: str | None = None
    baseline: str | None = None
    source: str | None = None


def read_limited(path: Path, limit: int = MAX_CONFIG_BYTES) -> bytes:
    """Read a small file with a size cap and one-line errors."""
    if os.path.isdir(path):
        raise UsageError(f"{path} is a folder, not a file")
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except FileNotFoundError:
        raise UsageError(f"file not found: {path}") from None
    except PermissionError:
        raise UsageError(f"permission denied reading {path}") from None
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror or exc}") from None
    if len(data) > limit:
        raise UsageError(f"{path} is larger than {limit} bytes")
    return data


def _string_list(table: dict, key: str, where: str) -> list[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise UsageError(f"{where}: '{key}' must be a list of strings")
    return value


def normalise_rules(names: list[str], where: str) -> list[str]:
    ids = []
    for name in names:
        rule = find_rule(name)
        if rule is None:
            raise UsageError(f"{where}: unknown rule '{name}' (see `breakcheck rules`)")
        ids.append(rule.id)
    return ids


def load_config(path: Path | None) -> Config:
    """Read ``[tool.breakcheck]``. ``path`` None means ./pyproject.toml if it exists."""
    explicit = path is not None
    path = path or Path("pyproject.toml")
    if not explicit and not path.is_file():
        return Config()
    try:
        data = tomllib.loads(read_limited(path).decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise UsageError(f"{path} is not UTF-8 text") from None
    except tomllib.TOMLDecodeError as exc:
        raise UsageError(f"{path} is not valid TOML: {exc}") from None
    tool = data.get("tool", {})
    table = tool.get("breakcheck", {}) if isinstance(tool, dict) else {}
    if not isinstance(table, dict):
        raise UsageError(f"{path}: [tool.breakcheck] must be a table")
    where = f"{path} [tool.breakcheck]"
    known = {"exclude", "private-modules", "ignore-rules", "zero-policy", "fail-on", "baseline"}
    unknown = sorted(set(table) - known)
    if unknown:
        raise UsageError(f"{where}: unknown key '{unknown[0]}'")
    cfg = Config(source=str(path))
    cfg.exclude = _string_list(table, "exclude", where)
    cfg.private_modules = _string_list(table, "private-modules", where)
    cfg.ignore_rules = normalise_rules(_string_list(table, "ignore-rules", where), where)
    for key, allowed, attr in (
        ("zero-policy", ZERO_POLICIES, "zero_policy"),
        ("fail-on", FAIL_ON, "fail_on"),
    ):
        if key in table:
            if table[key] not in allowed:
                raise UsageError(f"{where}: '{key}' must be one of {', '.join(allowed)}")
            setattr(cfg, attr, table[key])
    if "baseline" in table:
        if not isinstance(table["baseline"], str):
            raise UsageError(f"{where}: 'baseline' must be a file path")
        cfg.baseline = str(path.parent / table["baseline"])
    return cfg


def load_baseline(path: Path) -> dict[str, str]:
    """Return fingerprint -> reason from a baseline file."""
    try:
        data = json.loads(read_limited(path, 32 * 1024 * 1024).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise UsageError(f"baseline {path} is not valid JSON") from None
    entries = data.get("accepted") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise UsageError(f"baseline {path} has no 'accepted' list")
    accepted: dict[str, str] = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("fingerprint"), str):
            accepted[entry["fingerprint"]] = str(entry.get("reason", ""))
    return accepted


def atomic_write(path: Path, text: str) -> None:
    """Write through a temp file in the same folder, then rename over the target."""
    folder = path.parent if str(path.parent) else Path(".")
    try:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=path.name + ".", suffix=".tmp")
    except OSError as exc:
        raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        if os.name == "posix":
            umask = os.umask(0)  # mkstemp creates 0600; reports should get normal file permissions
            os.umask(umask)
            os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from None


def write_baseline(path: Path, findings: list[Finding]) -> int:
    entries = [
        {
            "fingerprint": f.fingerprint,
            "rule": f.rule,
            "symbol": f.symbol,
            "reason": "accepted when the baseline was written",
        }
        for f in findings
        if f.level != "minor"
    ]
    text = json.dumps({"format": BASELINE_FORMAT, "accepted": entries}, indent=2, ensure_ascii=False)
    atomic_write(path, text + "\n")
    return len(entries)


def apply_filters(
    findings: list[Finding], exclude: list[str], ignore_rules: list[str], baseline: dict[str, str]
) -> tuple[list[Finding], list[Finding]]:
    """Split findings into (kept, suppressed)."""
    kept: list[Finding] = []
    suppressed: list[Finding] = []
    ignored = set(ignore_rules)
    for f in findings:
        if f.rule in ignored:
            f.suppressed_by = "ignore-rules"
        elif any(fnmatch.fnmatchcase(f.symbol, pattern) for pattern in exclude):
            f.suppressed_by = "exclude"
        elif f.fingerprint in baseline:
            f.suppressed_by = "baseline"
        (suppressed if f.suppressed_by else kept).append(f)
    return kept, suppressed
