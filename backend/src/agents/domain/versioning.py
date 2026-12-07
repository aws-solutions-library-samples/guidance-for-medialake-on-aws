"""Ordering of agent and skill version labels.

Versions are stored as strings. Versions published through the registry are integers
(``"1"``, ``"2"``), but versions hydrated from a template package carry the package's
semver (``"1.0.0"``): the starter skill pack does this on every fresh install. Sorting
with ``int(version)`` raised ``ValueError`` on those, which the API runtime answered as
a 400 for the whole version list.

This key orders both shapes numerically and never raises. A label with no leading
number sorts below every numbered one, so it lands last in a newest-first list.
"""

from __future__ import annotations

import re

_NUMERIC_PREFIX = re.compile(r"^(\d+(?:\.\d+)*)(.*)$")


def version_sort_key(version: str) -> tuple[int, tuple[int, ...], int, str]:
    """Sort key for a version label: numeric parts compared as numbers.

    ``"10"`` sorts above ``"9"`` and ``"1.10.0"`` above ``"1.2.0"``. A pre-release or
    build suffix (``"1.0.0-beta"``) sorts below the same release without one.
    """
    match = _NUMERIC_PREFIX.match(version or "")
    if match is None:
        return (0, (), 0, version or "")
    numbers = tuple(int(part) for part in match.group(1).split("."))
    suffix = match.group(2)
    return (1, numbers, 0 if suffix else 1, suffix)
