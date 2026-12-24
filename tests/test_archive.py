import io
import stat
import sys
import tarfile
import zipfile

import pytest

from breakcheck.archive import Limits, safe_parts, safe_unpack
from breakcheck.errors import BreakcheckError, UnsafeArchiveError


def make_zip(path, members: dict[str, bytes], links: dict[str, str] | None = None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        for name, target in (links or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return path


def make_tar(path, members: dict[str, bytes], extra=None):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tf.addfile(info)
    return path


def special(name, kind, linkname=""):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    return info


def test_wheel_is_unpacked_and_only_python_and_metadata_are_written(tmp_path):
    archive = make_zip(
        tmp_path / "pkg-1.0-py3-none-any.whl",
        {
            "pkg/__init__.py": b"X = 1\n",
            "pkg/data.bin": b"\x00" * 100,
            "pkg/native.so": b"ELF",
            "pkg-1.0.dist-info/METADATA": b"Name: pkg\nVersion: 1.0\n",
            "pkg-1.0.dist-info/top_level.txt": b"pkg\n",
        },
    )
    report = safe_unpack(archive, tmp_path / "out")
    written = sorted(
        p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()
    )
    assert written == ["pkg-1.0.dist-info/METADATA", "pkg-1.0.dist-info/top_level.txt", "pkg/__init__.py"]
    assert report.written == 3 and report.members == 5


def test_sdist_tarball_is_unpacked(tmp_path):
    archive = make_tar(
        tmp_path / "pkg-1.0.tar.gz",
        {"pkg-1.0/pkg/__init__.py": b"X = 1\n", "pkg-1.0/PKG-INFO": b"Version: 1.0\n"},
    )
    safe_unpack(archive, tmp_path / "out")
    assert (tmp_path / "out" / "pkg-1.0" / "pkg" / "__init__.py").read_bytes() == b"X = 1\n"


@pytest.mark.parametrize(
    "name",
    [
        "../evil.py",
        "pkg/../../evil.py",
        "/etc/evil.py",
        "C:\\Windows\\evil.py",
        "c:/evil.py",
        "..\\evil.py",
        "pkg\\..\\..\\evil.py",
        "//server/share/evil.py",
    ],
)
def test_zip_path_traversal_and_absolute_paths_are_rejected(tmp_path, name):
    archive = make_zip(tmp_path / "bad.zip", {"pkg/__init__.py": b"", name: b"print('pwned')\n"})
    with pytest.raises(UnsafeArchiveError):
        safe_unpack(archive, tmp_path / "out")
    assert not (tmp_path / "evil.py").exists()


@pytest.mark.parametrize("name", ["../evil.py", "/tmp/evil.py", "a/../../evil.py"])
def test_tar_path_traversal_is_rejected(tmp_path, name):
    archive = make_tar(tmp_path / "bad.tar.gz", {name: b"x = 1\n"})
    with pytest.raises(UnsafeArchiveError):
        safe_unpack(archive, tmp_path / "out")
    assert not (tmp_path / "evil.py").exists()


def test_tar_links_and_devices_are_never_created(tmp_path):
    extra = [
        special("pkg/link.py", tarfile.SYMTYPE, "/etc/passwd"),
        special("pkg/hard.py", tarfile.LNKTYPE, "pkg/__init__.py"),
        special("pkg/dev.py", tarfile.CHRTYPE),
        special("pkg/fifo.py", tarfile.FIFOTYPE),
    ]
    archive = make_tar(tmp_path / "links.tar.gz", {"pkg/__init__.py": b"X = 1\n"}, extra)
    report = safe_unpack(archive, tmp_path / "out")
    assert sorted(p.name for p in (tmp_path / "out" / "pkg").iterdir()) == ["__init__.py"]
    assert report.skipped_links == 2 and report.skipped_special == 2


def test_zip_symlink_is_never_created(tmp_path):
    archive = make_zip(
        tmp_path / "links.zip", {"pkg/__init__.py": b"X = 1\n"}, {"pkg/evil.py": "/etc/passwd"}
    )
    report = safe_unpack(archive, tmp_path / "out")
    assert not (tmp_path / "out" / "pkg" / "evil.py").exists() and report.skipped_links == 1


def test_symlink_then_write_through_it_cannot_escape(tmp_path):
    # classic two-step attack: a link "pkg/sub -> .." then a file "pkg/sub/evil.py"
    with tarfile.open(tmp_path / "twostep2.tar", "w") as tf:
        tf.addfile(special("pkg/sub", tarfile.SYMTYPE, "../.."))
        info = tarfile.TarInfo("pkg/sub/evil.py")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    safe_unpack(tmp_path / "twostep2.tar", tmp_path / "out")
    assert not (tmp_path / "evil.py").exists()
    assert (tmp_path / "out" / "pkg" / "sub" / "evil.py").is_file()  # written as a plain folder inside


def test_oversized_member_is_rejected_by_declared_size(tmp_path):
    archive = make_zip(tmp_path / "big.zip", {"pkg/big.py": b"#" * 5000})
    with pytest.raises(UnsafeArchiveError, match="byte cap"):
        safe_unpack(archive, tmp_path / "out", Limits(max_member_bytes=1000))


def test_lying_zip_header_is_caught_while_decompressing(tmp_path):
    archive = make_zip(tmp_path / "bomb.zip", {"pkg/bomb.py": b"#" * 200_000})
    raw = bytearray(archive.read_bytes())
    real = (200_000).to_bytes(4, "little")
    assert raw.count(real) >= 2
    patched = bytes(raw).replace(real, (10).to_bytes(4, "little"))  # claim it unpacks to 10 bytes
    (tmp_path / "bomb2.zip").write_bytes(patched)
    with pytest.raises(BreakcheckError):
        safe_unpack(tmp_path / "bomb2.zip", tmp_path / "out", Limits(max_member_bytes=1000))
    out = tmp_path / "out" / "pkg" / "bomb.py"
    assert not out.exists() or out.stat().st_size <= 1024 * 1024


def test_total_size_and_member_count_caps(tmp_path):
    archive = make_zip(tmp_path / "many.zip", {f"pkg/m{i}.py": b"#" * 400 for i in range(10)})
    with pytest.raises(UnsafeArchiveError, match="in total"):
        safe_unpack(archive, tmp_path / "out1", Limits(max_total_bytes=1000))
    with pytest.raises(UnsafeArchiveError, match="more than 3 members"):
        safe_unpack(archive, tmp_path / "out2", Limits(max_members=3))
    with pytest.raises(UnsafeArchiveError, match="byte cap"):
        safe_unpack(archive, tmp_path / "out3", Limits(max_archive_bytes=10))


def test_tar_total_size_cap(tmp_path):
    archive = make_tar(tmp_path / "big.tar.gz", {f"pkg/m{i}.py": b"#" * 5000 for i in range(5)})
    with pytest.raises(UnsafeArchiveError):
        safe_unpack(archive, tmp_path / "out", Limits(max_total_bytes=6000))


def test_damaged_and_non_archives_give_one_line_errors(tmp_path):
    (tmp_path / "junk.whl").write_bytes(b"this is not a zip file")
    with pytest.raises(BreakcheckError, match="not a zip or tar"):
        safe_unpack(tmp_path / "junk.whl", tmp_path / "o1")
    good = make_tar(tmp_path / "good.tar.gz", {"pkg/__init__.py": b"X = 1\n" * 1000})
    (tmp_path / "cut.tar.gz").write_bytes(good.read_bytes()[:60])
    with pytest.raises(BreakcheckError):
        safe_unpack(tmp_path / "cut.tar.gz", tmp_path / "o2")
    (tmp_path / "empty.zip").write_bytes(b"")
    with pytest.raises(BreakcheckError):
        safe_unpack(tmp_path / "empty.zip", tmp_path / "o3")
    with pytest.raises(BreakcheckError, match="not found"):
        safe_unpack(tmp_path / "missing.whl", tmp_path / "o4")
    with pytest.raises(BreakcheckError, match="folder"):
        safe_unpack(tmp_path, tmp_path / "o5")


def test_safe_parts_details():
    assert safe_parts("pkg/./mod.py") == ["pkg", "mod.py"]
    assert safe_parts("pkg\\win\\mod.py") == ["pkg", "win", "mod.py"]
    assert safe_parts("") is None and safe_parts("./") is None
    assert safe_parts("pkg/NUL.py") is None and safe_parts("pkg/a:b.py") is None
    assert safe_parts("pkg/grüße_🙂.py") == ["pkg", "grüße_🙂.py"]
    with pytest.raises(UnsafeArchiveError):
        safe_parts("pkg/\x00.py")
    with pytest.raises(UnsafeArchiveError):
        safe_parts("..")


@pytest.mark.skipif(sys.platform == "win32", reason="chmod does not make a folder read-only on Windows")
def test_unwritable_destination_is_a_plain_error(tmp_path):
    import os

    if os.geteuid() == 0:
        pytest.skip("root ignores folder permissions")
    archive = make_zip(tmp_path / "a.zip", {"pkg/__init__.py": b""})
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with pytest.raises(BreakcheckError, match="permission denied"):
            safe_unpack(archive, locked / "out")
    finally:
        locked.chmod(0o700)
