"""Exception types that the command line turns into one plain-English line."""

from __future__ import annotations


class BreakcheckError(Exception):
    """An expected failure: bad input, unsafe archive, network problem."""


class UsageError(BreakcheckError):
    """The user asked for something that cannot work (exit code 2)."""


class UnsafeArchiveError(BreakcheckError):
    """An archive contains something that looks like an attack, or is too big."""


class NetworkError(BreakcheckError):
    """A download failed for good, or was not allowed."""
