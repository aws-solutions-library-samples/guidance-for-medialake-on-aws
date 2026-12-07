"""Deriving an integration's technical ``name`` from its friendly display name.

WHY THE NAME IS DERIVED AND NOT TYPED

An integration carries two labels: ``display_name``, what people read, and ``name``,
the stable key the service resolves credentials by (``GSI2``, ``resolve_by_name``).
Asking an administrator for both made the create form look like it wanted an
identifier, and most people typed the same words twice. The UI now collects only the
friendly name; this module turns it into the key, and the service keeps appending a
numeric suffix until the key is free within the tenant.

The slug grammar matches the one ``sfn_slug`` uses for registration ids — lowercase,
runs of anything non-alphanumeric collapsed to one hyphen, no leading or trailing
hyphen — so a derived name reads the same as any other platform slug. API callers
that already send an explicit ``name`` are unaffected: derivation only runs when the
field is absent or blank.

"""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = [
    "MAX_NAME_LENGTH",
    "derive_integration_name",
    "slugify_display_name",
]

#: Matches ``Integration.name``'s ``max_length``.
MAX_NAME_LENGTH = 100

#: Fallback when a display name has no slug-able characters (``"★★★"``).
_FALLBACK_SLUG = "integration"

#: Any run of characters that cannot appear in a slug becomes a single hyphen.
_NON_SLUG = re.compile(r"[^a-z0-9]+")


def slugify_display_name(display_name: str) -> str:
    """Lowercase ``display_name`` into a hyphenated slug no longer than the name limit.

    Never returns an empty string: a display name with nothing slug-able falls back
    to ``"integration"`` so the uniqueness loop still has something to suffix.
    """
    slug = _NON_SLUG.sub("-", display_name.strip().lower()).strip("-")
    if not slug:
        slug = _FALLBACK_SLUG
    return slug[:MAX_NAME_LENGTH].rstrip("-") or _FALLBACK_SLUG


def derive_integration_name(display_name: str, is_taken: Callable[[str], bool]) -> str:
    """Return a tenant-unique ``name`` for ``display_name``.

    ``is_taken`` answers whether a candidate already exists for the tenant. The first
    candidate is the bare slug; collisions get ``-2``, ``-3``, … appended, with the
    base trimmed so the result stays within :data:`MAX_NAME_LENGTH`.
    """
    base = slugify_display_name(display_name)
    if not is_taken(base):
        return base

    counter = 2
    while True:
        suffix = f"-{counter}"
        candidate = f"{base[: MAX_NAME_LENGTH - len(suffix)].rstrip('-')}{suffix}"
        if not is_taken(candidate):
            return candidate
        counter += 1
