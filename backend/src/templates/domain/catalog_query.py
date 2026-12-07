"""The typed catalog listing contract — pure Pydantic, no AWS.

Lives in the domain layer, not the API layer, because ``infra/search_gateway.py``
is its only compiler and infra may depend on domain but not on api. The model is
the *whole* accepted shape of a browse query: a caller cannot smuggle a raw DSL
fragment through it, and no DSL is ever persisted.

"""

from __future__ import annotations

from enum import StrEnum

from domain.facets import SELECTABLE_FACET_AXES, FacetAxis
from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "CatalogQuery",
    "CatalogSort",
    "SortOrder",
]

#: Listing page size — defaults to 20, hard-capped at 100.
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

#: Query-string names that are not facet axes.
_RESERVED_PARAMS = frozenset({"q", "sort", "order", "cursor", "page_size"})


class CatalogSort(StrEnum):
    """Sort axes a catalog listing may request.

    Mostly one value per sortable column on the catalog surface, each mapping to a
    single ``keyword``/``date`` projection field in the search gateway's
    ``_sort_clause`` — the closed enum here is what keeps a column header from
    requesting a sort the index cannot serve (the closed-set rule, applied
    to sorting).

    ``CONTENT_TYPE_NAME`` is the exception and is deliberately **not** a column: it
    is the listing's default order, packages before resources and alphabetical
    within each. No single header can express it, so the surface leaves its sort
    state empty and shows no sort indicator rather than pointing at a column that
    only tells half the story.
    """

    NAME = "name"
    RECENT = "recent"
    CATEGORY = "category"
    CONTENT_TYPE = "content_type"
    CONTENT_TYPE_NAME = "content_type_name"
    KIND = "kind"
    TAGS = "tags"
    VERSION = "version"


class SortOrder(StrEnum):
    """Sort directions a catalog listing may request."""

    ASC = "asc"
    DESC = "desc"


class CatalogQuery(BaseModel):
    """A validated catalog listing request.

    ``facets`` is keyed by :class:`FacetAxis`, so an unknown axis is rejected here
    rather than compiling into a filter on a field that does not exist — which
    would silently return an unfiltered result set under a filtered heading.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    q: str | None = Field(default=None, max_length=256)
    facets: dict[FacetAxis, list[str]] = Field(default_factory=dict)
    #: Packages before resources, alphabetical within each — see
    #: :class:`CatalogSort`. Was ``NAME``, which interleaved the nine packages a
    #: tenant can import among seventy-odd individual resources, so the unit a user
    #: actually starts from was scattered through the list.
    sort: CatalogSort = CatalogSort.CONTENT_TYPE_NAME
    #: ``None`` means the sort axis's natural direction — ascending for
    #: everything except ``recent``, whose whole meaning is newest-first. An
    #: explicit value always wins, which is what lets a column header toggle.
    order: SortOrder | None = None
    cursor: str | None = None
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)

    @field_validator("facets")
    @classmethod
    def _reject_unselectable_axes(
        cls, value: dict[FacetAxis, list[str]]
    ) -> dict[FacetAxis, list[str]]:
        """Refuse a reserved axis rather than accept a selection that does nothing."""
        unselectable = sorted(axis.value for axis in value if axis not in SELECTABLE_FACET_AXES)
        if unselectable:
            raise ValueError(f"facet axes not selectable yet: {', '.join(unselectable)}")
        return {axis: [v for v in values if v] for axis, values in value.items() if values}

    @classmethod
    def from_query_string(cls, params: dict[str, str] | None) -> CatalogQuery:
        """Parse from raw query-string parameters.

        Facet selections arrive comma-separated under their axis name
        (``?kind=prompt,schema&category=review``). An unrecognised axis is a
        validation error rather than a silently wider result set.
        """
        raw = dict(params or {})
        facets: dict[str, list[str]] = {}
        for key in list(raw):
            if key in _RESERVED_PARAMS:
                continue
            values = [v.strip() for v in str(raw.pop(key)).split(",") if v.strip()]
            if values:
                facets[key] = values

        payload: dict[str, object] = {"facets": facets}
        for name in ("q", "sort", "order", "cursor", "page_size"):
            if raw.get(name):
                payload[name] = raw[name]
        return cls.model_validate(payload)
