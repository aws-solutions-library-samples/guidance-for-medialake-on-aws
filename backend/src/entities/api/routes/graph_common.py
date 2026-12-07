"""Request-surface parsing for the graph read.

Pure request-surface parsing ONLY — like ``section_common``, this module
imports no infra surface, so the graph route's infra imports stay exactly the
entity repository (existence + relationship-type registry) and the Neptune
gateway.

Validation is typed-400-first, matching the 1.6 section routes: an
out-of-range or malformed input raises ``BadRequestError`` rather than being
silently clamped or silently ignored.

## Why there is no ``pageSize`` here

The graph design makes the node cap and the per-node edge page size **server policy**, not
presentation: *"the server enforces the node cap (default 500) and depth policy
regardless of client parameters … edges page per node at the platform constant
25 (not authorable)"*. So they are module constants with no parsing function —
a client cannot raise them, and deliberately cannot lower them either, because
a lowered cap would change the truncation arithmetic the modal's footer
reports.

The view's ``relationshipTypeAllowList`` and depth subset are a different
thing: those are PRESENTATION constraints the modal enforces, and they reach
this route as ordinary validated parameters. The route never reads a View
Definition.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError

#: The node cap is server policy at platform default 500. Not authorable.
MAX_GRAPH_NODES = 500

#: Edges page per node at the platform constant 25. Not authorable.
EDGE_PAGE_SIZE = 25

#: The depth ceiling holds regardless of client parameters. The gateway
#: and the ``traverse_neighbors`` query builder both independently enforce 5;
#: this is the request-surface half, so an over-range depth is a typed 400
#: rather than a ``ValueError`` surfacing as a 500.
MIN_DEPTH = 1
MAX_DEPTH = 5

#: Preserved from the pre-2.1 route so its suite keeps meaning what it meant.
DEFAULT_DEPTH = 3

#: Bound on the ``relationshipTypes`` filter list. A neighborhood filtered by
#: more types than the tenant's catalog can hold is a malformed request, and an
#: unbounded list is an unbounded validation loop.
MAX_RELATIONSHIP_TYPES = 50


def parse_depth(params: dict[str, str]) -> int:
    """``depth`` (canonical) or ``hops`` (legacy) → validated hop distance.

    ``depth`` is the canonical spelling: it is what the graph design and the Graph Modal
    speak, and what the sibling asset graph already accepts
    (``entities/assets/{id}/graph?depth=…``). ``hops`` is still honoured because
    it is the parameter the pre-2.1 route shipped, and silently ignoring a
    parameter a caller sent is worse than either accepting or rejecting it.

    ``depth`` wins when both are present — the canonical name beats the legacy
    one rather than the request being rejected as ambiguous, so a client
    migrating one parameter at a time never lands in a 400.

    Raises:
        BadRequestError: 400 when the value is not an integer, or falls outside
            ``MIN_DEPTH``..``MAX_DEPTH``. Never clamped (the 1.6 rule).
    """
    raw = params.get("depth")
    name = "depth"
    if raw is None or raw == "":
        raw = params.get("hops")
        name = "hops"
    if raw is None or raw == "":
        return DEFAULT_DEPTH
    try:
        depth = int(raw)
    except (TypeError, ValueError):
        raise BadRequestError(
            f"{name} must be an integer between {MIN_DEPTH} and {MAX_DEPTH}"
        ) from None
    if depth < MIN_DEPTH or depth > MAX_DEPTH:
        raise BadRequestError(f"{name} must be between {MIN_DEPTH} and {MAX_DEPTH}, got {depth}")
    return depth


def parse_relationship_types(params: dict[str, str]) -> list[str]:
    """``relationshipTypes`` — comma-separated, order-preserving, de-duped.

    An EMPTY list means "no filter" and is what an absent parameter produces.
    A parameter that is present but contains no usable ids (``?
    relationshipTypes=,,``) is a typed 400 rather than a silent unfiltered
    query — the 1.6 lesson that a filter which silently stops filtering is the
    worst of the three outcomes.

    Registry validation is deliberately NOT done here: this module is
    infra-free, and the catalog read belongs with the route. See
    ``validate_relationship_types``.

    Raises:
        BadRequestError: 400 on a present-but-empty list, or more than
            ``MAX_RELATIONSHIP_TYPES`` entries.
    """
    raw = params.get("relationshipTypes")
    if raw is None or raw == "":
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        ordered.append(candidate)
    if not ordered:
        raise BadRequestError(
            "relationshipTypes was provided but contained no relationship type ids"
        )
    if len(ordered) > MAX_RELATIONSHIP_TYPES:
        raise BadRequestError(
            f"relationshipTypes accepts at most {MAX_RELATIONSHIP_TYPES} ids, got {len(ordered)}"
        )
    return ordered


def validate_relationship_types(requested: list[str], published: set[str]) -> None:
    """Every requested type must exist in the merged registry.

    ``published`` is the set of active relationship-type ids from BOTH the
    SYSTEM and tenant ``RELTYPE#`` partitions (the ``_hierarchy_types``
    set-membership pattern from ``context_summary``, which costs one merged read
    rather than one ``resolve_relationship_type`` call per requested id).

    **Deliberate divergence, recorded rather than accidental:**
    ``section_relationships`` does NOT validate ``relationshipType`` against the
    registry — it checks non-empty and forwards the string to OpenSearch, where
    an unknown type is simply an empty result. The graph design asks for validation on the
    graph read specifically, so this route is stricter than its sibling. The
    reason it is worth the divergence: a graph filter that silently matches
    nothing is indistinguishable from an entity with no neighborhood, and the
    modal renders those two states differently.

    Raises:
        BadRequestError: 400 naming every unknown id, sorted for determinism.
    """
    unknown = sorted(set(requested) - published)
    if unknown:
        raise BadRequestError("Unknown relationship type(s): " + ", ".join(unknown))
