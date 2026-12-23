"""Version parsing and the padded major used in DynamoDB sort keys.

Pure Python — no AWS imports. Provides:
- Version: parse/compare MAJOR.MINOR.PATCH strings
- padded_major: zero-pads a major for lexical-equals-numeric sort in key patterns

Breaking-change detection, ``bump`` and the padded full SemVer belonged to the
legacy schema model and were deleted with it:
a breaking change is a new major, not a computed flag.

"""

from __future__ import annotations

import re
from dataclasses import dataclass

from domain.errors import SchemaValidationError

__all__ = [
    "Version",
    "padded_major",
    "padded_version",
]


_CORE_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)\s*$")
_PAD_WIDTH = 5


@dataclass(frozen=True, order=True)
class Version:
    """An immutable, comparable semantic version (MAJOR.MINOR.PATCH)."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> Version:
        """Parse a strict MAJOR.MINOR.PATCH string.

        Raises SchemaValidationError for invalid format.
        """
        match = _CORE_RE.match(text)
        if not match:
            raise SchemaValidationError(
                f"Invalid semantic version: {text!r}",
                error_code="SCHEMA_VALIDATION_ERROR",
            )
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def padded_version(major: int, minor: int, patch: int) -> str:
    """Zero-pad all three parts so lexical order of a key equals version order.

    (1, 2, 0) -> "00001.00002.00000"
    """
    return f"{major:0{_PAD_WIDTH}d}.{minor:0{_PAD_WIDTH}d}.{patch:0{_PAD_WIDTH}d}"


def padded_major(major: int) -> str:
    """Zero-pad the MAJOR component for key patterns.

    1 → "00001"
    """
    return f"{major:0{_PAD_WIDTH}d}"
