# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-24

First release.

### Added

- Static extraction of a library's public API with `ast`: modules, classes,
  functions, methods, parameters (kinds and defaults), annotations, bases,
  class / instance / module attributes, constants, `__all__`, re-exports
  through `__init__.py`, `property` / `staticmethod` / `classmethod` /
  `overload` / dataclass fields / `deprecated`, enum members, `__slots__`,
  and the exception hierarchy.
- Diff with stable rule ids: 22 breaking rules (BC001-BC031), 12 warning rules
  (BC101-BC150) and 8 addition rules (BC201-BC208).
- Semver verdict with PEP 440 parsing and three policies for 0.x versions.
- Inputs: folders, wheels, sdists, single files, saved snapshots
  (`breakcheck diff`), git refs (`breakcheck git`), PyPI releases
  (`breakcheck pypi`).
- Outputs: text, JSON, Markdown, SARIF 2.1.0, self-contained HTML.
- `--fail-on`, baseline file, and `[tool.breakcheck]` in `pyproject.toml`.
- Safe archive unpacking, an allowlisted and hash-verifying PyPI client with
  an on-disk cache, and git access without a shell.
- Evaluation scripts and data: a survey of 30 PyPI libraries, a hand-checked
  precision sample, a recall list of documented breaking changes, and a
  dynamic check in throwaway virtual environments.

### Known limitations

- See "Honest limitations" in the README. The four false-positive patterns
  found in the precision sample are documented and not yet fixed.
