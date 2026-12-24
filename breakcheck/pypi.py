"""Download releases from PyPI, carefully.

Rules enforced on every request:

* https only, and only to ``pypi.org`` (metadata) and
  ``files.pythonhosted.org`` (files); redirects are checked against the same
  list, so a redirect cannot lead anywhere else;
* a timeout on every request and a cap on every response size;
* bounded retries with exponential backoff for timeouts, 429 and 5xx,
  honouring ``Retry-After`` (capped);
* every downloaded file is hashed while it streams to disk and must match the
  SHA-256 digest from PyPI's JSON API, otherwise it is deleted;
* files are cached on disk under their SHA-256, and re-verified when reused.

The User-Agent is ``breakcheck/<version>`` and nothing else.
"""

from __future__ import annotations

import contextlib
import email.utils
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .errors import NetworkError, UsageError
from .pep440 import InvalidVersion, Version

INDEX_HOST = "pypi.org"
ALLOWED_HOSTS = frozenset({INDEX_HOST, "files.pythonhosted.org"})
USER_AGENT = f"breakcheck/{__version__}"
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_RETRY_AFTER = 30.0
METADATA_TTL = 3600.0
_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,200}[A-Za-z0-9])?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SDIST_SUFFIXES = (".tar.gz", ".zip", ".tar.bz2", ".tgz")


def default_cache_dir() -> Path:
    env = os.environ.get("BREAKCHECK_CACHE_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "breakcheck" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "breakcheck"
    return Path(os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")) / "breakcheck"


def check_url(url: str) -> None:
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise NetworkError("refusing a URL that cannot be parsed") from None
    if parts.scheme != "https":
        raise NetworkError(f"refusing non-https URL: {url}")
    if parts.hostname not in ALLOWED_HOSTS or parts.username or parts.password or port not in (None, 443):
        raise NetworkError(f"refusing request to a host that is not on the allowlist: {parts.hostname}")


def normalise_name(name: str) -> str:
    """PEP 503 normal form; also rejects anything that is not a project name."""
    if not _NAME.match(name):
        raise UsageError(f"not a valid PyPI project name: {name!r}")
    return re.sub(r"[-_.]+", "-", name).lower()


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener() -> Callable:
    return urllib.request.build_opener(_CheckedRedirects).open


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - (now if now is not None else time.time()))


def pick_file(files: list[dict]) -> dict:
    """Choose which file of a release to analyse: a pure-Python wheel, else the sdist."""
    usable = [f for f in files if isinstance(f, dict) and isinstance(f.get("filename"), str)]
    wheels = [f for f in usable if f["filename"].endswith("-none-any.whl")]
    wheels.sort(key=lambda f: ("py3" not in f["filename"], f["filename"]))
    sdists = [f for f in usable if f.get("packagetype") == "sdist" or f["filename"].endswith(_SDIST_SUFFIXES)]
    sdists = [f for f in sdists if not f["filename"].endswith(".whl")]
    sdists.sort(key=lambda f: (not f["filename"].endswith(".tar.gz"), f["filename"]))
    for candidate in [*wheels, *sdists]:
        return candidate
    raise NetworkError("this release has no pure-Python wheel and no sdist on PyPI")


class PyPIClient:
    def __init__(
        self,
        cache_dir: Path | None = None,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 0.5,
        opener: Callable | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_file_bytes: int = MAX_FILE_BYTES,
        offline: bool = False,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else default_cache_dir()
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self._open = opener or _default_opener()
        self._sleep = sleep
        self.max_file_bytes = max_file_bytes
        self.offline = offline
        self.requests_made = 0
        self.cache_hits = 0

    # -- low level -----------------------------------------------------------
    def _fetch(self, url: str, sink, cap: int) -> None:
        """GET ``url`` and feed the body to ``sink(chunk)``; retries are handled here."""
        check_url(url)
        if self.offline:
            raise NetworkError(f"offline mode: {urllib.parse.urlsplit(url).path} is not in the cache")
        host = urllib.parse.urlsplit(url).hostname
        last_error = "unknown error"
        for attempt in range(self.retries + 1):
            wait: float | None = None
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            try:
                self.requests_made += 1
                sink(None)  # reset
                # check_url above enforced https and the host allowlist
                with self._open(req, timeout=self.timeout) as resp:  # nosec B310
                    total = 0
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            return
                        total += len(chunk)
                        if total > cap:
                            raise NetworkError(f"response from {host} is larger than {cap} bytes")
                        sink(chunk)
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    raise NetworkError(
                        f"{host} answered 404 (not found) for {urllib.parse.urlsplit(url).path}"
                    ) from None
                last_error = f"HTTP {exc.code}"
                if exc.code != 429 and exc.code < 500:
                    raise NetworkError(f"{host} answered HTTP {exc.code}") from None
                wait = parse_retry_after(exc.headers.get("Retry-After") if exc.headers else None)
            except TimeoutError:
                last_error = "timed out"
            except urllib.error.URLError as exc:
                reason = exc.reason
                last_error = "timed out" if isinstance(reason, TimeoutError) else str(reason)
            except (ConnectionError, OSError) as exc:
                last_error = str(exc) or exc.__class__.__name__
            if attempt == self.retries:
                break
            delay = self.backoff * (2**attempt)
            if wait is not None:
                delay = max(delay, min(wait, MAX_RETRY_AFTER))
            self._sleep(delay)
        raise NetworkError(f"{host}: {last_error} after {self.retries + 1} tries")

    def _get_json(self, url: str, cache_name: str) -> dict:
        cache_path = self.cache_dir / "metadata" / cache_name
        try:
            fresh = time.time() - cache_path.stat().st_mtime < METADATA_TTL
        except OSError:
            fresh = False
        if fresh or (self.offline and cache_path.is_file()):
            try:
                self.cache_hits += 1
                return json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self.cache_hits -= 1
        chunks: list[bytes] = []

        def sink(chunk: bytes | None) -> None:
            if chunk is None:
                chunks.clear()
            else:
                chunks.append(chunk)

        self._fetch(url, sink, MAX_JSON_BYTES)
        try:
            data = json.loads(b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise NetworkError(f"{INDEX_HOST} sent something that is not JSON") from None
        if not isinstance(data, dict):
            raise NetworkError(f"{INDEX_HOST} sent JSON of an unexpected shape")
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=cache_path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, cache_path)
        except OSError:
            pass  # the cache is only an optimisation
        return data

    # -- PyPI ----------------------------------------------------------------
    def project(self, name: str) -> dict:
        """The project's JSON document: ``info`` and every release with its files."""
        norm = normalise_name(name)
        return self._get_json(f"https://{INDEX_HOST}/pypi/{norm}/json", f"{norm}.json")

    def release_files(self, name: str, version: str) -> list[dict]:
        norm = normalise_name(name)
        try:
            Version.parse(version)
        except InvalidVersion as exc:
            raise UsageError(str(exc)) from None
        quoted = urllib.parse.quote(version.strip(), safe="")
        data = self._get_json(f"https://{INDEX_HOST}/pypi/{norm}/{quoted}/json", f"{norm}=={quoted}.json")
        files = data.get("urls")
        if not isinstance(files, list) or not files:
            raise NetworkError(f"{name} {version} has no files on PyPI")
        return files

    def download(self, info: dict) -> Path:
        """Download one release file (or reuse the cached copy) and verify its SHA-256."""
        url, filename = info.get("url"), info.get("filename")
        digest = (info.get("digests") or {}).get("sha256") if isinstance(info.get("digests"), dict) else None
        if not isinstance(url, str) or not isinstance(filename, str):
            raise NetworkError("PyPI file entry has no URL or file name")
        if not isinstance(digest, str) or not _SHA256.match(digest):
            raise NetworkError(f"PyPI lists no SHA-256 digest for {filename}; refusing to download it")
        check_url(url)
        safe_name = re.sub(r"[^A-Za-z0-9._+-]", "_", filename)[-150:]
        target = self.cache_dir / "files" / digest[:2] / f"{digest[:16]}-{safe_name}"
        if target.is_file() and _sha256_of(target) == digest:
            self.cache_hits += 1
            return target
        declared = info.get("size")
        cap = self.max_file_bytes
        if isinstance(declared, int) and declared > cap:
            raise NetworkError(f"{filename} is {declared} bytes, over the {cap} byte download cap")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".part")
        state = {"hash": hashlib.sha256()}
        try:
            with os.fdopen(fd, "wb") as out:

                def sink(chunk: bytes | None) -> None:
                    if chunk is None:
                        out.seek(0)
                        out.truncate()
                        state["hash"] = hashlib.sha256()
                    else:
                        out.write(chunk)
                        state["hash"].update(chunk)

                self._fetch(url, sink, cap)
            if state["hash"].hexdigest() != digest:
                raise NetworkError(
                    f"SHA-256 of {filename} does not match the digest PyPI published; file discarded"
                )
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
        return target

    def fetch_release(self, name: str, version: str) -> Path:
        return self.download(pick_file(self.release_files(name, version)))


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()
