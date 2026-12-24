"""Markdown report, sized for a pull-request comment."""

from __future__ import annotations

from ..check import CheckResult
from ..diff import Finding
from ..rules import BREAKING, MINOR, WARNING
from .text import describe_side

MAX_ROWS = 200  # GitHub comments are capped at 65,536 characters


def md_escape(text: object) -> str:
    """Escape text for a Markdown table cell (and neutralise HTML)."""
    value = str(text).replace("\\", "\\\\")
    for ch in "|`*_[]<>#~":
        value = value.replace(ch, "\\" + ch)
    return value.replace("\r", " ").replace("\n", " ")


def md_code(text: object) -> str:
    """Inline code that cannot be closed early by a backtick in the text."""
    value = str(text).replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    fence = "``" if "`" in value else "`"
    pad = " " if "`" in value else ""
    return f"{fence}{pad}{value}{pad}{fence}"


def _table(items: list[Finding]) -> list[str]:
    rows = ["| Rule | Symbol | What changed | Old | New |", "| --- | --- | --- | --- | --- |"]
    for f in items[:MAX_ROWS]:
        rows.append(
            f"| {f.rule} {md_escape(f.slug)} | {md_code(f.symbol)} | {md_escape(f.message)} | "
            f"{md_code(f.old) if f.old else ''} | {md_code(f.new) if f.new else ''} |"
        )
    if len(items) > MAX_ROWS:
        rows.append(f"| | | ... and {len(items) - MAX_ROWS} more | | |")
    return rows


def render_markdown(result: CheckResult, show_additions: bool = False) -> str:
    counts = result.counts
    verdict = result.verdict
    mark = {"ok": "OK", "violation": "VIOLATION", "unknown": "UNKNOWN"}[verdict.status]
    out = [
        "## breakcheck: public API changes",
        "",
        f"**{md_escape(describe_side(result.old_label, result.old.version))}** -> "
        f"**{md_escape(describe_side(result.new_label, result.new.version))}**",
        "",
        f"**Semver verdict: {mark}.** {md_escape(verdict.reason)}",
        "",
        f"{counts[BREAKING]} breaking, {counts[WARNING]} warnings, {counts[MINOR]} additions"
        + (f", {len(result.suppressed)} suppressed" if result.suppressed else ""),
        "",
    ]
    for note in verdict.notes or []:
        out += [f"> {md_escape(note)}", ""]
    breaking = [f for f in result.findings if f.level == BREAKING]
    if breaking:
        out += ["### Breaking changes", "", *_table(breaking), ""]
    for level, title in ((WARNING, "Warnings (may break, not counted)"), (MINOR, "Additions")):
        items = [f for f in result.findings if f.level == level]
        if not items or (level == MINOR and not show_additions):
            continue
        out += [
            "<details>",
            f"<summary>{title} ({len(items)})</summary>",
            "",
            *_table(items),
            "",
            "</details>",
            "",
        ]
    return "\n".join(out)
