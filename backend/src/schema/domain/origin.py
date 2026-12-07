"""Origin and type-key validation.

The fully-qualified type key is {origin}.{name}. Origin values are:
- "system" for system-defined types
- A tenant ID for tenant-defined types (kebab-case identifier)

Name must be kebab-case (lowercase letters, digits, hyphens; starts with a
letter). The origin segment follows the same pattern. The dot separator is
forbidden within either component.

Invalid origin/type-key format raises SCHEMA-025.

"""

from __future__ import annotations

import re

from domain.errors import InvalidOriginTypeKeyError

__all__ = [
    "validate_type_key",
    "validate_origin",
    "validate_name",
    "format_type_key",
]

# Kebab-case: starts with a lowercase letter, followed by lowercase letters,
# digits, or hyphens. No dots, no uppercase.
_KEBAB_PATTERN = re.compile(r"^[a-z][a-z0-9-]*$")


def validate_origin(origin: str) -> None:
    """Validate an origin segment (kebab-case, no dots).

    Raises InvalidOriginTypeKeyError (SCHEMA-025) on invalid format.
    """
    if not origin:
        raise InvalidOriginTypeKeyError("Origin cannot be empty")
    if not _KEBAB_PATTERN.match(origin):
        raise InvalidOriginTypeKeyError(
            f"Invalid origin '{origin}': must be kebab-case "
            "(lowercase letters, digits, hyphens; starts with a letter)"
        )


def validate_name(name: str) -> None:
    """Validate a type-key name segment (kebab-case, no dots).

    Raises InvalidOriginTypeKeyError (SCHEMA-025) on invalid format.
    """
    if not name:
        raise InvalidOriginTypeKeyError("Name cannot be empty")
    if not _KEBAB_PATTERN.match(name):
        raise InvalidOriginTypeKeyError(
            f"Invalid name '{name}': must be kebab-case "
            "(lowercase letters, digits, hyphens; starts with a letter)"
        )


def validate_type_key(type_key: str) -> tuple[str, str]:
    """Validate and parse a type key '{origin}.{name}'.

    Returns (origin, name) tuple.
    Raises InvalidOriginTypeKeyError (SCHEMA-025) on invalid format.
    """
    if "." not in type_key:
        raise InvalidOriginTypeKeyError(
            f"Invalid type key '{type_key}': must be in format '{{origin}}.{{name}}'"
        )

    # Split on first dot only — name cannot contain dots either,
    # but we validate that explicitly below.
    parts = type_key.split(".")
    if len(parts) != 2:
        raise InvalidOriginTypeKeyError(
            f"Invalid type key '{type_key}': must contain exactly one dot separator"
        )

    origin, name = parts[0], parts[1]

    validate_origin(origin)
    validate_name(name)

    return origin, name


def format_type_key(origin: str, name: str) -> str:
    """Format a type key from origin and name.

    Validates both components before formatting.
    """
    validate_origin(origin)
    validate_name(name)
    return f"{origin}.{name}"
