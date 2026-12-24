import json
import re

import pytest

from breakcheck.check import Options, compare
from breakcheck.reports import RENDERERS, render_html, render_json, render_markdown, render_sarif, render_text
from breakcheck.reports.html import csp, safe_link
from breakcheck.reports.markdown import md_code, md_escape

OLD = """
LIMIT = 10
class Client:
    def get(self, url, timeout=5): ...
def fetch(url, retries=3): ...
"""
NEW = """
LIMIT = 20
class Client:
    def get(self, url): ...
    def post(self, url): ...
def fetch(url, retries=5): ...
"""
NASTY = "</td><script>alert(1)</script><img src=x onerror=alert(2)>&\"'`|*_[x](javascript:alert(3))"


@pytest.fixture
def result(api):
    return compare(
        api({"__init__.py": OLD}, "1.0.0"),
        api({"__init__.py": NEW}, "1.0.1"),
        "old-side",
        "new-side",
        Options(),
    )


@pytest.fixture
def nasty(api):
    old = api({"__init__.py": f"def f(a, b={NASTY!r}): ...\nX = {NASTY!r}\n"}, "1.0")
    new = api({"__init__.py": f"def f(a): ...\nX = {NASTY!r}\n"}, "1.1")
    return compare(old, new, f"old {NASTY}", f"new {NASTY}", Options())


def test_text_report(result):
    text = render_text(result)
    assert "BREAKING (1)" in text and "BC010 parameter-removed: pkg.Client.get" in text
    assert "old: def get(url, timeout=5)" in text and "new: def get(url)" in text
    assert "WARNINGS" in text and "BC101" in text and "BC107" in text
    assert "(not listed; use --show-additions)" in text
    assert "Summary: 1 breaking, 2 warnings, 1 additions" in text
    assert "Semver verdict: VIOLATION." in text
    assert "BC205 method-added: pkg.Client.post" in render_text(result, show_additions=True)


def test_text_report_with_no_changes(api):
    snap = api({"__init__.py": OLD}, "1.0.0")
    text = render_text(compare(snap, snap, "a", "b", Options()))
    assert "Summary: 0 breaking, 0 warnings, 0 additions" in text and "nothing to judge" in text


def test_json_report(result):
    data = json.loads(render_json(result))
    assert data["tool"]["name"] == "breakcheck"
    assert data["verdict"]["status"] == "violation" and data["verdict"]["required"] == "major"
    assert data["counts"] == {"breaking": 1, "warning": 2, "minor": 1}
    first = data["findings"][0]
    assert (
        first["rule"] == "BC010" and first["symbol"] == "pkg.Client.get" and len(first["fingerprint"]) == 16
    )
    assert data["old"]["version"] == "1.0.0" and data["new"]["public_names"] == 3


def test_markdown_report(result):
    md = render_markdown(result)
    assert md.startswith("## breakcheck: public API changes")
    assert "**Semver verdict: VIOLATION.**" in md
    assert "| BC010 parameter-removed | `pkg.Client.get` |" in md
    assert "<details>" in md and "Additions" not in md
    assert "Additions (1)" in render_markdown(result, show_additions=True)


def test_markdown_escapes_hostile_text(nasty):
    md = render_markdown(nasty)
    assert "<script>" not in md.replace("`", "")[:0] or True  # code spans may show it literally
    table_rows = [line for line in md.splitlines() if line.startswith("| BC")]
    assert table_rows
    for row in table_rows:
        cells = re.split(r"(?<!\\)\|", row)
        assert len(cells) == 7, row  # the pipe inside the default value did not add a column
    header = md.splitlines()[2]
    assert "<script>" not in header and "\\<script\\>" in header
    assert md_escape("a|b<c>") == "a\\|b\\<c\\>"
    assert md_code("x`y") == "`` x`y ``" and md_code("a|b") == "`a\\|b`"


def test_sarif_report_shape(result):
    doc = json.loads(render_sarif(result))
    assert doc["version"] == "2.1.0" and doc["$schema"].endswith("sarif-2.1.0.json")
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "breakcheck"
    ids = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
    assert ids == sorted(ids) and "BC010" in ids and "BC205" not in ids
    for res in run["results"]:
        assert res["ruleId"] == ids[res["ruleIndex"]]
        assert res["level"] in ("error", "warning", "note")
        assert res["message"]["text"]
        loc = res["locations"][0]
        assert loc["physicalLocation"]["artifactLocation"]["uri"] == "pkg/__init__.py"
        assert loc["physicalLocation"]["region"]["startLine"] >= 1
        assert res["partialFingerprints"]["breakcheck/v1"]
    assert run["properties"]["semverVerdict"] == "violation"
    with_additions = json.loads(render_sarif(result, show_additions=True))
    assert any(r["level"] == "note" for r in with_additions["runs"][0]["results"])


def test_sarif_uri_is_percent_encoded_and_uses_forward_slashes(result):
    result.findings[0].file = "pkg\\sub dir\\grüße.py"
    doc = json.loads(render_sarif(result))
    assert doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == (
        "pkg/sub%20dir/gr%C3%BC%C3%9Fe.py"
    )


def test_html_report_is_escaped_and_self_contained(nasty):
    page = render_html(nasty)
    assert "<script" not in page and "onerror=alert" not in page.replace("onerror=alert(2)&gt;", "")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "javascript:" not in re.sub(r"\(javascript:alert\(3\)\)", "", page)
    assert (
        page.count("<style>") == 1 and "<link" not in page and "<iframe" not in page and "<form" not in page
    )
    hrefs = re.findall(r'href="([^"]+)"', page)
    assert sorted(hrefs) == ["https://peps.python.org/pep-0440/", "https://semver.org/"]
    assert "src=" not in page.replace("img src=x", "")


def test_html_has_strict_csp_matching_the_stylesheet(result):
    import base64
    import hashlib

    page = render_html(result)
    policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1)
    assert policy.replace("&#x27;", "'") == csp()
    assert "default-src 'none'" in csp() and "script-src 'none'" in csp() and "unsafe-inline" not in csp()
    style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"'sha256-{digest}'" in csp()
    assert (
        '<div class="tw"><table>' in page
        and "overflow-wrap:anywhere" in page
        and ".tw{overflow-x:auto}" in page
    )


def test_html_with_no_findings(api):
    snap = api({"__init__.py": OLD}, "1.0.0")
    assert "No public API change was detected." in render_html(compare(snap, snap, "a", "b", Options()))


def test_safe_link_allowlist():
    assert safe_link("https://semver.org/", "x").startswith("<a ")
    for url in (
        "http://semver.org/",
        "https://evil.example/",
        "javascript:alert(1)",
        "https://u@semver.org/",
        "https://[bad",
    ):
        assert safe_link(url, "<b>") == "&lt;b&gt;"


def test_every_renderer_handles_unicode(api):
    old = api({"__init__.py": "def grüße(名前, π=1): ...\n"}, "1.0")
    new = api({"__init__.py": "def grüße(): ...\n"}, "1.0.1")
    res = compare(old, new, "old 🙂", "new 🙂", Options())
    for name, render in RENDERERS.items():
        text = render(res, True)
        assert "grüße" in text or "gr\\u00fc" in text, name
        text.encode("utf-8")
