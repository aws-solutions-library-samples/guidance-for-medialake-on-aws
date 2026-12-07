"""An asset's descriptive base metadata: description and tags in ``descriptive.base``.

The title is the asset's name and stays on the core (it is required, and every
listing sorts on it). Description and tags are descriptive metadata, so they live in
the catalog block ``descriptive.base`` like any other namespace: versioned, gated by
the block's promotion policy, and written only by a principal that holds the
``write`` metadata grant on that namespace (or a verified pipeline run).

Nothing pins a schema onto an asset, so the compiled-schema validator never checks
this namespace. It is checked here instead, against a fixed model of the two fields
the asset owns, wherever a write targets it (user patch, the base route, pipeline
envelope). ``title`` is part of the catalog block but not of this model: writing it
here would create a second title that nothing reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from shared_utilities import normalize_tags

#: The namespace (catalog block ``descriptive.base``) that holds description and tags.
BASE_NAMESPACE = "descriptive.base"

MAX_DESCRIPTION_LENGTH = 4096
MAX_TAGS = 100
MAX_TAG_LENGTH = 128

_FIELDS = frozenset({"description", "tags"})


class BaseMetadataInvalid(ValueError):
    """A ``descriptive.base`` value breaks the fixed model. Carries field errors."""

    def __init__(self, errors: list[dict]) -> None:
        self.errors = errors
        super().__init__("; ".join(e["message"] for e in errors))


def _error(field: str, rule: str, message: str) -> dict:
    return {"field": f"{BASE_NAMESPACE}.{field}", "rule": rule, "message": message}


def normalize_base_fields(fields: Any) -> dict:
    """Check and normalize a (partial) ``descriptive.base`` value.

    Returns the value with tags lower-cased, trimmed, de-duplicated and sorted.
    Raises :class:`BaseMetadataInvalid` with every problem found.
    """
    if not isinstance(fields, Mapping):
        raise BaseMetadataInvalid(
            [_error("", "type", f"{BASE_NAMESPACE} must be an object of description and tags")]
        )
    errors: list[dict] = []
    for name in sorted(set(fields) - _FIELDS):
        rule, message = (
            ("core_field", "title is the asset's name; change it with PATCH /assets/{id}")
            if name == "title"
            else ("unknown_field", f"{name!r} is not a {BASE_NAMESPACE} field")
        )
        errors.append(_error(name, rule, message))

    out: dict = {}
    if "description" in fields:
        description = fields["description"]
        if not isinstance(description, str):
            errors.append(_error("description", "type", "description must be a string"))
        elif len(description) > MAX_DESCRIPTION_LENGTH:
            errors.append(
                _error(
                    "description",
                    "max_length",
                    f"description is limited to {MAX_DESCRIPTION_LENGTH} characters",
                )
            )
        else:
            out["description"] = description
    if "tags" in fields:
        tags = fields["tags"]
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            errors.append(_error("tags", "type", "tags must be a list of strings"))
        else:
            normalized = normalize_tags(tags)
            if len(normalized) > MAX_TAGS:
                errors.append(_error("tags", "max_items", f"an asset has at most {MAX_TAGS} tags"))
            long_tags = [t for t in normalized if len(t) > MAX_TAG_LENGTH]
            if long_tags:
                errors.append(
                    _error(
                        "tags",
                        "max_length",
                        f"a tag is limited to {MAX_TAG_LENGTH} characters",
                    )
                )
            out["tags"] = normalized
    if errors:
        raise BaseMetadataInvalid(errors)
    return out


def base_value(core: Mapping) -> dict:
    """The production ``descriptive.base`` value from the core's metadata mirror."""
    value = (core.get("metadata") or {}).get(BASE_NAMESPACE)
    return value if isinstance(value, dict) else {}


def base_version(core: Mapping, alias: Mapping | None) -> int:
    """The production version of ``descriptive.base`` that a client sends back.

    A value minted at registration has no version row yet; its first write
    materializes it as version 1, so it reads as 1. No value at all is 0.
    """
    if alias and alias.get("production") is not None:
        return int(alias["production"])
    return 1 if base_value(core) else 0


def base_view(core: Mapping, alias: Mapping | None) -> dict:
    """The ``base`` block of an asset response."""
    value = base_value(core)
    return {
        "description": value.get("description") or "",
        "tags": list(value.get("tags") or []),
        "version": base_version(core, alias),
    }
