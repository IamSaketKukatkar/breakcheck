import json

import pytest

from breakcheck.check import Options, compare
from breakcheck.config import apply_filters, load_baseline, load_config, write_baseline
from breakcheck.errors import UsageError


def test_missing_default_pyproject_is_fine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_config(None)
    assert cfg.exclude == [] and cfg.fail_on is None and cfg.source is None


def test_reads_tool_table(tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_text(
        '[project]\nname = "x"\n\n[tool.breakcheck]\nexclude = ["pkg.experimental.*"]\n'
        'private-modules = ["pkg.internal*"]\nignore-rules = ["BC101", "parameter-renamed"]\n'
        'zero-policy = "strict"\nfail-on = "breaking"\nbaseline = "accepted.json"\n',
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.exclude == ["pkg.experimental.*"] and cfg.private_modules == ["pkg.internal*"]
    assert cfg.ignore_rules == ["BC101", "BC018"]
    assert cfg.zero_policy == "strict" and cfg.fail_on == "breaking"
    assert cfg.baseline == str(tmp_path / "accepted.json")


def test_crlf_and_bom_pyproject(tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_bytes(b'\xef\xbb\xbf[tool.breakcheck]\r\nfail-on = "never"\r\n')
    assert load_config(path).fail_on == "never"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("[tool.breakcheck]\nexclude = 'x'\n", "must be a list of strings"),
        ("[tool.breakcheck]\nignore-rules = ['BC999']\n", "unknown rule"),
        ("[tool.breakcheck]\nzero-policy = 'maybe'\n", "must be one of"),
        ("[tool.breakcheck]\nfail-on = 3\n", "must be one of"),
        ("[tool.breakcheck]\ncolour = true\n", "unknown key 'colour'"),
        ("[tool]\nbreakcheck = 5\n", "must be a table"),
        ("[tool.breakcheck\n", "not valid TOML"),
        ("[tool.breakcheck]\nbaseline = 1\n", "must be a file path"),
    ],
)
def test_bad_config_values(tmp_path, body, message):
    path = tmp_path / "pyproject.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(UsageError, match=message):
        load_config(path)


def test_config_file_problems(tmp_path):
    with pytest.raises(UsageError, match="not found"):
        load_config(tmp_path / "nope.toml")
    with pytest.raises(UsageError, match="folder"):
        load_config(tmp_path)
    (tmp_path / "bin.toml").write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(UsageError, match="UTF-8"):
        load_config(tmp_path / "bin.toml")


def test_baseline_round_trip_and_filters(tmp_path, api):
    old = api({"__init__.py": "def f(a, b): ...\ndef g(): ...\nclass C:\n    def m(self): ...\n"}, "1.0")
    new = api({"__init__.py": "def f(a): ...\nclass C: ...\n"}, "1.1")
    findings = compare(old, new, "a", "b", Options()).findings
    assert len(findings) == 3
    path = tmp_path / "baseline.json"
    assert write_baseline(path, findings) == 3
    accepted = load_baseline(path)
    kept, suppressed = apply_filters(findings, [], [], accepted)
    assert kept == [] and {f.suppressed_by for f in suppressed} == {"baseline"}

    fresh = compare(old, new, "a", "b", Options()).findings
    kept, suppressed = apply_filters(fresh, ["pkg.C*"], ["BC003"], {})
    assert [f.rule for f in kept] == ["BC010"]
    assert sorted(f.suppressed_by for f in suppressed) == ["exclude", "ignore-rules"]

    result = compare(old, new, "a", "b", Options(baseline=accepted))
    assert result.findings == [] and len(result.suppressed) == 3 and result.verdict.status == "ok"


def test_bad_baseline_files(tmp_path):
    (tmp_path / "a.json").write_text("not json", encoding="utf-8")
    with pytest.raises(UsageError, match="not valid JSON"):
        load_baseline(tmp_path / "a.json")
    (tmp_path / "b.json").write_text(json.dumps({"something": []}), encoding="utf-8")
    with pytest.raises(UsageError, match="no 'accepted' list"):
        load_baseline(tmp_path / "b.json")
    (tmp_path / "c.json").write_text(
        json.dumps({"accepted": [1, {"x": 1}, {"fingerprint": "abc"}]}), encoding="utf-8"
    )
    assert load_baseline(tmp_path / "c.json") == {"abc": ""}
