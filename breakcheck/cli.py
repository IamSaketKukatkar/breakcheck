"""Command line for breakcheck.

Exit codes: 0 = no gate failed, 1 = the ``--fail-on`` gate failed,
2 = usage or input error, 130 = interrupted with Ctrl-C.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import tempfile
from pathlib import Path

from . import __version__
from .archive import Limits
from .check import CheckResult, Options, compare, load_snapshot, snapshot_from_dir
from .config import FAIL_ON, Config, atomic_write, load_baseline, load_config, normalise_rules, write_baseline
from .errors import BreakcheckError, UsageError
from .gitsrc import export_commit, resolve_commit
from .pypi import PyPIClient
from .reports import RENDERERS
from .rules import RULES
from .semver import VIOLATION, ZERO_POLICIES
from .sources import version_from_ref

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message)


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not (0 < value <= 3600):
        raise argparse.ArgumentTypeError("must be greater than 0 and at most 3600")
    return value


def _megabytes(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if not (1 <= value <= 4096):
        raise argparse.ArgumentTypeError("must be between 1 and 4096 (megabytes)")
    return value


def _retries(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if not (0 <= value <= 10):
        raise argparse.ArgumentTypeError("must be between 0 and 10")
    return value


def _add_common(p: argparse.ArgumentParser) -> None:
    out = p.add_argument_group("output")
    out.add_argument(
        "--format", choices=sorted(RENDERERS), default="text", help="main report format (default: text)"
    )
    out.add_argument("--json", action="store_true", help="shortcut for --format json")
    out.add_argument(
        "--out", metavar="FILE", help="write the main report to FILE instead of the screen ('-' = screen)"
    )
    out.add_argument("--markdown", metavar="FILE", help="also write a Markdown report ('-' = screen)")
    out.add_argument("--sarif", metavar="FILE", help="also write a SARIF 2.1.0 report")
    out.add_argument("--html", metavar="FILE", help="also write a self-contained HTML report")
    out.add_argument("--show-additions", action="store_true", help="list additions too, not only count them")
    gate = p.add_argument_group("gate and rules")
    gate.add_argument(
        "--fail-on",
        choices=FAIL_ON,
        help="exit 1 on: any breaking change / a semver violation (default) / never",
    )
    gate.add_argument(
        "--zero-policy", choices=ZERO_POLICIES, help="how to judge versions below 1.0.0 (default: shift)"
    )
    gate.add_argument(
        "--strict-additions", action="store_true", help="count new API in a patch release as a violation"
    )
    gate.add_argument(
        "--ignore-rule", action="append", default=[], metavar="RULE", help="rule id or slug to ignore"
    )
    gate.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="symbol glob to ignore")
    gate.add_argument(
        "--private-module",
        action="append",
        default=[],
        metavar="GLOB",
        help="module glob to treat as private",
    )
    gate.add_argument("--baseline", metavar="FILE", help="JSON file of accepted findings")
    gate.add_argument(
        "--write-baseline", metavar="FILE", help="write current findings as a baseline and exit 0"
    )
    gate.add_argument("--config", metavar="FILE", help="pyproject.toml to read [tool.breakcheck] from")
    gate.add_argument("--no-config", action="store_true", help="do not read ./pyproject.toml")
    src = p.add_argument_group("input")
    src.add_argument(
        "--package", action="append", metavar="NAME", help="top-level import name to analyse (repeatable)"
    )
    src.add_argument("--old-version", metavar="V", help="version of the old side (if it cannot be detected)")
    src.add_argument("--new-version", metavar="V", help="version of the new side")
    src.add_argument(
        "--max-archive-mb", type=_megabytes, default=256, metavar="N", help="largest archive accepted"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="breakcheck",
        description="Find backward-incompatible public API changes between two versions of a Python "
        "library, and check the version bump against semantic versioning. Source is parsed, never run.",
    )
    parser.add_argument("--version", action="version", version=f"breakcheck {__version__}")
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)

    p = sub.add_parser("diff", help="compare two folders, wheels, sdists or saved snapshots")
    p.add_argument("old", help="old version: folder, .whl, .tar.gz/.zip, .py file or snapshot .json")
    p.add_argument("new", help="new version")
    _add_common(p)

    p = sub.add_parser("git", help="compare two commits, tags or branches of a local repository")
    p.add_argument("repo", help="path to a local git repository")
    p.add_argument("old_ref")
    p.add_argument("new_ref")
    _add_common(p)

    p = sub.add_parser("pypi", help="download two releases from PyPI and compare them")
    p.add_argument("name", help="project name on PyPI")
    p.add_argument("old_version_arg", metavar="old")
    p.add_argument("new_version_arg", metavar="new")
    p.add_argument("--cache-dir", metavar="DIR", help="where downloads are cached")
    p.add_argument("--timeout", type=_positive_float, default=30.0, metavar="SECONDS")
    p.add_argument("--retries", type=_retries, default=3, metavar="N")
    p.add_argument("--offline", action="store_true", help="use only the cache; never touch the network")
    _add_common(p)

    p = sub.add_parser("dump", help="print the public API snapshot of one version as JSON")
    p.add_argument("path", help="folder, .whl, .tar.gz/.zip or .py file")
    p.add_argument("--package", action="append", metavar="NAME")
    p.add_argument("--private-module", action="append", default=[], metavar="GLOB")
    p.add_argument("--set-version", metavar="V", help="version to record in the snapshot")
    p.add_argument("--out", metavar="FILE", help="write to FILE ('-' = screen)")
    p.add_argument("--max-archive-mb", type=_megabytes, default=256, metavar="N")
    p.add_argument("--no-config", action="store_true")
    p.add_argument("--config", metavar="FILE")

    p = sub.add_parser("rules", help="list every rule with its id, level and meaning")
    p.add_argument("--json", action="store_true")
    return parser


def _write(target: str | None, text: str) -> None:
    if target is None or target == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
    else:
        atomic_write(Path(target), text)


def _limits(megabytes: int) -> Limits:
    return Limits(max_archive_bytes=megabytes * 1024 * 1024)


def _settings(args: argparse.Namespace) -> tuple[Options, Config]:
    cfg = Config() if args.no_config else load_config(Path(args.config) if args.config else None)
    options = Options(
        packages=args.package,
        private_modules=tuple([*cfg.private_modules, *args.private_module]),
        limits=_limits(args.max_archive_mb),
    )
    if hasattr(args, "exclude"):
        options.exclude = [*cfg.exclude, *args.exclude]
        options.ignore_rules = [*cfg.ignore_rules, *normalise_rules(args.ignore_rule, "--ignore-rule")]
        options.zero_policy = args.zero_policy or cfg.zero_policy or "shift"
        options.strict_additions = args.strict_additions
        baseline = args.baseline or cfg.baseline
        if baseline and not (args.write_baseline and not Path(baseline).exists()):
            options.baseline = load_baseline(Path(baseline))
    return options, cfg


def _finish(args: argparse.Namespace, cfg: Config, result: CheckResult) -> int:
    if args.write_baseline:
        count = write_baseline(Path(args.write_baseline), result.findings)
        print(f"breakcheck: wrote {count} accepted finding(s) to {args.write_baseline}", file=sys.stderr)
        return EXIT_OK
    main_format = "json" if args.json else args.format
    extra = {"markdown": args.markdown, "sarif": args.sarif, "html": args.html}
    to_screen = [name for name, target in extra.items() if target == "-"]
    if len(to_screen) > 1:
        raise UsageError("only one report can go to the screen; give the others a file name")
    for name, target in extra.items():
        if target:
            _write(target, RENDERERS[name](result, args.show_additions or name == "html"))
    if not to_screen or args.out not in (None, "-"):
        _write(
            args.out, RENDERERS[main_format](result, args.show_additions or main_format in ("json", "html"))
        )
    fail_on = args.fail_on or cfg.fail_on or "semver-violation"
    failed = (fail_on == "breaking" and result.counts["breaking"] > 0) or (
        fail_on == "semver-violation" and result.verdict.status == VIOLATION
    )
    return EXIT_FAILED if failed else EXIT_OK


def _cmd_diff(args: argparse.Namespace) -> int:
    options, cfg = _settings(args)
    old = load_snapshot(args.old, args.old_version, options)
    new = load_snapshot(args.new, args.new_version, options)
    return _finish(args, cfg, compare(old, new, args.old, args.new, options))


def _cmd_git(args: argparse.Namespace) -> int:
    options, cfg = _settings(args)
    repo = Path(args.repo)
    old_sha = resolve_commit(repo, args.old_ref)
    new_sha = resolve_commit(repo, args.new_ref)
    with tempfile.TemporaryDirectory(prefix="breakcheck-git-") as tmp:
        snaps = []
        for side, sha, ref, given in (
            ("old", old_sha, args.old_ref, args.old_version),
            ("new", new_sha, args.new_ref, args.new_version),
        ):
            dest = Path(tmp) / side
            export_commit(repo, sha, dest, options.limits)
            snaps.append(snapshot_from_dir(dest, given or version_from_ref(ref), options))
    old_label = f"{args.old_ref} ({old_sha[:10]})"
    new_label = f"{args.new_ref} ({new_sha[:10]})"
    return _finish(args, cfg, compare(snaps[0], snaps[1], old_label, new_label, options))


def _cmd_pypi(args: argparse.Namespace) -> int:
    options, cfg = _settings(args)
    client = PyPIClient(
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        timeout=args.timeout,
        retries=args.retries,
        offline=args.offline,
        max_file_bytes=options.limits.max_archive_bytes,
    )
    snaps = []
    for version in (args.old_version_arg, args.new_version_arg):
        archive = client.fetch_release(args.name, version)
        snap = load_snapshot(str(archive), version, options)
        snaps.append(snap)
    old_label = f"{args.name} {args.old_version_arg}"
    new_label = f"{args.name} {args.new_version_arg}"
    return _finish(args, cfg, compare(snaps[0], snaps[1], old_label, new_label, options))


def _cmd_dump(args: argparse.Namespace) -> int:
    options, _ = _settings(args)
    snap = load_snapshot(args.path, args.set_version, options)
    _write(args.out, json.dumps(snap.to_dict(), indent=1, ensure_ascii=False) + "\n")
    return EXIT_OK


def _cmd_rules(args: argparse.Namespace) -> int:
    if args.json:
        data = [
            {"id": r.id, "slug": r.slug, "level": r.level, "title": r.title, "why": r.why}
            for r in RULES.values()
        ]
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return EXIT_OK
    for rule in RULES.values():
        print(f"{rule.id}  {rule.level:<8}  {rule.slug:<34} {rule.title}")
    return EXIT_OK


_COMMANDS = {"diff": _cmd_diff, "git": _cmd_git, "pypi": _cmd_pypi, "dump": _cmd_dump, "rules": _cmd_rules}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if not args.command:
            parser.print_help(sys.stderr)
            return EXIT_USAGE
        return _COMMANDS[args.command](args)
    except UsageError as exc:
        print(f"breakcheck: error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except BreakcheckError as exc:
        print(f"breakcheck: error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except BrokenPipeError:
        return EXIT_OK
    except KeyboardInterrupt:
        print("breakcheck: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
