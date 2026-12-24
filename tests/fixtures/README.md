# Test fixtures

* `pypi_h11_trimmed.json`: real data. The PyPI JSON document for the `h11`
  project (`https://pypi.org/pypi/h11/json`), captured on 24 Dec 2026 and
  trimmed to three releases and to the fields breakcheck reads (file name,
  package type, URL, size, digests, yanked flag, upload time).

Everything else the tests use (small packages, wheels, tarballs, git
repositories, HTTP responses) is synthetic and is built inside the test that
uses it, so it is obvious what each test feeds in.
