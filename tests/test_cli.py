import json
import os
import sys
import zipfile

import pytest
from conftest import write_tree

from breakcheck import __version__, cli
from breakcheck.cli import main

OLD = {"pkg/__init__.py": "def f(a, b=1): ...\ndef gone(): ...\nLIMIT = 1\n"}
NEW = {"pkg/__init__.py": "def f(a): ...\ndef added(): ...\nLIMIT = 2\n"}
SAFE = {"pkg/__init__.py": "def f(a, b=1, c=None): ...\ndef gone(): ...\nLIMIT = 1\n"}


@pytest.fixture
def sides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return (
        str(write_tree(tmp_path / "old", OLD)),
        str(write_tree(tmp_path / "new", NEW)),
        str(write_tree(tmp_path / "safe", SAFE)),
    )


def run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_version_and_help(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0 and __version__ in capsys.readouterr().out
    code, _, err = run(capsys)
    assert code == 2 and "usage: breakcheck" in err


def test_diff_violation_exits_1(capsys, sides):
    old, new, _ = sides
    code, out, err = run(capsys, "diff", old, new, "--old-version", "1.0.0", "--new-version", "1.0.1")
    assert code == 1 and err == ""
    assert "BC003 function-removed: pkg.gone" in out and "BC010 parameter-removed: pkg.f" in out
    assert "Semver verdict: VIOLATION" in out


def test_major_bump_is_allowed(capsys, sides):
    old, new, _ = sides
    code, out, _ = run(capsys, "diff", old, new, "--old-version", "1.0.0", "--new-version", "2.0.0")
    assert code == 0 and "Semver verdict: OK" in out


def test_fail_on_choices(capsys, sides):
    old, new, safe = sides
    assert run(capsys, "diff", old, new)[0] == 0  # versions unknown: verdict unknown, gate passes
    assert run(capsys, "diff", old, new, "--fail-on", "breaking")[0] == 1
    assert (
        run(capsys, "diff", old, new, "--fail-on", "never", "--old-version", "1.0", "--new-version", "1.0.1")[
            0
        ]
        == 0
    )
    assert run(capsys, "diff", old, safe, "--fail-on", "breaking")[0] == 0
    assert (
        run(
            capsys, "diff", old, safe, "--old-version", "1.0", "--new-version", "1.0.1", "--strict-additions"
        )[0]
        == 1
    )


def test_zero_policy_flag(capsys, sides):
    old, new, _ = sides
    args = ("diff", old, new, "--old-version", "0.3.0", "--new-version", "0.4.0")
    assert run(capsys, *args)[0] == 0
    assert run(capsys, *args, "--zero-policy", "strict")[0] == 1


def test_json_output_and_out_file(capsys, sides, tmp_path):
    old, new, _ = sides
    code, out, _ = run(capsys, "diff", old, new, "--json", "--fail-on", "never")
    data = json.loads(out)
    assert code == 0 and data["counts"]["breaking"] == 2
    target = tmp_path / "report.json"
    code, out, _ = run(
        capsys, "diff", old, new, "--format", "json", "--out", str(target), "--fail-on", "never"
    )
    assert out == "" and json.loads(target.read_text(encoding="utf-8"))["counts"]["breaking"] == 2
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_all_report_files_at_once(capsys, sides, tmp_path):
    old, new, _ = sides
    code, out, _ = run(
        capsys, "diff", old, new, "--fail-on", "never",
        "--sarif", str(tmp_path / "r.sarif"), "--html", str(tmp_path / "r.html"), "--markdown", str(tmp_path / "r.md"),
    )  # fmt: skip
    assert code == 0 and "Summary: 2 breaking" in out
    assert json.loads((tmp_path / "r.sarif").read_text(encoding="utf-8"))["version"] == "2.1.0"
    assert (tmp_path / "r.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert (tmp_path / "r.md").read_text(encoding="utf-8").startswith("## breakcheck")


def test_dash_means_screen(capsys, sides):
    old, new, _ = sides
    code, out, _ = run(capsys, "diff", old, new, "--fail-on", "never", "--markdown", "-")
    assert out.startswith("## breakcheck") and "Summary:" not in out
    code, out, _ = run(capsys, "diff", old, new, "--fail-on", "never", "--out", "-")
    assert "Summary: 2 breaking" in out
    code, _, err = run(capsys, "diff", old, new, "--markdown", "-", "--sarif", "-")
    assert code == 2 and "only one report" in err


@pytest.mark.parametrize(
    "extra",
    [
        ["--max-archive-mb", "0"],
        ["--max-archive-mb", "-5"],
        ["--max-archive-mb", "lots"],
        ["--max-archive-mb", "999999"],
        ["--format", "pdf"],
        ["--fail-on", "sometimes"],
        ["--zero-policy", "yolo"],
        ["--ignore-rule", "BC999"],
        ["--no-such-flag"],
    ],
)
def test_invalid_values_are_usage_errors(capsys, sides, extra):
    old, new, _ = sides
    code, out, err = run(capsys, "diff", old, new, *extra)
    assert code == 2 and out == ""
    assert err.startswith("breakcheck: error:") and err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.parametrize(
    "extra",
    [["--timeout", "0"], ["--timeout", "-1"], ["--timeout", "nan"], ["--retries", "-1"], ["--retries", "99"]],
)
def test_invalid_network_values(capsys, extra):
    code, _, err = run(capsys, "pypi", "demo", "1.0", "1.1", *extra)
    assert code == 2 and err.count("\n") == 1


def test_pypi_bad_name_and_version_never_touch_the_network(capsys, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr("urllib.request.OpenerDirector.open", boom)
    code, _, err = run(capsys, "pypi", "../../etc", "1.0", "1.1", "--cache-dir", str(tmp_path))
    assert code == 2 and "not a valid PyPI project name" in err
    code, _, err = run(capsys, "pypi", "demo", "one", "two", "--cache-dir", str(tmp_path))
    assert code == 2 and "not a valid PEP 440 version" in err
    code, _, err = run(capsys, "pypi", "demo", "1.0", "1.1", "--cache-dir", str(tmp_path), "--offline")
    assert code == 2 and "offline" in err


def test_pypi_command_end_to_end_with_fake_network(capsys, tmp_path, monkeypatch):
    import hashlib
    import io

    def wheel(source: str, version: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("demo/__init__.py", source)
            zf.writestr(f"demo-{version}.dist-info/METADATA", f"Name: demo\nVersion: {version}\n")
        return buf.getvalue()

    blobs = {"1.0.0": wheel("def f(a, b): ...\n", "1.0.0"), "1.0.1": wheel("def f(a): ...\n", "1.0.1")}
    routes = {}
    for version, blob in blobs.items():
        name = f"demo-{version}-py3-none-any.whl"
        url = f"https://files.pythonhosted.org/packages/aa/bb/{name}"
        entry = {
            "filename": name,
            "packagetype": "bdist_wheel",
            "url": url,
            "size": len(blob),
            "digests": {"sha256": hashlib.sha256(blob).hexdigest()},
        }
        routes[f"https://pypi.org/pypi/demo/{version}/json"] = json.dumps({"urls": [entry]}).encode()
        routes[url] = blob

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

    monkeypatch.setattr(
        "breakcheck.pypi._default_opener", lambda: lambda req, timeout=None: Response(routes[req.full_url])
    )
    code, out, err = run(
        capsys, "pypi", "demo", "1.0.0", "1.0.1", "--cache-dir", str(tmp_path / "c"), "--no-config"
    )
    assert err == "" and code == 1
    assert "breakcheck " in out and "demo 1.0.0 -> demo 1.0.1" in out
    assert "BC010 parameter-removed: demo.f" in out and "VIOLATION" in out


def test_missing_and_wrong_inputs(capsys, sides, tmp_path):
    old, _, _ = sides
    code, _, err = run(capsys, "diff", old, str(tmp_path / "missing"))
    assert code == 2 and "path not found" in err
    (tmp_path / "emptydir").mkdir()
    code, _, err = run(capsys, "diff", old, str(tmp_path / "emptydir"))
    assert code == 2 and "no Python package found" in err
    (tmp_path / "junk.whl").write_bytes(b"junk")
    code, _, err = run(capsys, "diff", old, str(tmp_path / "junk.whl"))
    assert code == 2 and "not a zip or tar archive" in err
    code, _, err = run(capsys, "diff", old, old, "--out", str(tmp_path / "no" / "such" / "dir" / "r.txt"))
    assert code == 2 and "cannot write" in err
    code, _, err = run(capsys, "diff", old, old, "--baseline", str(tmp_path / "nope.json"))
    assert code == 2 and "file not found" in err
    code, _, err = run(capsys, "diff", old, old, "--config", str(tmp_path))
    assert code == 2 and "folder" in err


def test_malicious_archive_is_refused_with_one_line(capsys, sides, tmp_path):
    old, _, _ = sides
    bad = tmp_path / "evil-1.0-py3-none-any.whl"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("pkg/__init__.py", "")
        zf.writestr("../../outside.py", "print('x')")
    code, _, err = run(capsys, "diff", old, str(bad))
    assert code == 2 and "climbs out of the folder" in err and err.count("\n") == 1
    assert not (tmp_path.parent / "outside.py").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="chmod 000 does not block reading on Windows")
def test_unreadable_file_is_reported_not_crashed(capsys, sides, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read anything")
    old, _, _ = sides
    cfg = tmp_path / "locked.toml"
    cfg.write_text("[tool.breakcheck]\n", encoding="utf-8")
    cfg.chmod(0)
    try:
        code, _, err = run(capsys, "diff", old, old, "--config", str(cfg))
    finally:
        cfg.chmod(0o600)
    assert code == 2 and "permission denied" in err


def test_wheel_inputs_take_version_from_metadata(capsys, tmp_path):
    def wheel(name, source, version):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("pkg/__init__.py", source)
            zf.writestr(
                f"pkg-{version}.dist-info/METADATA", f"Metadata-Version: 2.1\nName: pkg\nVersion: {version}\n"
            )
            zf.writestr(f"pkg-{version}.dist-info/top_level.txt", "pkg\n")
        return str(path)

    old = wheel("pkg-2.3.0-py3-none-any.whl", "def f(a, b): ...\n", "2.3.0")
    new = wheel("pkg-2.4.0-py3-none-any.whl", "def f(a): ...\n", "2.4.0")
    code, out, _ = run(capsys, "diff", old, new, "--no-config")
    assert code == 1 and "2.3.0 -> 2.4.0 is a minor bump" in out


def test_dump_then_diff_snapshots(capsys, sides, tmp_path):
    old, new, _ = sides
    assert run(capsys, "dump", old, "--set-version", "1.0.0", "--out", str(tmp_path / "old.json"))[0] == 0
    code, out, _ = run(capsys, "dump", new, "--set-version", "1.1.0")
    assert code == 0 and json.loads(out)["version"] == "1.1.0"
    (tmp_path / "new.json").write_text(out, encoding="utf-8")
    code, out, _ = run(capsys, "diff", str(tmp_path / "old.json"), str(tmp_path / "new.json"))
    assert code == 1 and "1.0.0 -> 1.1.0 is a minor bump" in out


def test_write_baseline_then_use_it(capsys, sides, tmp_path):
    old, new, _ = sides
    baseline = str(tmp_path / "accepted.json")
    args = ("diff", old, new, "--old-version", "1.0.0", "--new-version", "1.0.1")
    code, out, err = run(capsys, *args, "--write-baseline", baseline)
    assert code == 0 and out == "" and "wrote 3 accepted finding(s)" in err
    code, out, _ = run(capsys, *args, "--baseline", baseline)
    assert code == 0 and "Suppressed by config or baseline: 3" in out and "0 breaking" in out


def test_pyproject_config_is_picked_up_from_cwd(capsys, sides, tmp_path):
    old, new, _ = sides
    (tmp_path / "pyproject.toml").write_text(
        '[tool.breakcheck]\nfail-on = "breaking"\nexclude = ["pkg.gone"]\n', encoding="utf-8"
    )
    code, out, _ = run(capsys, "diff", old, new)
    assert code == 1 and "pkg.gone" not in out and "Suppressed by config or baseline: 1" in out
    code, out, _ = run(capsys, "diff", old, new, "--no-config")
    assert code == 0 and "pkg.gone" in out
    assert run(capsys, "diff", old, new, "--fail-on", "never")[0] == 0  # the flag beats the file


def test_ignore_rule_exclude_and_private_module_flags(capsys, sides):
    old, new, _ = sides
    code, out, _ = run(
        capsys,
        "diff",
        old,
        new,
        "--fail-on",
        "breaking",
        "--ignore-rule",
        "BC003",
        "--ignore-rule",
        "parameter-removed",
    )
    assert code == 0 and "0 breaking" in out
    code, out, _ = run(capsys, "diff", old, new, "--fail-on", "breaking", "--exclude", "pkg.*")
    assert code == 0
    code, out, _ = run(capsys, "diff", old, new, "--fail-on", "breaking", "--private-module", "pkg")
    assert code == 0 and "public names: 0 -> 0" in out


def test_rules_command(capsys):
    code, out, _ = run(capsys, "rules")
    assert code == 0 and "BC010  breaking" in out and "parameter-removed" in out
    code, out, _ = run(capsys, "rules", "--json")
    rules = json.loads(out)
    assert len(rules) == len({r["id"] for r in rules}) == len({r["slug"] for r in rules}) and len(rules) >= 40


def test_ctrl_c_exits_130(capsys, monkeypatch, sides):
    old, new, _ = sides

    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setitem(cli._COMMANDS, "diff", interrupted)
    code, _, err = run(capsys, "diff", old, new)
    assert code == 130 and "interrupted" in err


def test_module_entry_point():
    import subprocess

    done = subprocess.run(
        [sys.executable, "-m", "breakcheck", "--version"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0 and done.stdout.strip() == f"breakcheck {__version__}"
