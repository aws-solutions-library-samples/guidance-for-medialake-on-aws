"""The closed facet axis enum — canonical in exactly one place.

Facet axis names appear in four places: the typed query model, the OpenSearch
projection, the i18n keys and the frontend query builder. When they drift, facet
counts contradict the result set, so the names live here and everything else
refers to this module.

**``domain`` is deliberately not a facet name.** The catalog requirements speak of a template's
domain while the store calls the same thing ``kind``, and leaving that split
unresolved is precisely how a count comes to disagree with the rows it counts.
One spelling wins: ``kind``. Every browse doc therefore projects a ``kind`` list
regardless of doc type — a package's resource kinds, a standalone resource's own
kind, an internal template's domain — so a single field backs the axis.

``origin`` is reserved for the V1.1 internal plane: it is a valid axis name so it
cannot be re-used for something else, but nothing selects on it yet.

"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "FACET_DOC_FIELDS",
    "RESERVED_FACET_AXES",
    "SELECTABLE_FACET_AXES",
    "FacetAxis",
    "doc_field_for",
    "is_selectable",
]


class FacetAxis(StrEnum):
    """Every legal facet axis. Adding one is a deliberate, single-file change."""

    CONTENT_TYPE = "content_type"
    KIND = "kind"
    CATEGORY = "category"
    TAGS = "tags"
    REQUIRED_INTEGRATION = "required_integration"
    #: Reserved for the V1.1 internal plane — named so it cannot be repurposed.
    ORIGIN = "origin"


#: Axes a caller may filter on today.
SELECTABLE_FACET_AXES: frozenset[FacetAxis] = frozenset(
    {
        FacetAxis.CONTENT_TYPE,
        FacetAxis.KIND,
        FacetAxis.CATEGORY,
        FacetAxis.TAGS,
        FacetAxis.REQUIRED_INTEGRATION,
    }
)

#: Named but not yet selectable.
RESERVED_FACET_AXES: frozenset[FacetAxis] = frozenset({FacetAxis.ORIGIN})

#: Axis → projection field. The one place the wire name meets the store name.
FACET_DOC_FIELDS: dict[FacetAxis, str] = {
    FacetAxis.CONTENT_TYPE: "doc_type",
    FacetAxis.KIND: "kind",
    FacetAxis.CATEGORY: "category",
    FacetAxis.TAGS: "tags",
    FacetAxis.REQUIRED_INTEGRATION: "required_integrations",
    FacetAxis.ORIGIN: "origin",
}


def doc_field_for(axis: FacetAxis | str) -> str:
    """Projection field backing ``axis``."""
    return FACET_DOC_FIELDS[FacetAxis(axis)]


def is_selectable(axis: FacetAxis | str) -> bool:
    """Whether a caller may filter on ``axis`` today."""
    try:
        return FacetAxis(axis) in SELECTABLE_FACET_AXES
    except ValueError:
        return False


# Every axis must have a projection field, or a selection compiles to nothing and
# silently returns unfiltered results.
_missing = set(FacetAxis) - set(FACET_DOC_FIELDS)
if _missing:  # pragma: no cover — import-time guard
    raise RuntimeError(f"facet axes without a projection field: {sorted(_missing)}")
