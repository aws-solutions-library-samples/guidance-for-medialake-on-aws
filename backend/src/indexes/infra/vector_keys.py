"""DynamoDB key construction for the vector plane — one implementation, not five.

The four helpers this module replaces (``_pk``/``_sk``/``_gsi1pk``/``_gsi1sk``) are
currently copy-pasted **verbatim into five places**: ``infra/repositories.py`` and
all four workers under ``workers/``. That duplication is not hypothetical harm — it
is how the ``is_default`` bug survived, because the constant said one thing and the
writer said another and nothing compared them.

Keys are built here and nowhere else. A caller that needs a key imports it; a
caller that cannot import (a separately-bundled pipeline node) gets a drift test.

Layout::

    VECTOR_INDEX  PK  TENANT#{tenant}#VECTOR_INDEXES
                  SK  VECTOR_INDEX#{index_id}
                  GSI1PK  TENANT#{tenant}#VECTOR_INDEX
                  GSI1SK  STATUS#{status}#DIM#{dim:05d}#{index_id}

    VECTOR_ROUTE  PK  TENANT#{tenant}#VECTOR_ROUTING
                  SK  VECTOR_ROUTE#{route_id}
                  GSI1PK  TENANT#{tenant}#VECTOR_ROUTE
                  GSI1SK  SEL#{modality}#{representation}#{granularity}#DIM#{dim:05d}#{route_id}

    SEQUENCE      PK  TENANT#{tenant}#VECTOR_INDEXES
                  SK  VECTOR_INDEX_SEQUENCE

Two shapes carry design weight:

* **``DIM#{dim:05d}`` is zero-padded** so lexical order equals numeric order. A bare
  ``DIM#512`` sorts before ``DIM#84``, which would make any range query over the
  sort key silently wrong.
* **The route ``SEL#`` prefix is ordered coarse-to-fine** — modality, then
  representation, then granularity, then dimension — so one ``begins_with`` answers
  four query specificities off one index. That ordering is why a resolve is a Query
  and not a Scan, and it is why a selector *gap* has to be rejected rather than
  filtered around.
"""

from __future__ import annotations

__all__ = [
    "INDEX_SEQUENCE_SK",
    "index_gsi1pk",
    "index_gsi1sk",
    "index_pk",
    "index_sk",
    "route_gsi1pk",
    "route_gsi1sk",
    "route_pk",
    "route_selector_prefix",
    "route_sk",
]

_INDEX_PK_SUFFIX = "VECTOR_INDEXES"
_INDEX_SK_PREFIX = "VECTOR_INDEX#"
_INDEX_ENTITY = "VECTOR_INDEX"

_ROUTE_PK_SUFFIX = "VECTOR_ROUTING"
_ROUTE_SK_PREFIX = "VECTOR_ROUTE#"
_ROUTE_ENTITY = "VECTOR_ROUTE"

#: Sort key of the ordinal counter item, in the index partition.
#:
#: Deliberately NOT prefixed ``VECTOR_INDEX#``: it must not be picked up by the
#: ``begins_with(SK, "VECTOR_INDEX#")`` scan that lists a tenant's indexes, or every
#: list would return a counter row that is not an index.
INDEX_SEQUENCE_SK = "VECTOR_INDEX_SEQUENCE"

#: Width of the zero-padded dimension segment. Five digits covers 1..99999, well
#: past the 4096 both backends cap at, so the padding never has to change — a
#: widening would rewrite every sort key in the table.
_DIM_WIDTH = 5


def _dim(dimension: int) -> str:
    """Render a dimension as a lexically-sortable sort-key segment."""
    return f"DIM#{int(dimension):0{_DIM_WIDTH}d}"


# ---------------------------------------------------------------------------
# VECTOR_INDEX
# ---------------------------------------------------------------------------


def index_pk(tenant_id: str) -> str:
    """Partition key for a tenant's vector index records."""
    return f"TENANT#{tenant_id}#{_INDEX_PK_SUFFIX}"


def index_sk(index_id: str) -> str:
    """Sort key for one vector index record."""
    return f"{_INDEX_SK_PREFIX}{index_id}"


def index_gsi1pk(tenant_id: str) -> str:
    """GSI1 partition key for a tenant's vector index records."""
    return f"TENANT#{tenant_id}#{_INDEX_ENTITY}"


def index_gsi1sk(status: str, dimension: int, index_id: str) -> str:
    """GSI1 sort key: status first, then geometry, then identity.

    Status leads because the common query is "every active index"; dimension
    follows so "every active 512-d index" is a ``begins_with`` rather than a filter.
    """
    return f"STATUS#{status}#{_dim(dimension)}#{index_id}"


# ---------------------------------------------------------------------------
# VECTOR_ROUTE
# ---------------------------------------------------------------------------


def route_pk(tenant_id: str) -> str:
    """Partition key for a tenant's vector route records."""
    return f"TENANT#{tenant_id}#{_ROUTE_PK_SUFFIX}"


def route_sk(route_id: str) -> str:
    """Sort key for one vector route record."""
    return f"{_ROUTE_SK_PREFIX}{route_id}"


def route_gsi1pk(tenant_id: str) -> str:
    """GSI1 partition key for a tenant's vector route records."""
    return f"TENANT#{tenant_id}#{_ROUTE_ENTITY}"


def route_gsi1sk(
    modality: str,
    representation: str,
    granularity: str,
    dimension: int,
    route_id: str,
) -> str:
    """GSI1 sort key encoding the full 4-part selector, coarse to fine.

    ``route_id`` is last so two routes that differ only in id still sort adjacently
    under the same selector — which is what makes an ambiguous registry visible as
    two neighbouring rows rather than as an arbitrary winner.
    """
    return f"SEL#{modality}#{representation}#{granularity}#{_dim(dimension)}#{route_id}"


def route_selector_prefix(
    modality: str,
    representation: str | None = None,
    granularity: str | None = None,
    dimension: int | None = None,
) -> str:
    """The ``begins_with`` prefix for a partially-specified selector.

    Components must be supplied left to right. A gap — modality and dimension with
    no representation — is **not expressible** in a composite sort key, and this
    function raises rather than silently dropping the trailing component: dropping
    it would broaden the query and return routes the caller did not ask for, which
    on a vector index means neighbours from the wrong space.

    Callers that want a gap want a different index, not a ``FilterExpression`` that
    scans the partition to fake one.

    Args:
        modality: Required.
        representation: Optional; required if ``granularity`` is given.
        granularity: Optional; required if ``dimension`` is given.
        dimension: Optional; the most specific component.

    Returns:
        A prefix suitable for ``begins_with(GSI1SK, ...)``.

    Raises:
        ValueError: A component was supplied without its predecessor, or
            ``modality`` is blank.
    """
    if not str(modality or "").strip():
        raise ValueError("modality is required to build a selector prefix")
    if granularity is not None and representation is None:
        raise ValueError(
            "granularity was supplied without representation; selector components must "
            "be given left to right (modality, representation, granularity, dimension)"
        )
    if dimension is not None and granularity is None:
        raise ValueError(
            "dimension was supplied without granularity; selector components must be "
            "given left to right (modality, representation, granularity, dimension)"
        )

    prefix = f"SEL#{modality}#"
    if representation is None:
        return prefix
    prefix = f"{prefix}{representation}#"
    if granularity is None:
        return prefix
    prefix = f"{prefix}{granularity}#"
    if dimension is None:
        return prefix
    # Trailing `#` so `DIM#00512` cannot prefix-match `DIM#005120`.
    return f"{prefix}{_dim(dimension)}#"


_ALIAS_SK_PREFIX = "VECTOR_ALIAS#"


def route_alias_sk(alias: str) -> str:
    """Sort key of the alias reservation row.

    Lives in the route partition under its own prefix, so the route listing's
    ``begins_with(SK, "VECTOR_ROUTE#")`` never returns it. Exactly one ACTIVE route
    may hold an alias; the row is claimed in the same transaction as the route
    write and released when the route is disabled.
    """
    return f"{_ALIAS_SK_PREFIX}{alias}"
