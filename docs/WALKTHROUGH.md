# Walkthrough

A tour of the code, file by file, in the order the data flows. Then five
questions an interviewer might ask, with honest answers.

## The pipeline in one picture

```
 two inputs                 extract.py            diff.py           semver.py        reports/
(folder / wheel /   --->   Snapshot (old)  --->  list of      --->  Verdict   --->  text / json /
 sdist / git ref /         Snapshot (new)        Finding                            markdown /
 PyPI release)                                                                      sarif / html
      |
 sources.py, archive.py, gitsrc.py, pypi.py  (get a folder of .py files, safely)
```

`check.py` glues the steps together; `cli.py` is the only place that prints or
exits.

## The files

### `breakcheck/__init__.py`, `__main__.py`, `errors.py`

`__version__` lives in `__init__.py`. `__main__.py` lets `python -m breakcheck`
work. `errors.py` defines `BreakcheckError` and three subclasses
(`UsageError`, `UnsafeArchiveError`, `NetworkError`). Every expected failure
anywhere in the tool raises one of these with a one-sentence message, and
`cli.main` turns it into one stderr line and exit code 2. That is how the tool
avoids tracebacks without sprinkling `try/except` everywhere.

### `breakcheck/pep440.py`

Version parsing, written from the regular expression in PEP 440 Appendix B.

- `Version.parse(text)` accepts everything the spec accepts (`v1.0`,
  `1.0-rc.1`, `1!2.0`, `1.0.post1.dev2`, `1.0+local`) and rejects anything
  else, including strings longer than 200 characters.
- `Version._key()` builds the sort key: epoch, release with trailing zeros
  removed, then pre / post / dev with the sentinel values the spec describes
  (a dev release sorts before a pre-release, which sorts before the final).
- `classify_bump(old, new)` returns `epoch`, `major`, `minor`, `patch`,
  `same-release`, `same` or `downgrade`. `1.0 -> 1.0.0` is `same`, and
  `1.2rc1 -> 1.2` is `same-release`.

### `breakcheck/model.py`

Plain dataclasses: `Param`, `Func`, `Attr`, `Class`, `External`, `ModuleInfo`
and `Snapshot`. A `Snapshot` holds:

- `symbols`: every definition, keyed by where it is defined (`pkg.mod.Name`).
- `paths`: every *public* dotted path, mapped to the definition behind it.
  `requests.Session` and `requests.sessions.Session` are two paths to one
  symbol.

`Func.signature()` renders the readable one-line signature used in reports.
`Snapshot.to_dict` / `from_dict` give a JSON form (format 1), which is what
`breakcheck dump` writes and what the survey caches.

### `breakcheck/extract.py`

The largest file, and the heart of the tool. It works in two phases.

**Phase 1: one file at a time.** `parse_module` calls `ast.parse` and walks
the top level with `_ModuleBuilder`.

- `_flat` flattens `if` / `try` / `with` blocks so that names defined under
  `if sys.version_info >= ...` or `try: ... except ImportError:` are seen. For
  `if TYPE_CHECKING:` the `else` branch wins, because that is what exists at
  run time.
- `_build_func` records parameters with their kind (positional-only,
  positional-or-keyword, `*args`, keyword-only, `**kwargs`), default text,
  annotation text, decorators, `async`, and whether the body has `yield`.
- `_build_class` records bases, methods, class attributes, `self.x = ...`
  assignments in methods (instance attributes), dataclass and attrs fields,
  enum members, `__slots__`, and class-level aliases such as
  `addParseAction = add_parse_action`.
- The builder also reads `__all__` in its common forms (list, tuple, `+=`,
  `.append`, `.extend`), plain and star imports, and it recognises
  `X = decorate(X)` as "still the same class".

**Phase 2: the whole package.** `Resolver` answers "what does this name in
this module point to?".

- `resolve_name` follows imports and star imports across modules, with a
  guard against import cycles.
- `public_names` applies the public-name rule from the README.
- `finish_class` flattens inheritance: it walks the bases (including a small
  allowlist of standard-library bases such as `Exception`, `dict`, `Enum`,
  `collections.abc.*`), copies inherited members down, and builds an
  `__init__` for dataclasses and for classes that inherit one.
- `build` produces the final `Snapshot`.

`load_modules` finds and reads the files. A file that does not parse is
recorded in `skipped` and its module in `skipped_modules`; nothing is silently
dropped.

### `breakcheck/rules.py`

The catalogue: one `Rule` per id with a slug, a level (`breaking`, `warning`,
`minor`), a title and a longer explanation. Reports and `breakcheck rules`
read from here, so ids and wording stay in one place.

### `breakcheck/diff.py`

`diff_snapshots(old, new)` returns a list of `Finding`. The `_Differ` class
does the work:

- `run` walks every public path of the old snapshot. If the path is gone it
  calls `_removed`; if it is still there it calls `_compare`. Then `_added`
  lists new paths.
- `_compare_params` is the careful part. It lines up old and new parameters
  and decides between removed (BC010), renamed (BC018), new required (BC011),
  inserted before existing positional ones (BC019), reordered (BC012), became
  keyword-only (BC013), lost its default (BC014), became positional-only
  (BC015). If the new function takes `**kwargs`, a "removed" keyword becomes a
  warning (BC111), because it may still be accepted.
- `_compare_classes` compares members and bases. `_lost_bases` collapses "no
  longer inherits from A, and therefore not from A's five ancestors either"
  into one finding. `_members_done` makes sure a method removed from a base
  class is reported once, on the class that defined it.
- `emit` attaches aliases ("also reachable as") and removes duplicates.
- `annotation_change` compares annotations as sets of union members, so
  `Optional[int]` and `int | None` are equal, and "wider" versus "narrower"
  can be told apart.

`Finding.fingerprint` is a short hash of rule, symbol and a key. It is what
the baseline file stores.

### `breakcheck/semver.py`

`judge(old, new, breaking, additions, zero_policy, strict_additions)` returns a
`Verdict` with a status (`ok`, `violation`, `unknown`), the bump that was
made, the bump that was needed, a one-sentence reason and optional notes. The
0.x policies (`shift`, `anything`, `strict`) are applied here. If a version
cannot be parsed the status is `unknown`, never a guess.

### `breakcheck/config.py`

- `load_config` reads `[tool.breakcheck]` with `tomllib` and validates every
  key; an unknown key is an error, not ignored.
- `load_baseline` / `write_baseline` read and write the accepted-findings file.
- `apply_filters` drops findings matched by `exclude` globs, ignored rules or
  the baseline, and counts how many were suppressed so the report can say so.
- `atomic_write` writes through a temporary file in the same folder and
  renames it over the target, so a crash never leaves half a report.
- `read_limited` refuses to read config files above a size cap.

### `breakcheck/archive.py`

`safe_unpack(archive, dest, limits)` handles `.whl`, `.zip` and `.tar.*`. It
never calls `extractall`. For each member, `safe_parts` rejects absolute
paths, drive letters, `..`, backslash tricks and empty parts; links and
special files are refused; sizes are counted against `Limits` *while*
copying, so a member that lies about its size is still caught. Only `.py`
files and metadata files are written.

### `breakcheck/sources.py`

`find_roots` works out where the importable package is inside whatever was
unpacked: a wheel (uses `top_level.txt` when present), an sdist (one wrapper
folder, then `src/` or flat layout), or a plain folder. `detect_version`
reads the version from `METADATA`, `PKG-INFO` or `pyproject.toml`;
`version_from_filename` and `version_from_ref` are the fallbacks.

### `breakcheck/gitsrc.py`

`check_ref` rejects refs that are empty, start with `-`, or contain control
characters. `resolve_commit` runs
`git rev-parse --verify --quiet --end-of-options <ref>^{commit}` and
`export_commit` pipes `git archive --format=tar <sha>` into `safe_unpack`.
Git is always called with an argument list and a timeout.

### `breakcheck/pypi.py`

`PyPIClient` talks to the PyPI JSON API.

- `check_url` allows only `https://pypi.org` and
  `https://files.pythonhosted.org`. `_CheckedRedirects` applies the same check
  to every redirect.
- `_fetch` has a timeout, a size cap, and bounded retries with exponential
  backoff; `parse_retry_after` honours `Retry-After` on 429 and 503 (capped).
- `pick_file` prefers a pure-Python wheel (`-none-any.whl`), then an sdist. A
  platform-specific wheel is never chosen.
- `download` streams to a temporary file while hashing, compares with the
  SHA-256 from the JSON, and only then moves the file into the cache.
- `--offline` serves from the cache only.

### `breakcheck/check.py`

`load_snapshot(spec, version, options)` turns one command-line argument into a
`Snapshot`, whatever it is. `compare(old, new, ...)` runs diff, filters and
verdict and returns a `CheckResult`, which every reporter takes as input.

### `breakcheck/reports/`

One small module per format, registered in `RENDERERS`.

- `text.py`: the terminal report.
- `json_out.py`: `CheckResult.to_dict()` as JSON.
- `markdown.py`: a table for pull-request comments, with pipes and backticks
  escaped.
- `sarif.py`: SARIF 2.1.0 with the rule catalogue under `tool.driver.rules`,
  file and line for each result, and the fingerprint under
  `partialFingerprints`.
- `html.py`: one self-contained file. `e()` escapes every value, `safe_link`
  only links to two known hosts, and `csp()` builds a Content-Security-Policy
  that allows nothing except the one inline style sheet, pinned by its
  SHA-256.

### `breakcheck/cli.py`

`argparse` with five subcommands (`diff`, `git`, `pypi`, `dump`, `rules`).
Numeric flags are validated with custom types. `main` maps
`BreakcheckError` to exit 2, `KeyboardInterrupt` to 130, and the gate result
to 0 or 1.

### `scripts/` (evaluation only, not part of the installed tool)

- `survey.py`: downloads every release of the listed libraries, extracts
  snapshots in a process pool, and diffs neighbours.
- `summarize.py`: turns the raw result into `examples/survey/*.json`.
- `recall.py`: checks the documented breaking changes in
  `examples/evaluation/known_breaks.json`.
- `dynamic_proof.py`: installs old and new releases in throwaway virtual
  environments and runs caller scripts. This is the only code in the
  repository that runs third-party package code, and it is never used by the
  tool itself.
- `bench.py`: timing.

### `tests/`

One test file per module. `conftest.py` has helpers that write a small
package into `tmp_path` and return its snapshot or the findings between two
versions of it. The edge cases covered include empty packages, syntax errors,
unicode and emoji identifiers, CRLF files and BOMs, Windows-style paths inside
archives, zip-slip and symlink archives, oversized members, bad versions,
missing files, HTTP 429 with `Retry-After`, timeouts, hash mismatches,
redirects to other hosts, and invalid values for every CLI flag. No test uses
the network.

## Five interview questions

### 1. Why parse the source instead of importing the package and using `inspect`?

Importing runs the package's code. That means installing it and all its
dependencies, for two versions, on a Python that both versions support, and
trusting whatever runs at import time. Parsing needs only the files. It works
on a wheel straight from PyPI, on a release from 2015, and on code I do not
trust.

The cost is real. Anything created at run time is invisible: attributes added
with `setattr`, classes built by metaclasses, names served by a module
`__getattr__`, functions replaced by decorators. In my precision sample one of
the four tool errors was exactly this (a `@click.command` function). Tools
that import, like pidiff and AexPy, see the true objects. I chose safety and
reach over completeness, and where the tool knows it is guessing it reports a
warning rather than a breaking change.

### 2. How do you decide what is "public"? What goes wrong?

By naming, following PEP 8: no leading underscore anywhere in the dotted
path, `__all__` when it exists, and re-exports in `__init__.py`. It is the
only rule that can be applied without asking the authors.

It goes wrong in both directions, and I measured both. In the precision
sample, 18 of 50 findings were real changes to names that are public by that
rule but look internal by intent (compat shims, undocumented helpers). In the
recall list, all three misses were names the rule calls private but the
project's own changelog treats as breaking, such as `RawURL` in httpx's
`_types` module. There is no fix inside the tool for this; a project has to
state its boundary, which is what the `exclude` and `private-modules`
settings are for. A better version could also read the project's
documentation to learn which names are documented.

### 3. A parameter was added in the middle of a signature with a default. Why is that breaking?

Because of positional calls. In requests 2.4.2, `json` was added to
`Session.request` between `data` and `headers`. A call like
`session.request("GET", url, None, None, my_headers)` used to pass
`my_headers` as `headers`. Now the same call passes it as `json`. Nothing
raises at the call site; the request is just wrong. It was the most common
finding in the survey (77 of 339 flagged releases). The compatible way is to
add new parameters at the end, or make them keyword-only.

I confirmed one of these by running it: more-itertools 8.7.0 added `key`
before `reverse` in `sort_together`, and `sort_together(x, (0,), True)` then
fails with `'bool' object is not callable`.

### 4. How do you know the tool's output can be trusted?

Three checks, each with its limits.

- Precision: a random sample of 50 findings drawn after the rules were frozen,
  each checked by hand against the source. 46 were real changes (92%), 28 of
  them on clearly public names (56%), 4 were tool errors. Fifty is a small
  sample and I was the only reviewer, so the intervals are wide and my
  "internal by intent" call is a judgement.
- Recall: 41 breaking changes taken from changelogs before looking at the
  tool's output. After dropping one that turned out not to be breaking, 36 of
  40 were reported as breaking. Two of those needed fixes that the list itself
  prompted, so the first-run figure, 34 of 40, is the cleaner one. The list
  only contains changes that changelogs name by symbol, which favours a static
  tool.
- Dynamic: for 14 findings I installed the old and new release and ran a tiny
  script. 12 failed on the new version as predicted, 1 passed on both (a tool
  error I had not seen before), 1 could not run on Python 3.12 at all.

What I cannot measure this way is how many breaking changes exist that nobody
documented and the tool did not flag.

### 5. What would you change to make this production-grade?

- Fix the four known false-positive patterns, starting with "definition moved
  but still imported back", which is common in refactors.
- Read `.pyi` stubs and `py.typed` packages, and compare types as types
  instead of text.
- Learn the documented API from the project's docs or from an explicit
  manifest, so the public boundary stops being a guess.
- Add an optional sandboxed dynamic mode for projects that want the accuracy
  of real imports.
- Suggest the fix, not only the problem: "move `json` to the end or make it
  keyword-only".
- Run the survey on a few thousand packages with several reviewers, so the
  precision figure means something beyond 30 libraries.

Compared with cargo-semver-checks or japicmp, the gap is mostly not
engineering effort. Those tools work from compiler output in languages where
visibility and types are explicit. In Python both are conventions, so a
static tool here will always trade some false positives for coverage.
