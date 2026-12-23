"""What a block applies to: the validation of ``appliesTo`` by scope.

``applies_to`` is a block setting, changed in place and outside the version. It decides which
blocks a media type, an entity type or a file purpose shows, and it blocks no write: a write
to a block is never refused because of what the block applies to.

| Scope                     | Allowed values                                  |
|---------------------------|-------------------------------------------------|
| asset (both planes)       | media types; empty means all                    |
| representation            | media types and ``type/subtype`` purposes       |
| entity                    | entity type ids; empty means the block defines  |
|                           | the type itself                                 |
| relationship, collection  | none                                            |

An entity block with a non-empty list is an **extension**: it defines no type, and its named
fields join the capability document of each type it names (:func:`is_extension`).
"""

from __future__ import annotations

import re

from domain.errors import SchemaValidationError
from domain.vocabulary import Scope

from shared_utilities.media_types import MEDIA_TYPE_VALUES
from shared_utilities.purposes import PURPOSE_TYPE_VALUES

__all__ = [
    "ENTITY_TYPE_ID_PATTERN",
    "EXTENSION_NAMESPACE_PATTERN",
    "MAX_APPLIES_TO",
    "applies_to_media_type",
    "is_extension",
    "validate_applies_to",
]

#: At most this many entries, so a setting cannot grow without bound.
MAX_APPLIES_TO = 64

#: An entity type id as the Entity Service spells it (``person``, ``production-location``).
#: Stored, not required to exist yet: an extension may name a type that appears later.
ENTITY_TYPE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")

#: An extension block's namespace: a free-form two-part name, like an asset namespace. It may
#: not start with an ontology qualifier, so it can never be read as a type namespace.
EXTENSION_NAMESPACE_PATTERN = re.compile(
    r"^(?!(entity|relationship)\.)[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$"
)

_PURPOSE_PATTERN = re.compile(r"^[a-z]+/[a-z0-9][a-z0-9-]*$")


def validate_applies_to(scope: Scope | str, values: object) -> list[str]:
    """The cleaned ``applies_to`` list for ``scope``, or a 422 naming the bad value.

    Order is kept and duplicates are dropped. Raises :class:`SchemaValidationError`
    (field ``appliesTo``).
    """
    if values is None:
        return []
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) for v in values):
        raise SchemaValidationError("appliesTo must be a list of strings.", field="appliesTo")
    cleaned: list[str] = []
    for raw in values:
        value = raw.strip()
        if value and value not in cleaned:
            cleaned.append(value)
    if len(cleaned) > MAX_APPLIES_TO:
        raise SchemaValidationError(
            f"appliesTo holds at most {MAX_APPLIES_TO} entries (got {len(cleaned)}).",
            field="appliesTo",
        )
    scope_value = str(scope)
    if not cleaned:
        return cleaned
    if scope_value == str(Scope.ASSET):
        _require_media_types(cleaned)
    elif scope_value == str(Scope.REPRESENTATION):
        _require_media_types_or_purposes(cleaned)
    elif scope_value == str(Scope.ENTITY):
        bad = [v for v in cleaned if not ENTITY_TYPE_ID_PATTERN.fullmatch(v)]
        if bad:
            raise SchemaValidationError(
                f"appliesTo names {bad}, which are not entity type ids (lower-case, "
                "kebab-case, such as 'person' or 'production-location').",
                field="appliesTo",
            )
    else:
        raise SchemaValidationError(
            f"A {scope_value}-scope block applies to nothing; appliesTo must be empty.",
            field="appliesTo",
        )
    return cleaned


def _require_media_types(values: list[str]) -> None:
    bad = [v for v in values if v not in MEDIA_TYPE_VALUES]
    if bad:
        raise SchemaValidationError(
            f"appliesTo names {bad}, which are not media types. Allowed: "
            f"{sorted(MEDIA_TYPE_VALUES)}.",
            field="appliesTo",
        )


def _require_media_types_or_purposes(values: list[str]) -> None:
    bad = [
        v
        for v in values
        if v not in MEDIA_TYPE_VALUES
        and not (_PURPOSE_PATTERN.fullmatch(v) and v.split("/", 1)[0] in PURPOSE_TYPE_VALUES)
    ]
    if bad:
        raise SchemaValidationError(
            f"appliesTo names {bad}, which are neither media types nor purposes "
            f"('type/subtype' with a type in {sorted(PURPOSE_TYPE_VALUES)}).",
            field="appliesTo",
        )


def is_extension(scope: Scope | str, applies_to: list[str] | tuple[str, ...]) -> bool:
    """Whether an entity block with ``applies_to`` extends a type instead of defining one."""
    return str(scope) == str(Scope.ENTITY) and bool(applies_to)


def applies_to_media_type(
    applies_to: list[str] | tuple[str, ...],
    media_type: str | None,
    purpose: str | None = None,
) -> bool:
    """Whether a block with ``applies_to`` shows for a media type and an optional purpose.

    Empty means every media type and purpose. With neither asked for, every block shows
    (the union over all of them). A purpose entry is ``type/subtype``; a media-type entry
    is a bare type. A block that lists only purposes does not narrow by media type, and a
    block that lists only media types does not narrow by purpose.
    """
    if not applies_to or (media_type is None and purpose is None):
        return True
    types = [v for v in applies_to if "/" not in v]
    purposes = [v for v in applies_to if "/" in v]
    if media_type is not None and types and media_type not in types:
        return False
    return not (purpose is not None and purposes and purpose not in purposes)
