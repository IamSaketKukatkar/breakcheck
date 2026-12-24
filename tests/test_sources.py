import pytest
from conftest import write_tree

from breakcheck.check import Options, load_snapshot
from breakcheck.errors import BreakcheckError, UsageError
from breakcheck.sources import detect_version, find_roots, version_from_filename, version_from_ref


def names(roots):
    return sorted(name for name, _ in roots)


def test_package_folder_itself(tmp_path):
    root = write_tree(tmp_path, {"mypkg/__init__.py": "", "mypkg/a.py": ""})
    assert names(find_roots(root / "mypkg")) == ["mypkg"]


def test_unpacked_wheel_uses_top_level_txt(tmp_path):
    root = write_tree(
        tmp_path,
        {
            "attr/__init__.py": "",
            "attrs/__init__.py": "",
            "extra.py": "",
            "attrs-23.1.0.dist-info/top_level.txt": "attr\nattrs\n",
            "attrs-23.1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: attrs\nVersion: 23.1.0\n\nVersion: 9.9 in the body\n",
        },
    )
    assert names(find_roots(root)) == ["attr", "attrs"]
    assert detect_version(root) == "23.1.0"


def test_wheel_without_top_level_txt_takes_every_package_and_module(tmp_path):
    root = write_tree(
        tmp_path, {"pkg/__init__.py": "", "six.py": "", "pkg-1.0.dist-info/METADATA": "Version: 1.0\n"}
    )
    assert names(find_roots(root)) == ["pkg", "six"]


def test_sdist_with_wrapper_folder_and_src_layout(tmp_path):
    root = write_tree(
        tmp_path,
        {
            "proj-2.0/src/proj/__init__.py": "",
            "proj-2.0/tests/__init__.py": "",
            "proj-2.0/docs/conf.py": "",
            "proj-2.0/setup.py": "",
            "proj-2.0/PKG-INFO": "Metadata-Version: 2.1\nName: proj\nVersion: 2.0\n",
        },
    )
    assert names(find_roots(root)) == ["proj"]
    assert detect_version(root) == "2.0"


def test_flat_sdist_skips_tests_docs_and_setup(tmp_path):
    root = write_tree(
        tmp_path,
        {
            "proj/__init__.py": "",
            "tests/__init__.py": "",
            "examples/__init__.py": "",
            "setup.py": "",
            "conftest.py": "",
        },
    )
    assert names(find_roots(root)) == ["proj"]


def test_single_module_distribution(tmp_path):
    root = write_tree(
        tmp_path, {"six-1.0/six.py": "X = 1\n", "six-1.0/setup.py": "", "six-1.0/PKG-INFO": "Version: 1.0\n"}
    )
    assert names(find_roots(root)) == ["six"]


def test_package_option_and_missing_package(tmp_path):
    root = write_tree(tmp_path, {"a/__init__.py": "", "b/__init__.py": ""})
    assert names(find_roots(root, ["b"])) == ["b"]
    with pytest.raises(UsageError, match="'zzz' not found"):
        find_roots(root, ["zzz"])


def test_nothing_to_analyse(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(BreakcheckError, match="no Python package"):
        find_roots(tmp_path / "empty")
    with pytest.raises(UsageError, match="not found"):
        find_roots(tmp_path / "nope")
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(UsageError):
        find_roots(tmp_path / "notes.txt")


def test_no_version_when_no_metadata(tmp_path):
    root = write_tree(tmp_path, {"pkg/__init__.py": ""})
    assert detect_version(root) is None


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("requests-2.31.0-py3-none-any.whl", "2.31.0"),
        ("requests-2.31.0.tar.gz", "2.31.0"),
        ("more_itertools-10.1.0-py3-none-any.whl", "10.1.0"),
        ("python-dateutil-2.8.2.tar.gz", "2.8.2"),
        ("Flask-0.1.zip", "0.1"),
        ("pkg-1.0rc1.tar.bz2", "1.0rc1"),
        ("notes.txt", None),
        ("nodash.tar.gz", None),
    ],
)
def test_version_from_filename(name, version):
    assert version_from_filename(name) == version


@pytest.mark.parametrize(
    ("ref", "version"),
    [
        ("v2.31.0", "2.31.0"),
        ("2.0", "2.0"),
        ("refs/tags/release-1.2.3", "1.2.3"),
        ("main", None),
        ("feature/x", None),
        ("v1.x", None),
    ],
)
def test_version_from_ref(ref, version):
    assert version_from_ref(ref) == version


def test_load_snapshot_rejects_odd_inputs(tmp_path):
    with pytest.raises(UsageError, match="not found"):
        load_snapshot(str(tmp_path / "missing"), None, Options())
    (tmp_path / "data.bin").write_bytes(b"\x00")
    with pytest.raises(UsageError, match="not a folder"):
        load_snapshot(str(tmp_path / "data.bin"), None, Options())
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(UsageError, match="not a breakcheck snapshot"):
        load_snapshot(str(tmp_path / "bad.json"), None, Options())
    (tmp_path / "other.json").write_text('{"hello": 1}', encoding="utf-8")
    with pytest.raises(UsageError, match="not a breakcheck snapshot"):
        load_snapshot(str(tmp_path / "other.json"), None, Options())


def test_load_snapshot_from_single_module_file(tmp_path):
    (tmp_path / "tool.py").write_text("def run(): ...\n", encoding="utf-8")
    snap = load_snapshot(str(tmp_path / "tool.py"), "1.0", Options())
    assert list(snap.paths) == ["tool.run"] and snap.version == "1.0"
