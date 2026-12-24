import shutil
import subprocess

import pytest

from breakcheck.cli import main
from breakcheck.errors import UsageError
from breakcheck.gitsrc import check_ref, export_commit, resolve_commit

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(repo, *args):
    cmd = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        *args,
    ]
    subprocess.run(cmd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, capture_output=True)
    (root / "pkg" / "__init__.py").write_text("def f(a, b): ...\n", encoding="utf-8", newline="\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "one")
    git(root, "tag", "v1.0.0")
    (root / "pkg" / "__init__.py").write_text("def f(a): ...\ndef g(): ...\n", encoding="utf-8", newline="\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "two")
    git(root, "tag", "v1.0.1")
    return root


def test_resolve_and_export(repo, tmp_path):
    sha = resolve_commit(repo, "v1.0.0")
    assert len(sha) == 40
    export_commit(repo, sha, tmp_path / "out")
    assert (tmp_path / "out" / "pkg" / "__init__.py").read_text(encoding="utf-8").startswith("def f(a, b)")
    assert not (tmp_path / "out.tar").exists()


@pytest.mark.parametrize("ref", ["--upload-pack=touch /tmp/x", "-h", "", "bad\nref", "x" * 300, "\x00"])
def test_dangerous_refs_are_rejected_before_git_runs(ref):
    with pytest.raises(UsageError):
        check_ref(ref)


def test_unknown_ref_and_not_a_repo(repo, tmp_path):
    with pytest.raises(UsageError, match="not a commit"):
        resolve_commit(repo, "no-such-branch")
    (tmp_path / "plain").mkdir()
    with pytest.raises(UsageError, match="not a commit"):
        resolve_commit(tmp_path / "plain", "main")
    with pytest.raises(UsageError, match="not found"):
        resolve_commit(tmp_path / "missing", "main")
    with pytest.raises(UsageError):
        export_commit(repo, "main", tmp_path / "o")  # must be a full hash


def test_ref_with_shell_characters_is_just_an_unknown_ref(repo, tmp_path):
    marker = tmp_path / "pwned"
    with pytest.raises(UsageError):
        resolve_commit(repo, f"main; touch {marker}")
    with pytest.raises(UsageError):
        resolve_commit(repo, f"$(touch {marker})")
    assert not marker.exists()


def test_cli_git_end_to_end(repo, capsys):
    code = main(["git", str(repo), "v1.0.0", "v1.0.1", "--no-config"])
    out = capsys.readouterr().out
    assert code == 1
    assert "BC010 parameter-removed: pkg.f" in out
    assert "1.0.0 -> 1.0.1 is a patch bump" in out and "VIOLATION" in out
    assert main(["git", str(repo), "v1.0.1", "v1.0.1", "--no-config"]) == 0


def test_cli_git_bad_ref_is_a_usage_error(repo, capsys):
    assert main(["git", str(repo), "v1.0.0", "-rf", "--no-config"]) == 2
    assert main(["git", str(repo), "v1.0.0", "nope", "--no-config"]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and err.count("breakcheck: error:") == 2
