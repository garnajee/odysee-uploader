"""Consistent console output for the command-line scripts.

Progress messages and warnings go to ``stderr`` so that ``--json`` can produce
a clean object on ``stdout``.
"""

from __future__ import annotations

import sys


def info(message: str = "") -> None:
    """Write an informational line to ``stderr``."""
    print(message, file=sys.stderr)


def warn(message: str) -> None:
    """Write a prefixed warning, following the Unix tools convention."""
    print("  ! %s" % message, file=sys.stderr)


def field(label: str, value: object, width: int = 11) -> None:
    """Print an aligned ``Label: value`` field on ``stderr``."""
    print("  %-*s: %s" % (width, label, value), file=sys.stderr)


__all__ = ["field", "info", "warn"]
