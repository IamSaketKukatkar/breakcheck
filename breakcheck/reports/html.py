"""Self-contained HTML report.

Safety rules: every value is escaped with ``html.escape`` (symbol names,
signatures and default values come from the analysed package and could contain
markup); the page has no scripts; a Content-Security-Policy meta tag allows
only the one inline stylesheet, by its SHA-256 hash; the page contains no
links to anywhere except the fixed specification URLs on an allowlist.
"""

from __future__ import annotations

import base64
import hashlib
import html
import urllib.parse

from .. import __version__
from ..check import CheckResult
from ..diff import Finding
from ..rules import BREAKING, MINOR, WARNING
from .text import describe_side

LINK_HOSTS = frozenset({"semver.org", "peps.python.org"})

_CSS = """
:root{--bg:#fff;--fg:#1b1f24;--muted:#59636e;--line:#d1d9e0;--card:#f6f8fa;
--breaking:#cf222e;--warning:#9a6700;--minor:#1a7f37;--link:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9198a1;
--line:#3d444d;--card:#151b23;--breaking:#f85149;--warning:#d29922;--minor:#3fb950;--link:#4493f8}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px}h1{font-size:24px;margin:0 0 4px}
h2{font-size:18px;margin:28px 0 8px;padding-bottom:4px;border-bottom:1px solid var(--line)}
.muted{color:var(--muted)}.cards{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 16px;min-width:110px}
.card b{display:block;font-size:22px;font-variant-numeric:tabular-nums}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:14px}
td,th{text-align:left;vertical-align:top;overflow-wrap:anywhere;padding:8px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:600}
code{font:13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;word-break:break-all}
.lvl{font-weight:700;text-transform:uppercase;font-size:12px}
.breaking{color:var(--breaking)}.warning{color:var(--warning)}.minor{color:var(--minor)}
.verdict{background:var(--card);border-left:4px solid var(--line);padding:10px 14px;margin:12px 0}
.verdict.violation{border-color:var(--breaking)}.verdict.ok{border-color:var(--minor)}
.verdict.unknown{border-color:var(--warning)}.sig{margin-top:4px}
a{color:var(--link)}footer{margin:32px 0 8px;font-size:13px}
""".strip()


def csp() -> str:
    digest = base64.b64encode(hashlib.sha256(_CSS.encode("utf-8")).digest()).decode("ascii")
    return (
        "default-src 'none'; "
        f"style-src 'sha256-{digest}'; "
        "img-src 'none'; script-src 'none'; base-uri 'none'; form-action 'none'"
    )


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def safe_link(url: str, text: str) -> str:
    """An <a> tag only for https URLs on the allowlist; plain escaped text otherwise."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return e(text)
    if parts.scheme == "https" and parts.hostname in LINK_HOSTS and not parts.username:
        return f'<a href="{e(url)}" rel="noopener noreferrer">{e(text)}</a>'
    return e(text)


def _row(f: Finding) -> str:
    sigs = ""
    if f.old:
        sigs += f'<div class="sig"><span class="muted">old</span> <code>{e(f.old)}</code></div>'
    if f.new:
        sigs += f'<div class="sig"><span class="muted">new</span> <code>{e(f.new)}</code></div>'
    aliases = f'<div class="muted">also: {e(", ".join(f.aliases))}</div>' if f.aliases else ""
    where = f'<div class="muted">{e(f.file)}:{e(f.line)}</div>' if f.file and f.line else ""
    return (
        "<tr>"
        f'<td><span class="lvl {e(f.level)}">{e(f.level)}</span><div class="muted">{e(f.rule)}</div></td>'
        f"<td><code>{e(f.symbol)}</code>{aliases}{where}</td>"
        f"<td><b>{e(f.title)}</b><div>{e(f.message)}</div>{sigs}</td>"
        "</tr>"
    )


def _section(title: str, items: list[Finding]) -> str:
    if not items:
        return ""
    rows = "".join(_row(f) for f in items)
    return (
        f"<h2>{e(title)} ({len(items)})</h2>"
        '<div class="tw"><table><thead><tr><th>Level</th><th>Symbol</th><th>Change</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


def render_html(result: CheckResult, show_additions: bool = True) -> str:
    counts = result.counts
    verdict = result.verdict
    old_label = describe_side(result.old_label, result.old.version)
    new_label = describe_side(result.new_label, result.new.version)
    notes = "".join(f'<div class="muted">{e(n)}</div>' for n in verdict.notes or [])
    cards = "".join(
        f'<div class="card"><b>{e(value)}</b>{e(label)}</div>'
        for label, value in (
            ("breaking", counts[BREAKING]),
            ("warnings", counts[WARNING]),
            ("additions", counts[MINOR]),
            ("suppressed", len(result.suppressed)),
            ("public names (old)", len(result.old.paths)),
            ("public names (new)", len(result.new.paths)),
        )
    )
    sections = _section("Breaking changes", [f for f in result.findings if f.level == BREAKING])
    sections += _section(
        "Warnings (may break, not counted)", [f for f in result.findings if f.level == WARNING]
    )
    if show_additions:
        sections += _section("Additions", [f for f in result.findings if f.level == MINOR])
    if not result.findings:
        sections = '<p class="muted">No public API change was detected.</p>'
    semver = safe_link("https://semver.org/", "Semantic Versioning 2.0.0")
    pep = safe_link("https://peps.python.org/pep-0440/", "PEP 440")
    return (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{e(csp())}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>breakcheck: {e(old_label)} -> {e(new_label)}</title>"
        f"<style>{_CSS}</style></head><body><main>"
        "<h1>breakcheck report</h1>"
        f'<div class="muted"><code>{e(old_label)}</code> &rarr; <code>{e(new_label)}</code></div>'
        f'<div class="verdict {e(verdict.status)}"><b>Semver verdict: {e(verdict.status.upper())}</b>'
        f"<div>{e(verdict.reason)}</div>{notes}</div>"
        f'<div class="cards">{cards}</div>'
        f"{sections}"
        f'<footer class="muted">Generated by breakcheck {e(__version__)}. Static analysis of source only; '
        f"no package code was run. Rules follow {semver} and {pep}.</footer>"
        "</main></body></html>\n"
    )
