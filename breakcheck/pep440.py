"""PEP 440 version parsing and "what kind of bump is this?".

The grammar follows Appendix B of PEP 440 (the regular expression used by the
``packaging`` project), written out again here because breakcheck has no
runtime dependencies. Supported: epoch (``1!2.0``), any number of release
numbers, pre-releases (``a``, ``b``, ``rc`` and their long spellings),
post-releases (``.post1``, ``-1``), dev releases and local labels (``+abc.1``).

Ordering follows the PEP: for one release number the order is
``.devN < aN < bN < rcN < (final) < .postN``, and trailing zeros do not matter
(``1.0 == 1.0.0``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering

_VERSION_RE = re.compile(
    r"""
    ^\s*v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?P<pre_l>alpha|beta|preview|pre|a|b|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?P<post>(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?
    (?P<dev>[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?
    \s*$
    """,
    re.VERBOSE | re.IGNORECASE,
)

_PRE_NAMES = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}
_PRE_ORDER = {"a": 0, "b": 1, "rc": 2}
MAX_VERSION_LENGTH = 200
_INF = float("inf")


class InvalidVersion(ValueError):
    """Raised when a string is not a PEP 440 version."""


@total_ordering
@dataclass(frozen=True)
class Version:
    epoch: int
    release: tuple[int, ...]
    pre: tuple[str, int] | None
    post: int | None
    dev: int | None
    local: str | None
    text: str = field(compare=False, default="")

    @classmethod
    def parse(cls, text: str) -> Version:
        if not isinstance(text, str) or len(text) > MAX_VERSION_LENGTH:
            raise InvalidVersion("not a valid version: too long or not text")
        m = _VERSION_RE.match(text)
        if not m:
            raise InvalidVersion(f"not a valid PEP 440 version: {text!r}")
        pre = None
        if m.group("pre_l"):
            pre = (_PRE_NAMES[m.group("pre_l").lower()], int(m.group("pre_n") or 0))
        post = None
        if m.group("post_n1") is not None:
            post = int(m.group("post_n1"))
        elif m.group("post_l"):
            post = int(m.group("post_n2") or 0)
        dev = int(m.group("dev_n") or 0) if m.group("dev_l") else None
        local = m.group("local")
        if local:
            local = re.sub(r"[-_.]", ".", local.lower())
        return cls(
            epoch=int(m.group("epoch") or 0),
            release=tuple(int(p) for p in m.group("release").split(".")),
            pre=pre,
            post=post,
            dev=dev,
            local=local,
            text=text.strip(),
        )

    # -- ordering ---------------------------------------------------------
    def _trimmed(self) -> tuple[int, ...]:
        rel = list(self.release)
        while len(rel) > 1 and rel[-1] == 0:
            rel.pop()
        return tuple(rel)

    def _key(self) -> tuple:
        # Same trick as the ``packaging`` project: turn "missing" parts into
        # plus or minus infinity so that plain tuple comparison gives PEP 440 order.
        if self.pre is None and self.post is None and self.dev is not None:
            pre: tuple = (-_INF, 0)  # 1.0.dev1 sorts before 1.0a1
        elif self.pre is None:
            pre = (_INF, 0)  # a final release sorts after its pre-releases
        else:
            pre = (_PRE_ORDER[self.pre[0]], self.pre[1])
        post = -_INF if self.post is None else self.post
        dev = _INF if self.dev is None else self.dev
        if self.local is None:
            local: tuple = ()
        else:
            local = tuple((1, int(p), "") if p.isdigit() else (0, 0, p) for p in self.local.split("."))
        return (self.epoch, self._trimmed(), pre, post, dev, local)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    # -- helpers ----------------------------------------------------------
    @property
    def is_prerelease(self) -> bool:
        return self.pre is not None or self.dev is not None

    @property
    def is_final(self) -> bool:
        return self.pre is None and self.dev is None and self.post is None

    def part(self, index: int) -> int:
        """Release number at ``index`` (0 = major), with missing parts read as 0."""
        return self.release[index] if index < len(self.release) else 0

    def __str__(self) -> str:
        out = f"{self.epoch}!" if self.epoch else ""
        out += ".".join(str(n) for n in self.release)
        if self.pre:
            out += f"{self.pre[0]}{self.pre[1]}"
        if self.post is not None:
            out += f".post{self.post}"
        if self.dev is not None:
            out += f".dev{self.dev}"
        if self.local:
            out += f"+{self.local}"
        return out


def classify_bump(old: Version, new: Version) -> str:
    """Name the kind of step from ``old`` to ``new``.

    Returns one of ``epoch``, ``major``, ``minor``, ``patch`` (any change after
    the second release number), ``same-release`` (only pre/post/dev/local parts
    differ, for example ``1.0rc1 -> 1.0``), ``same`` or ``downgrade``.
    """
    if new == old:
        return "same"
    if new < old:
        return "downgrade"
    if new.epoch != old.epoch:
        return "epoch"
    if new.part(0) != old.part(0):
        return "major"
    if new.part(1) != old.part(1):
        return "minor"
    width = max(len(new.release), len(old.release))
    if any(new.part(i) != old.part(i) for i in range(2, width)):
        return "patch"
    return "same-release"
