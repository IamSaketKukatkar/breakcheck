"""Plain terminal report."""

from __future__ import annotations

from .. import __version__
from ..check import CheckResult
from ..diff import Finding
from ..rules import BREAKING, MINOR, WARNING

_HEADINGS = {BREAKING: "BREAKING", WARNING: "WARNINGS (may break, not counted)", MINOR: "ADDITIONS"}


def describe_side(label: str, version: str | None) -> str:
    if version and version not in label:
        return f"{label} ({version})"
    return label


def _block(f: Finding) -> list[str]:
    where = f" [{f.file}:{f.line}]" if f.file and f.line else ""
    lines = [f"  {f.rule} {f.slug}: {f.symbol}{where}", f"      {f.message}"]
    if f.old:
        lines.append(f"      old: {f.old}")
    if f.new:
        lines.append(f"      new: {f.new}")
    if f.aliases:
        lines.append(f"      also reachable as: {', '.join(f.aliases)}")
    return lines


def render_text(result: CheckResult, show_additions: bool = False) -> str:
    counts = result.counts
    old, new = result.old, result.new
    out = [
        f"breakcheck {__version__}: {describe_side(result.old_label, old.version)} -> "
        f"{describe_side(result.new_label, new.version)}",
        f"  packages: {', '.join(new.packages or old.packages) or '(none)'}; "
        f"public names: {len(old.paths)} -> {len(new.paths)}; "
        f"modules: {len(old.modules)} -> {len(new.modules)}; "
        f"files parsed: {old.files} + {new.files}",
    ]
    skipped = len(old.skipped) + len(new.skipped)
    if skipped:
        first = (old.skipped + new.skipped)[0]
        out.append(f"  note: {skipped} file(s) could not be parsed and were skipped (first: {first})")
    out.append("")
    for level in (BREAKING, WARNING, MINOR):
        items = [f for f in result.findings if f.level == level]
        if not items:
            continue
        out.append(f"{_HEADINGS[level]} ({len(items)})")
        if level == MINOR and not show_additions:
            out.append("  (not listed; use --show-additions)")
        else:
            for f in items:
                out.extend(_block(f))
        out.append("")
    if result.suppressed:
        out.append(f"Suppressed by config or baseline: {len(result.suppressed)}")
    out.append(f"Summary: {counts[BREAKING]} breaking, {counts[WARNING]} warnings, {counts[MINOR]} additions")
    verdict = result.verdict
    out.append(f"Semver verdict: {verdict.status.upper()}. {verdict.reason}")
    for note in verdict.notes or []:
        out.append(f"  note: {note}")
    return "\n".join(out) + "\n"
