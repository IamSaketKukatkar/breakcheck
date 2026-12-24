# breakcheck

![CI](https://github.com/IamSaketKukatkar/breakcheck/actions/workflows/ci.yml/badge.svg)

**breakcheck compares two versions of a Python library, lists every change to
the public API that can break code calling it, and tells you whether the
version number went up by enough.** It reads the source with Python's `ast`
module. It never imports or runs the code it checks.

```console
$ breakcheck pypi requests 2.4.1 2.4.2
BREAKING (2)
  BC019 positional-parameter-inserted: requests.Session.request [requests/sessions.py:378]
      `requests.Session.request` gained positional parameter(s) `json` before existing ones.
      ...
Semver verdict: VIOLATION. 2.4.1 -> 2.4.2 is a patch bump, but 2 breaking changes were detected.
```

Zero runtime dependencies. Python 3.11+. MIT licence.

## Headline result

On 24 Dec 2026 I ran breakcheck over the full release history of 30 popular
pure-Python libraries from PyPI (2,499 releases, 2,321 neighbouring release
pairs checked).

> **339 of the 1,943 releases whose version number promises compatibility
> (17.4%) contained at least one detected API change that can break callers.**
> For releases at 1.0 or later it is 233 of 1,473 minor and patch releases
> (15.8%). In a hand-checked random sample of 50 of those findings, 46 (92%)
> were real changes in the source and 4 were tool errors.

("Promises compatibility" means a minor or patch bump at 1.0 or later, or a
patch bump below 1.0. Minor bumps below 1.0 are allowed to break under the
default policy and are not counted.)

Read that number with the caveats in [the survey section](#the-survey-real-data),
especially this one: only 28 of the 50 (56%) touched a name the project
clearly meant to be public. The other 18 were real changes to names that look
public by Python's naming rule but were probably internal helpers.

This is not a claim that any project was careless. Several of these projects
use calendar versions or never promised semantic versioning, and many of the
changes were deliberate, announced, and preceded by deprecation warnings. The
point is narrower: a version number alone does not tell you whether an upgrade
is safe, and a tool can find most of the risky changes before you upgrade.

## Why this exists

Semantic versioning says a breaking change needs a new major version. In
practice people decide the version number by memory, at release time. Things
slip through: a parameter added in the middle of a signature, a helper removed
because "nobody uses it", a base class dropped during a refactor.

Library authors want a check in CI that says "this pull request removes a
public function, so the next release cannot be a patch". Library users want to
know what a `2.4.1 -> 2.4.2` upgrade will do before they run it. breakcheck
answers both, without installing or running either version, so it is safe to
point at code you do not trust.

## Quick start

```console
$ python -m venv .venv && .venv/bin/pip install -e .
$ breakcheck --version
```

Compare two things. Each side can be a folder, a wheel, an sdist, a single
`.py` file, or a saved snapshot:

```console
$ breakcheck diff old/ new/
$ breakcheck diff dist/mylib-1.2.0-py3-none-any.whl dist/mylib-1.2.1-py3-none-any.whl
```

Compare two commits, tags or branches of a local git repository:

```console
$ breakcheck git . v1.2.0 HEAD
```

Download two releases from PyPI and compare them (https only, hashes checked):

```console
$ breakcheck pypi urllib3 2.5.0 2.6.0
```

Other outputs and options:

```console
$ breakcheck diff old/ new/ --json                 # machine-readable
$ breakcheck diff old/ new/ --sarif out.sarif      # for code-scanning dashboards
$ breakcheck diff old/ new/ --markdown -           # paste into a pull request
$ breakcheck diff old/ new/ --html report.html     # one self-contained file
$ breakcheck diff old/ new/ --fail-on breaking     # exit 1 on any breaking change
$ breakcheck diff old/ new/ --write-baseline accepted.json   # accept today's findings
$ breakcheck dump path/to/pkg > api.json           # save a snapshot for later
$ breakcheck rules                                 # list every rule
```

Settings can live in `pyproject.toml`:

```toml
[tool.breakcheck]
exclude = ["mylib.experimental.*"]     # symbols to ignore
private-modules = ["mylib.internal*"]  # modules to treat as private
ignore-rules = ["BC101"]               # rule ids or names
zero-policy = "shift"                  # shift | anything | strict
fail-on = "semver-violation"           # breaking | semver-violation | never
baseline = "accepted.json"             # findings already accepted
```

## A real example run

Run on 24 Dec 2026 against the real files on PyPI (output trimmed where
marked with `...`):

```console
$ breakcheck pypi werkzeug 3.1.1 3.1.2
breakcheck 0.1.0: werkzeug 3.1.1 -> werkzeug 3.1.2
  packages: werkzeug; public names: 347 -> 347; modules: 49 -> 49; files parsed: 52 + 52

BREAKING (1)
  BC030 base-class-removed: werkzeug.datastructures.Headers [werkzeug/datastructures/headers.py:20]
      `werkzeug.datastructures.Headers` no longer inherits from `collections.abc.MutableMapping` (and 5 more above it). isinstance / issubclass checks against that base become False and inherited members disappear.
      old: class Headers(collections.abc.MutableMapping)
      new: class Headers
      also reachable as: werkzeug.datastructures.headers.Headers

Summary: 1 breaking, 0 warnings, 0 additions
Semver verdict: VIOLATION. 3.1.1 -> 3.1.2 is a patch bump, but 1 breaking change was detected. Semver asks for a major bump.
$ echo $?
1
```

I then proved this one by running it (see [dynamic check](#second-check-running-the-code)):
`isinstance(Headers(), MutableMapping)` is `True` with 3.1.1 installed and
`False` with 3.1.2.

A git example, on a clone of `https://github.com/pallets/itsdangerous`:

```console
$ breakcheck git itsdangerous 2.0.1 2.1.0
breakcheck 0.1.0: 2.0.1 (8f39dd3179) -> 2.1.0 (bfafa6541a)
  packages: itsdangerous; public names: 44 -> 39; modules: 8 -> 7; files parsed: 9 + 8

BREAKING (4)
  BC002 class-removed: itsdangerous.JSONWebSignatureSerializer [src/itsdangerous/jws.py:23]
  ...
  BC001 module-removed: itsdangerous.jws
Semver verdict: VIOLATION. 2.0.1 -> 2.1.0 is a minor bump, but 4 breaking changes were detected. Semver asks for a major bump.
```

(That removal was announced and deprecated one release earlier. breakcheck
reports what changed; whether it was reasonable is a human question.)

The Markdown, SARIF and HTML reports for the werkzeug run are in
[`examples/`](examples/).

## How it works

1. **Get the two source trees.** Folders are read in place. Wheels and sdists
   are unpacked by breakcheck's own code, which refuses unsafe archives (see
   [Security](#security)). Git refs are resolved to a commit hash and exported
   with `git archive`. PyPI releases are downloaded over https and checked
   against the SHA-256 that PyPI publishes.
2. **Extract the public API of each tree.** Every `.py` file is parsed with
   `ast.parse`. For each module breakcheck records functions (parameters,
   their kinds, defaults, annotations, decorators, async or not), classes
   (bases, methods, properties, class and instance attributes, dataclass
   fields, enum members, `__slots__`), module attributes and constants,
   `__all__`, and imports. A second pass follows re-exports through
   `__init__.py` files, so `requests.Session` and `requests.sessions.Session`
   are known to be the same class, and flattens inheritance so a method
   removed from a base class is seen on its subclasses.
3. **Diff the two snapshots.** Each difference becomes a finding with a stable
   rule id, the symbol, the old and new signature, and a sentence saying why a
   caller would break.
4. **Judge the version bump.** Both version strings are parsed as PEP 440
   versions. The size of the bump (major, minor, patch) is compared with what
   the findings need.
5. **Report.** Text, JSON, Markdown, SARIF 2.1.0, or HTML.

### What counts as public

This rule decides everything, so here it is in full:

- A **module** is public unless any part of its dotted name starts with `_`,
  or is one of `tests`, `test`, `testsuite`, `conftest`, `vendor`, `vendored`,
  `extern`, `packages`, `__main__`.
- Inside a module, if `__all__` can be read statically, **`__all__` is the
  list**. Otherwise every name defined there that does not start with `_` is
  public. Names that were only imported are not public, except in
  `__init__.py`, where names imported from inside the same distribution are
  treated as deliberate re-exports. `import x as x` always counts as a
  re-export.
- Inside a public class, members are public unless they start with `_`. Of the
  double-underscore methods, only those callers actually call or rely on
  (`__init__`, `__call__`, `__enter__`, `__iter__`, ...) are compared.
- Parameters whose name starts with `_` are ignored.

This follows PEP 8's "Public and Internal Interfaces" section. It is a naming
rule, not mind reading: a helper called `utils.format_thing` is public to
breakcheck even if the authors never meant anyone to use it. Use `exclude` and
`private-modules` to teach it your project's real boundary.

### Rules

`breakcheck rules` prints the full list. In short:

| Ids | Level | Examples |
| --- | --- | --- |
| BC001-BC008 | breaking | module, class, function, attribute, method, enum member removed |
| BC010-BC023 | breaking | parameter removed / renamed / reordered / made required / made keyword-only; new required parameter; parameter inserted before existing positional ones; sync and async swapped; method and property swapped |
| BC030-BC031 | breaking | base class removed; exception no longer inherits from a base it had |
| BC101-BC150 | warning | default value changed, annotation narrowed or widened, constant value changed, newly deprecated, name possibly still served by `__getattr__`, signature changed under a new decorator |
| BC201-BC208 | minor | module, class, function, method, attribute, optional parameter added |

Warnings never fail the gate. They are changes that may matter but that static
analysis cannot call breaking with confidence.

### The semver verdict

- Any breaking finding needs a **major** bump (semver.org item 8).
- Additions need at least a **minor** bump (item 7). By default a patch
  release with additions is reported as a note, not a failure, because most
  projects do this. `--strict-additions` makes it a failure.
- **Versions below 1.0.0.** Semver item 4 says anything may change. Most
  ecosystems are stricter in practice, so the default policy is `shift`: in
  `0.y.z` the `y` acts as major and `z` as minor. `0.3.1 -> 0.4.0` may break;
  `0.3.1 -> 0.3.2` may not. `--zero-policy anything` follows the letter of
  item 4, and `--zero-policy strict` treats 0.x like 1.x.
- Pre-releases, post-releases, dev releases, epochs and local versions are
  parsed per PEP 440. Trailing zeros do not matter (`1.0 == 1.0.0`). A
  downgrade, or two identical versions with breaking changes, is reported
  plainly.
- If the major number looks like a year, the report adds a note that the
  project probably uses calendar versioning, where semver does not apply.

## The survey (real data)

Everything here was run on **24 Dec 2026** on an Apple M5 laptop (10 cores,
16 GB, macOS 26, Python 3.12.16). The library list is
[`scripts/survey_libraries.txt`](scripts/survey_libraries.txt); the script is
[`scripts/survey.py`](scripts/survey.py). Downloads stay in a scratch folder
and are not in this repository. The numbers below are in
[`examples/survey/summary.json`](examples/survey/summary.json), and every
flagged release with its findings is listed in
[`examples/survey/flagged_releases.json`](examples/survey/flagged_releases.json)
so that anyone can check a finding against the project's own changelog.

**Input.** 30 libraries: requests, urllib3, click, flask, jinja2, werkzeug,
itsdangerous, attrs, packaging, rich, httpx, httpcore, h11, pydantic (1.x
line only), starlette, anyio, typer, tenacity, cachetools, pluggy, tomlkit,
marshmallow, structlog, arrow, platformdirs, filelock, idna, more-itertools,
tqdm, pyparsing. For each: every final, non-yanked release with a pure-Python
wheel or an sdist. 2,523 files were downloaded with 0 failures; 2,499 could be
analysed. The other 24 are very old single-file releases written in Python 2
syntax, which `ast` on Python 3 cannot parse.

**Pairs.** 2,469 neighbouring pairs were compared. 148 were set aside because
at least one file on either side could not be parsed (Python 2 syntax again),
which would make removals unreliable. That leaves **2,321 pairs**.

| Kind of release | Pairs | With at least one detected breaking change |
| --- | ---: | ---: |
| 1.0+ patch (x.y.**Z**) | 860 | 80 (9.3%) |
| 1.0+ minor (x.**Y**.0) | 613 | 153 (25.0%) |
| 0.x patch (0.y.**Z**) | 470 | 106 (22.6%) |
| 0.x minor (0.**Y**.0), allowed to break under the default policy | 262 | 143 (54.6%) |
| 1.0+ major, allowed to break | 116 | 74 (63.8%) |

The first three rows (1,943 pairs) are the ones where the version number
promises compatibility; their 339 flagged pairs are the headline. 28 of the 30 libraries have at
least one (h11 and pluggy have none).

**Which rules fired** in those 339 pairs (number of pairs with at least one
finding of the rule, then total findings):

| Rule | Pairs | Findings |
| --- | ---: | ---: |
| BC019 parameter inserted before existing positional parameters | 77 | 108 |
| BC006 class attribute removed | 73 | 160 |
| BC005 method or property removed | 69 | 183 |
| BC004 module attribute removed | 65 | 130 |
| BC002 class removed | 54 | 224 |
| BC010 parameter removed | 52 | 126 |
| BC003 function removed | 41 | 114 |
| BC011 new required parameter | 41 | 74 |
| BC018 parameter renamed | 39 | 108 |
| BC001 module removed | 28 | 91 |
| BC013 parameter became keyword-only | 18 | 91 |
| BC030 base class removed | 14 | 16 |
| BC014 optional parameter became required | 10 | 15 |
| 9 other rules | 31 | 40 |

The most common single cause is the quiet one: a new optional parameter added
in the middle of a signature. Nobody thinks of it as a breaking change, but
every caller that passes the later arguments by position is now passing them
to the wrong parameter.

### Precision: is a finding real?

I tuned the rules on an early sample of 30 findings. Then I froze the code and
drew a **fresh** random sample (`random.seed(2026)`): 50 of the 339 flagged
pairs, one breaking finding from each. I checked every one by hand against the
two unpacked source trees and the project's changelog. The full table, with
the evidence for each row, is
[`examples/evaluation/precision_sample.json`](examples/evaluation/precision_sample.json).

| Verdict | Count | Meaning |
| --- | ---: | --- |
| real | 28 | The change is in the source and a caller using the name as described breaks. |
| real, but probably internal | 18 | The change is in the source, but the name looks internal by intent: an undocumented helper, a Python 2 compatibility shim, a module shipped by accident. |
| tool error | 4 | Code using the name still works. |

- **Precision counting any real change: 46 / 50 = 92%** (95% interval 81% to 97%).
- **Precision counting only clearly public names: 28 / 50 = 56%** (95% interval 42% to 69%).

Both numbers are honest and they answer different questions. The first says
the tool rarely invents a change. The second says that close to half of what
it reports is about names that the naming rule calls public but that most
users never touch. That is the main weakness of any tool that has to guess the
public boundary, and it is why `exclude` and `private-modules` exist.

The sample has 50 findings, so the intervals are wide. The 17.4% headline
counts pairs with at least one finding; it has not been corrected by these
precision figures.

**Causes of the 4 tool errors:**

| Cause | Count | Example |
| --- | ---: | --- |
| Definition moved to another module but still imported back (`from .core import *`), so the old path still works | 1 | pyparsing 3.0.2, `pyparsing.helpers.IndentedBlock` |
| A new `__all__` in `__init__.py` leaves a star-imported name out, but attribute access still works | 1 | pydantic 1.4, `pydantic.UrlHostTldError` |
| `self.x = ...` inside a class defined inside a method was credited to the outer class | 1 | filelock 3.0.8, `BaseFileLock.lock` |
| Function wrapped by a decorator that replaces it (`@click.command`), so its parameter list is not what callers call | 1 | flask 1.1.0, `flask.cli.run_command` |

A fifth cause turned up outside the sample, in the dynamic check below: a
parameter renamed in place while the old name is kept as a deprecated keyword
at the end (structlog 25.5.0, `pad_event`). breakcheck reports a reordering;
real callers keep working.

### Recall: does it find documented breaks?

Before looking at any tool output for them, I picked 41 breaking changes that
the projects themselves document in their changelogs, across 13 libraries. The
list, with a short quote and the changelog link for each, is
[`examples/evaluation/known_breaks.json`](examples/evaluation/known_breaks.json);
the result is [`recall_results.json`](examples/evaluation/recall_results.json).
One entry was dropped after I ran it and found the change was in fact
backward compatible (the structlog rename above). Of the remaining 40:

| Outcome | Count |
| --- | ---: |
| Reported as breaking | 36 (90%) |
| Reported as a warning only | 1 |
| Missed | 3 |

The first run found 34. Two misses (`attrs.Attribute.cmp` and
`Attribute.convert`) showed two real gaps: attributes declared only in
`__slots__`, and classes re-bound by hand-applied decorators
(`X = decorate(X)`). I fixed both, re-ran the whole survey, and drew the
precision sample after that. So the 90% includes two fixes prompted by this
very list; the untouched first-run figure is 34 / 40 = 85%.

The misses that remain:

- **httpx 0.23.1, `RawURL`** and **packaging 23.0, `__about__`**: both live in
  modules or names that start with an underscore, so the naming rule calls
  them private. The projects' own changelogs call the removals breaking.
- **packaging 26.1, `format_full_version`**: defined in `packaging.markers`,
  which has an `__all__` that does not list it.
- **marshmallow 4.0.0, `Schema.loads(json_data=...)`** (warning only): the
  parameter was renamed but the function also takes `**kwargs`, so breakcheck
  cannot tell statically whether the old keyword is still accepted.

All three misses are the public-name rule being stricter than the project's
real users. The list is small and hand-picked from changelogs that name
symbols clearly, which favours the kind of change a static tool is good at.
Behaviour changes ("now raises", "now returns None") are not in the list and
breakcheck cannot find them.

### Second check: running the code

breakcheck never runs the code it analyses. As a separate, offline check on
its output, [`scripts/dynamic_proof.py`](scripts/dynamic_proof.py) builds a
throwaway virtual environment per case, installs the old release, runs a
three-line caller script, installs the new release, and runs the same script
again. Cases: [`dynamic_cases.json`](examples/evaluation/dynamic_cases.json);
results: [`dynamic_results.json`](examples/evaluation/dynamic_results.json)
(24 Dec 2026, Python 3.12.16).

14 findings expected to break:

| Result | Count | Notes |
| --- | ---: | --- |
| Passes on old, fails on new | 12 | e.g. urllib3 2.6.0 `AttributeError: 'HTTPResponse' object has no attribute 'getheaders'`; more-itertools 8.7.0 `TypeError: 'bool' object is not callable` (the inserted `key` parameter); idna 3.15 `unexpected keyword argument 'label'` |
| Passes on both | 1 | structlog 25.5.0: the old keyword still works. A tool error. |
| Inconclusive | 1 | cachetools 2.1.0 does not import on Python 3.12 at all |

2 findings that hand review called false positives were run as negative
controls, and both scripts pass on old and new, as expected.

One confirmed case is worth a line: the anyio 1.2.2 wheel contains both
`anyio/abc.py` and an `anyio/abc/` package. The package wins at import time
and does not define `SocketStream`. That is a packaging accident that a static
diff of the two wheels caught.

## Performance

Measured with [`scripts/bench.py`](scripts/bench.py), single process, same
machine and date as above. It unpacks each archive safely and extracts the API
snapshot.

| Workload | Time |
| --- | --- |
| Latest release of each of the 30 libraries (771 files, 296,446 lines) | 6.3 s: **4.8 packages per second**, about 47,000 lines per second |
| One large package: Django 5.2 wheel (860 Python files, 157,797 lines, 5,466 public names) | 5.0 to 5.9 s over three runs |
| `breakcheck pypi django 5.1 5.2 --offline`, both sides, end to end | 8.1 s |
| Whole survey: 2,499 releases unpacked and extracted, 2,469 diffs, 10 worker processes | about 2 to 5 minutes wall time (about 345 s of CPU) |

These timings are noisy. The laptop was running other heavy jobs for part of
the session (load average above 30 on 10 cores), and under that load the same
30-package run took 25 to 27 s (1.2 packages per second) and the Django
comparison 35 to 39 s. The first figures are the best I observed, not a
guaranteed speed. Almost all the time is `ast.parse`, plus unpacking for
archives with many non-Python files.

## Design decisions and trade-offs

- **Static only.** Importing a package runs its code, needs its dependencies,
  and needs a matching Python. Parsing needs none of that and is safe on
  untrusted code. The price: anything built at run time (`setattr`,
  metaclasses, `__getattr__`, decorators that replace a function) is
  invisible or guessed. Where breakcheck knows it is guessing it gives a
  warning, not a breaking finding.
- **Compare by public path, not by definition.** A class that moves from
  `pkg.a` to `pkg.b` but is still exported as `pkg.Thing` is unchanged at
  `pkg.Thing` and removed at `pkg.a.Thing`. Both facts are true for callers.
- **One finding per cause.** A method removed from a base class is reported
  once, on the class that defined it, not on every subclass. A lost base class
  is one finding, not one per inherited member.
- **Breaking means "some valid caller breaks".** Renaming a parameter only
  hurts callers who pass it by keyword. breakcheck still calls it breaking,
  because it cannot see the callers. This choice raises recall and is the
  main reason some findings feel pedantic.
- **Unparsable files hide nothing silently.** If a file on either side cannot
  be parsed, its module is left out of the comparison and the report says so.
- **The 0.x default is a convention, not the spec.** It matches how people
  actually pin 0.x versions. The other two policies are one flag away.
- **A baseline file rather than inline comments.** The code being checked
  might be someone else's release, so accepted findings live in a JSON file
  keyed by a stable fingerprint of rule and symbol.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Finished; the gate passed |
| 1 | The gate failed: a semver violation (default), or any breaking change with `--fail-on breaking` |
| 2 | Usage error or bad input: unknown option, missing file, unsafe archive, bad version, network failure |
| 130 | Interrupted with Ctrl-C |

Errors are one plain sentence on stderr, never a traceback.

## Security

- No `eval`, `exec`, `pickle`, or `shell=True` anywhere. Analysed code is only
  ever parsed.
- **Archives** are unpacked member by member (never `extractall`). Absolute
  paths, `..` segments, Windows drive paths, symlinks, hard links and device
  files are refused. There are caps on archive size, member size, total
  unpacked size and member count, so a zip bomb fails fast. Only `.py` files
  and package metadata are written to disk.
- **Git** is called with an argument list. A ref is first resolved to a full
  commit hash with `git rev-parse --verify --end-of-options`, so a ref that
  looks like an option cannot be one.
- **Network** (only the `pypi` command): https only, hosts limited to
  `pypi.org` and `files.pythonhosted.org`, redirects re-checked against the
  same list, timeouts, bounded retries with backoff that honour `Retry-After`,
  response size caps, SHA-256 verification against PyPI's JSON, and an on-disk
  cache. The User-Agent is `breakcheck/<version>` and nothing else.
- **HTML reports** escape every value and carry a strict Content-Security-Policy
  (no scripts, no remote resources; the one inline style sheet is pinned by
  hash).

## Honest limitations

- **It cannot see behaviour.** A function that keeps its signature but returns
  something different, raises a new exception, or changes a default's meaning
  is not detected. Changelogs suggest this is a large share of real breaks.
- **The public boundary is a guess.** See the precision section: about 4 in 10
  findings in the sample were real changes to names that were probably never
  meant as API. And it errs the other way too: all three recall misses were
  names the rule treats as private.
- **Run-time magic.** Module `__getattr__`, metaclasses, monkey-patching,
  `globals()` tricks, C extensions, and `.pyi` stub files are not understood.
  Decorators other than a known list (`property`, `staticmethod`,
  `classmethod`, `overload`, `dataclass`, `deprecated`, ...) are assumed to
  keep the signature.
- **Known false-positive patterns** are listed in the table above and are not
  fixed in 0.1.0.
- **Types are compared as text.** `Optional[int]` versus `int | None` is
  handled; a renamed type alias is not. Annotation changes are warnings only.
- **Python 2 era code** cannot be parsed, so very old releases are skipped.
- **Additions are counted per class.** One new attribute on a base class shows
  up on each public subclass in the additions count, which can look large.
- **The survey** covers 30 libraries I chose because they are popular and
  pure Python. It says nothing about the ecosystem as a whole. Precision was
  measured on 50 findings by one person.
- **Tested on Python 3.12 locally.** CI is set up for 3.11 to 3.13 on Linux,
  macOS and Windows, but I could only run the tests on macOS before publishing.

## How it compares with other tools

Short version: the industrial tools in typed languages are more exact than
this can be, and the Python tools that import the code see more than a parser
can.

- **griffe** (Python). Its docs say it analyses packages "both statically and
  dynamically" and offer `find_breaking_changes` with twelve kinds of
  breakage. It is a mature, widely used library. Its API-checking guide does
  not give a semver verdict; breakcheck adds that, plus archive/PyPI inputs
  and SARIF. griffe handles far more of Python's dynamic corners.
- **pidiff** (Python). Installs the old and new versions from PyPI into
  virtual environments and inspects the imported modules, failing if SemVer is
  not followed. Because it imports the code it sees the real objects, at the
  cost of running untrusted code and needing a working install.
- **AexPy** (Python, research). Combines dynamic import with static type
  analysis. Its paper's abstract reports 86.9% recall on 61 known breaking
  changes and 93.5% precision on 45 packages. I read only the abstract and the
  repository, not the full paper. Its evaluation is larger and more careful
  than mine.
- **cargo-semver-checks** (Rust). Works on rustdoc JSON with a query engine,
  has many dozens of lints, and aims for no false positives. Rust's explicit
  `pub` keyword and its type system make that goal reachable; Python has
  neither. Its authors scanned the top 1,000 crates and found violations in
  about 1 in 31 releases, with more than 1 in 6 crates affected at least once.
  My percentage is not comparable with theirs: different language, a far
  smaller sample, and a looser definition of "public".
- **japicmp** and **Revapi** (Java). Compare compiled jars with full type
  information; japicmp separates binary from source compatibility. Nothing in
  breakcheck is that precise.

## Sources

Standards:

- Semantic Versioning 2.0.0: https://semver.org/
- PEP 440, version identification: https://peps.python.org/pep-0440/ and the
  living spec https://packaging.python.org/en/latest/specifications/version-specifiers/
- PEP 8, "Public and Internal Interfaces": https://peps.python.org/pep-0008/
- SARIF 2.1.0: https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html

Tools:

- griffe: https://mkdocstrings.github.io/griffe/latest/ and its guide
  https://mkdocstrings.github.io/griffe/latest/guide/users/checking/
- pidiff: https://github.com/rohanpm/pidiff
- AexPy: https://github.com/StardustDL/aexpy
- cargo-semver-checks: https://github.com/obi1kenobi/cargo-semver-checks and
  the study https://predr.ag/blog/semver-violations-are-common-better-tooling-is-the-answer/
- japicmp: https://siom79.github.io/japicmp/
- Revapi: https://revapi.org/revapi-site/main/index.html

Studies (I could open only the abstracts of these, so I cite only what the
abstracts say):

- Raemaekers, van Deursen, Visser, "Semantic versioning and impact of breaking
  changes in the Maven repository", Journal of Systems and Software, 2017.
  Over 100,000 jar files; around one third of all releases introduce at least
  one breaking change.
- Ochoa, Degueule, Falleri, Vinju, "Breaking Bad? Semantic Versioning and
  Impact of Breaking Changes in Maven Central", https://arxiv.org/abs/2110.07889.
  A later replication with a different method: 83.4% of upgrades comply with
  semantic versioning.
- Brito, Xavier, Hora, Valente, "Why and How Java Developers Break APIs",
  https://arxiv.org/abs/1801.05198

## Project layout

```
breakcheck/
  cli.py          command line: diff, git, pypi, dump, rules
  check.py        loads the two sides and runs extract -> diff -> verdict
  extract.py      ast -> public API snapshot (the biggest file)
  model.py        the snapshot data classes and their JSON form
  diff.py         snapshot vs snapshot -> findings
  rules.py        the rule catalogue (ids, names, levels, explanations)
  semver.py       the verdict
  pep440.py       version parsing and ordering
  sources.py      finds the package inside a folder / wheel / sdist layout
  archive.py      safe unpacking of wheels and sdists
  gitsrc.py       git refs -> exported tree
  pypi.py         PyPI client: allowlist, retries, hashes, cache
  config.py       [tool.breakcheck], baseline file, atomic writes
  reports/        text, json, markdown, sarif, html
scripts/          survey, recall, dynamic proof, benchmark (evaluation only)
examples/         real reports and the evaluation data
tests/            333 tests; none touch the network
docs/WALKTHROUGH.md   file-by-file tour and interview questions
```

## Running the tests

```console
$ python -m venv .venv
$ .venv/bin/pip install -e ".[dev]"
$ .venv/bin/pytest -q
$ .venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The tests build small packages, wheels, sdists and git repositories in
temporary folders. The PyPI client is tested against a fake opener and one
real, trimmed PyPI response saved in `tests/fixtures/`. Hand-written fixture
packages are synthetic and labelled as such.

To reproduce the survey (about 720 MB of downloads into a scratch folder):

```console
$ python scripts/survey.py --work /tmp/bc-survey
$ python scripts/summarize.py /tmp/bc-survey/survey.json examples/survey
$ python scripts/recall.py --work /tmp/bc-survey
```

## Licence

MIT. See [LICENSE](LICENSE).
