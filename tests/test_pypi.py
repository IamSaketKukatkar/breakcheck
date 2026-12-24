import hashlib
import io
import json
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from breakcheck.errors import NetworkError, UsageError
from breakcheck.pypi import PyPIClient, check_url, normalise_name, parse_retry_after, pick_file

FIXTURES = Path(__file__).parent / "fixtures"


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def http_error(code, headers=None):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError("https://pypi.org/x", code, "error", msg, None)


class FakeNet:
    """A scripted replacement for urlopen: each URL maps to a list of answers used in order."""

    def __init__(self, routes):
        self.routes = {url: list(answers) for url, answers in routes.items()}
        self.calls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.calls.append((url, timeout, dict(request.header_items())))
        answers = self.routes.get(url)
        if not answers:
            raise http_error(404)
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)


def client(tmp_path, routes, **kwargs):
    net = FakeNet(routes)
    sleeps = []
    c = PyPIClient(cache_dir=tmp_path / "cache", opener=net, sleep=sleeps.append, **kwargs)
    return c, net, sleeps


def file_entry(data: bytes, filename="demo-1.0-py3-none-any.whl", **extra):
    entry = {
        "filename": filename,
        "packagetype": "bdist_wheel",
        "url": f"https://files.pythonhosted.org/packages/ab/cd/{filename}",
        "size": len(data),
        "digests": {"sha256": hashlib.sha256(data).hexdigest()},
    }
    entry.update(extra)
    return entry


def test_real_fixture_pick_file_prefers_the_pure_wheel():
    project = json.loads((FIXTURES / "pypi_h11_trimmed.json").read_text(encoding="utf-8"))
    chosen = pick_file(project["releases"]["0.14.0"])
    assert chosen["filename"] == "h11-0.14.0-py3-none-any.whl"
    assert len(chosen["digests"]["sha256"]) == 64
    check_url(chosen["url"])  # real PyPI file URLs are on the allowlist


def test_pick_file_falls_back_to_sdist_and_fails_without_either():
    files = [
        {"filename": "x-1.0-cp312-cp312-manylinux_2_17_x86_64.whl", "packagetype": "bdist_wheel"},
        {"filename": "x-1.0.zip", "packagetype": "sdist"},
        {"filename": "x-1.0.tar.gz", "packagetype": "sdist"},
    ]
    assert pick_file(files)["filename"] == "x-1.0.tar.gz"
    with pytest.raises(NetworkError, match="no pure-Python wheel"):
        pick_file(files[:1])
    with pytest.raises(NetworkError):
        pick_file([])


@pytest.mark.parametrize(
    "url",
    [
        "http://pypi.org/pypi/x/json",
        "https://evil.example/pypi/x/json",
        "https://pypi.org.evil.example/x",
        "https://user:pw@pypi.org/x",
        "https://pypi.org:8443/x",
        "ftp://files.pythonhosted.org/x",
        "file:///etc/passwd",
        "https://[::1/x",
    ],
)
def test_url_allowlist(url):
    with pytest.raises(NetworkError):
        check_url(url)


def test_project_name_validation():
    assert normalise_name("Flask_SQLAlchemy.ext") == "flask-sqlalchemy-ext"
    for bad in ("", "../etc", "a/b", "name?x=1", "-lead", "sp ace", "naïve", "x" * 300):
        with pytest.raises(UsageError):
            normalise_name(bad)


def test_release_files_and_download_verifies_hash_and_caches(tmp_path):
    data = b"PK fake wheel bytes" * 10
    entry = file_entry(data)
    routes = {
        "https://pypi.org/pypi/demo/1.0/json": [json.dumps({"urls": [entry]}).encode()],
        entry["url"]: [data],
    }
    c, net, _ = client(tmp_path, routes)
    path = c.fetch_release("Demo", "1.0")
    assert path.read_bytes() == data and tmp_path / "cache" in path.parents
    assert net.calls[0][2]["User-agent"].startswith("breakcheck/") and net.calls[0][1] == 30.0
    before = len(net.calls)
    assert c.fetch_release("demo", "1.0") == path  # metadata and file both come from the cache
    assert len(net.calls) == before and c.cache_hits == 2


def test_hash_mismatch_is_rejected_and_nothing_is_kept(tmp_path):
    entry = file_entry(b"the real bytes")
    c, _, _ = client(tmp_path, {entry["url"]: [b"tampered bytes!"]})
    with pytest.raises(NetworkError, match="does not match"):
        c.download(entry)
    leftovers = [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]
    assert leftovers == []


def test_corrupted_cache_entry_is_downloaded_again(tmp_path):
    data = b"good bytes"
    entry = file_entry(data)
    c, net, _ = client(tmp_path, {entry["url"]: [data]})
    path = c.download(entry)
    path.write_bytes(b"bit rot")
    assert c.download(entry).read_bytes() == data and len(net.calls) == 2


def test_missing_or_bad_digest_refuses_to_download(tmp_path):
    c, net, _ = client(tmp_path, {})
    for digests in (None, {}, {"sha256": "abc"}, {"md5": "x" * 32}):
        entry = file_entry(b"x")
        entry["digests"] = digests
        with pytest.raises(NetworkError, match="SHA-256"):
            c.download(entry)
    assert net.calls == []


def test_file_url_off_the_allowlist_is_refused(tmp_path):
    entry = file_entry(b"x")
    entry["url"] = "https://evil.example/demo-1.0-py3-none-any.whl"
    c, net, _ = client(tmp_path, {})
    with pytest.raises(NetworkError, match="allowlist"):
        c.download(entry)
    assert net.calls == []


def test_size_caps(tmp_path):
    data = b"z" * 5000
    entry = file_entry(data)
    c, net, _ = client(tmp_path, {entry["url"]: [data]}, max_file_bytes=1000)
    with pytest.raises(NetworkError, match="download cap"):
        c.download(entry)
    assert net.calls == []
    entry["size"] = 10  # the index lies about the size; the stream is still cut off
    with pytest.raises(NetworkError, match="larger than"):
        c.download(entry)


def test_404_is_not_retried(tmp_path):
    c, net, sleeps = client(tmp_path, {})
    with pytest.raises(NetworkError, match="404"):
        c.project("does-not-exist")
    assert len(net.calls) == 1 and sleeps == []


def test_429_honours_retry_after_then_succeeds(tmp_path):
    url = "https://pypi.org/pypi/demo/json"
    c, net, sleeps = client(tmp_path, {url: [http_error(429, {"Retry-After": "7"}), b'{"releases": {}}']})
    assert c.project("demo") == {"releases": {}}
    assert sleeps == [7.0] and len(net.calls) == 2


def test_retry_after_is_capped_and_5xx_gives_up(tmp_path):
    url = "https://pypi.org/pypi/demo/json"
    c, net, sleeps = client(tmp_path, {url: [http_error(503, {"Retry-After": "99999"})]}, retries=2)
    with pytest.raises(NetworkError, match="HTTP 503 after 3 tries"):
        c.project("demo")
    assert sleeps == [30.0, 30.0] and len(net.calls) == 3


def test_timeouts_and_connection_errors_back_off_then_fail(tmp_path):
    url = "https://pypi.org/pypi/demo/json"
    c, _, sleeps = client(tmp_path, {url: [TimeoutError()]}, retries=3, backoff=0.5)
    with pytest.raises(NetworkError, match="timed out after 4 tries"):
        c.project("demo")
    assert sleeps == [0.5, 1.0, 2.0]
    c, _, _ = client(tmp_path, {url: [urllib.error.URLError("Name or service not known")]}, retries=0)
    with pytest.raises(NetworkError, match="Name or service not known"):
        c.project("demo")
    c, _, _ = client(tmp_path, {url: [ConnectionResetError("reset by peer")]}, retries=0)
    with pytest.raises(NetworkError, match="reset"):
        c.project("demo")


def test_other_4xx_fails_at_once(tmp_path):
    c, net, _ = client(tmp_path, {"https://pypi.org/pypi/demo/json": [http_error(403)]})
    with pytest.raises(NetworkError, match="HTTP 403"):
        c.project("demo")
    assert len(net.calls) == 1


def test_bad_json_and_wrong_shape(tmp_path):
    url = "https://pypi.org/pypi/demo/json"
    c, _, _ = client(tmp_path, {url: [b"<html>maintenance</html>"]})
    with pytest.raises(NetworkError, match="not JSON"):
        c.project("demo")
    c, _, _ = client(tmp_path / "b", {url: [b"[1, 2]"]})
    with pytest.raises(NetworkError, match="unexpected shape"):
        c.project("demo")
    c, _, _ = client(tmp_path / "c", {"https://pypi.org/pypi/demo/1.0/json": [b'{"urls": []}']})
    with pytest.raises(NetworkError, match="no files"):
        c.release_files("demo", "1.0")


def test_invalid_version_is_a_usage_error_before_any_request(tmp_path):
    c, net, _ = client(tmp_path, {})
    with pytest.raises(UsageError):
        c.release_files("demo", "../../1.0")
    assert net.calls == []


def test_offline_mode_uses_cache_only(tmp_path):
    c, net, _ = client(tmp_path, {}, offline=True)
    with pytest.raises(NetworkError, match="offline"):
        c.project("demo")
    assert net.calls == []


def test_retry_after_parsing():
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after(None) is None and parse_retry_after("soon") is None
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:10 GMT", now=1445412480.0) == 10.0
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412490.0) == 0.0
