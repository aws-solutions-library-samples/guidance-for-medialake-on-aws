"""Prompt name and slug helpers — pure Python, no AWS imports.

Identity is the ULID ``prompt_id`` (``domain/ulid.py``). The **slug** is the
prompt's stable, human-readable *reference*: unique per tenant, resolvable
wherever a prompt id is (``GET /prompts/{ref}``, ``POST /prompts/{ref}/compile``),
and frozen once the prompt has a published version — so a workflow body can bind
``product-shot-description`` and read as what it means, and a rename after
publish cannot break that binding. Before first publish nothing can be bound to
the prompt (there is no alias to compile), so a rename still re-derives the slug.

The **name** remains a display concern with its own case-insensitive uniqueness
marker; two names that differ only in punctuation ("Foo Bar" / "Foo-Bar") are
distinct names that would collide as slugs, which is why a derived slug is
disambiguated rather than assumed unique.

"""

from __future__ import annotations

import re
from collections.abc import Callable

_MAX_SLUG_LEN = 60
_WHITESPACE = re.compile(r"\s+")

#: An authored slug. Lowercase, digits and single hyphens, no leading/trailing
#: hyphen, ≤ 60 chars. Deliberately disjoint from a ULID (26 chars, Crockford
#: base32, UPPERCASE) so a reference can be read as one or the other by eye —
#: though resolution never relies on that and always tries the id first.
SLUG_PATTERN = re.compile(r"^[a-z0-9](?:-?[a-z0-9]){0,59}$")

#: Disambiguation is bounded so a pathological tenant cannot turn one create into
#: an unbounded probe of the table.
_MAX_SLUG_ATTEMPTS = 50


def slugify(name: str, *, max_length: int = _MAX_SLUG_LEN) -> str:
    """Derive a slug from a human name.

    The *base* form only: callers that need a tenant-unique slug pass the result
    through :func:`disambiguate_slug`, and callers accepting an authored slug check
    it with :func:`is_valid_slug`.
    """
    out: list[str] = []
    previous_dash = False
    for char in name.strip().lower():
        if char.isalnum() and char.isascii():
            out.append(char)
            previous_dash = False
        elif not previous_dash and out:
            out.append("-")
            previous_dash = True
    slug = "".join(out).strip("-")[:max_length].strip("-")
    return slug or "prompt"


def normalize_name(name: str) -> str:
    """Normalize a name for the per-tenant uniqueness marker.

    Lowercases and collapses internal whitespace so that case- and
    spacing-variant names collide rather than creating confusable duplicates.
    """
    return _WHITESPACE.sub(" ", name.strip().lower())


def is_valid_slug(slug: str) -> bool:
    """Whether ``slug`` is an acceptable authored slug (see :data:`SLUG_PATTERN`)."""
    return bool(SLUG_PATTERN.match(slug))


def disambiguate_slug(base: str, taken: Callable[[str], bool]) -> str:
    """The first of ``base``, ``base-2``, ``base-3``, … that ``taken`` reports free.

    The suffix replaces the tail of an over-long base rather than extending it, so
    the result still satisfies the length bound. Raises ``ValueError`` when the
    bounded search finds nothing, which at fifty near-identical names in one tenant
    is a fact worth surfacing rather than silently continuing.
    """
    if not taken(base):
        return base
    for n in range(2, _MAX_SLUG_ATTEMPTS + 1):
        suffix = f"-{n}"
        candidate = f"{base[: _MAX_SLUG_LEN - len(suffix)].rstrip('-')}{suffix}"
        if not taken(candidate):
            return candidate
    raise ValueError(f"could not find a free slug for '{base}' within {_MAX_SLUG_ATTEMPTS} tries")
