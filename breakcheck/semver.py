"""Decide whether a version bump is big enough for the changes that were found.

Semantic Versioning 2.0.0 (https://semver.org): a backward-incompatible change
needs a new MAJOR version (item 8); new backward-compatible functionality
needs at least a new MINOR version (item 7); PATCH is for fixes only (item 6).

Versions below 1.0.0 are special. Item 4 says "anything MAY change at any
time" for 0.y.z. Three policies are offered:

* ``shift`` (default): the convention most tools follow for 0.y.z (for
  example Cargo's caret rule): the second number plays the role of MAJOR and
  the third plays MINOR. So 0.3.1 -> 0.4.0 may break, 0.3.1 -> 0.3.2 may not.
* ``anything``: the letter of item 4. Nothing is ever a violation below 1.0.0.
* ``strict``: treat 0.y.z exactly like 1.y.z.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .pep440 import InvalidVersion, Version, classify_bump

ZERO_POLICIES = ("shift", "anything", "strict")

OK = "ok"
VIOLATION = "violation"
UNKNOWN = "unknown"


@dataclass
class Verdict:
    status: str  # ok | violation | unknown
    bump: str  # major | minor | patch | epoch | same-release | same | downgrade | unknown
    required: str  # the smallest bump semver asks for: major | minor | patch
    reason: str
    old_version: str | None = None
    new_version: str | None = None
    notes: list[str] | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def required_bump(breaking: int, additions: int) -> str:
    if breaking:
        return "major"
    return "minor" if additions else "patch"


def judge(
    old_version: str | None,
    new_version: str | None,
    breaking: int,
    additions: int,
    zero_policy: str = "shift",
    strict_additions: bool = False,
) -> Verdict:
    """Compare the bump that happened with the bump the changes need."""
    if zero_policy not in ZERO_POLICIES:
        raise ValueError(f"unknown zero policy: {zero_policy}")
    required = required_bump(breaking, additions)
    notes: list[str] = []
    if not old_version or not new_version:
        which = "old" if not old_version else "new"
        return Verdict(
            UNKNOWN,
            "unknown",
            required,
            f"The {which} version is not known, so the bump cannot be judged. "
            f"The changes found need a {required} bump.",
            old_version,
            new_version,
        )
    try:
        old, new = Version.parse(old_version), Version.parse(new_version)
    except InvalidVersion as exc:
        return Verdict(
            UNKNOWN, "unknown", required, f"{exc}; the bump cannot be judged.", old_version, new_version
        )
    bump = classify_bump(old, new)
    base = {"old_version": str(old), "new_version": str(new)}
    if bump in ("same", "downgrade"):
        text = "the same version" if bump == "same" else "an older version"
        return Verdict(
            UNKNOWN, bump, required, f"{new} is {text} compared with {old}; nothing to judge.", **base
        )
    if new.part(0) >= 1990:
        notes.append("The version looks like a date (calendar versioning); semver rules may not apply.")
    plural = "change" if breaking == 1 else "changes"

    # Translate the bump into what it is allowed to contain.
    allows_breaking = bump in ("major", "epoch")
    allows_additions = bump in ("major", "epoch", "minor")
    if bump == "same-release" and old.is_prerelease:
        allows_breaking = allows_additions = True
        notes.append(f"{old} is a pre-release, which semver treats as unstable.")
    if new.part(0) == 0 and bump not in ("epoch",):
        if zero_policy == "anything":
            allows_breaking = allows_additions = True
            notes.append("Below 1.0.0 the 'anything' policy allows any change (semver item 4).")
        elif zero_policy == "shift":
            allows_breaking = allows_breaking or bump == "minor"
            allows_additions = True
            notes.append("Below 1.0.0 the 'shift' policy reads 0.MINOR as the breaking number.")

    if breaking and not allows_breaking:
        return Verdict(
            VIOLATION,
            bump,
            required,
            f"{old} -> {new} is a {bump} bump, but {breaking} breaking {plural} "
            f"{'was' if breaking == 1 else 'were'} detected. Semver asks for a major bump.",
            notes=notes,
            **base,
        )
    if additions and not allows_additions:
        text = (
            f"{old} -> {new} is a {bump} bump with {additions} addition(s) to the public API. "
            "Semver asks for a minor bump for new functionality."
        )
        if strict_additions:
            return Verdict(VIOLATION, bump, required, text, notes=notes, **base)
        notes.append(text + " Not counted as a violation (use --strict-additions to count it).")
    if breaking:
        reason = (
            f"{old} -> {new} is a {bump} bump, which may contain the {breaking} breaking {plural} detected."
        )
    else:
        reason = f"{old} -> {new} is a {bump} bump and no breaking change was detected."
    return Verdict(OK, bump, required, reason, notes=notes, **base)
