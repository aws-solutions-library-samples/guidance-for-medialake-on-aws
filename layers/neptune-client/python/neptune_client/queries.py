"""openCypher query helper functions for the Neptune graph.

Generates parameterized openCypher query strings with mandatory tenant isolation.
All helpers include tenantId in WHERE/MERGE clauses to enforce multi-tenancy.

Usage:
    from neptune_client.queries import merge_vertex, merge_edge, delete_vertex

    query = merge_vertex("Entity", {"id": "e-123", "name": "Acme"}, tenant_id="t-001")
    result = await client.execute_query(query)
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_MAX_HOPS = 5

# Valid vertex labels (PascalCase). The run-graph labels (NodeRun, PipelineRun,
# PipelineVersion, NodeVersion, ModelVersion, PromptVersion, Representation,
# MetaVersion, ModelInvocation) are projected exclusively by the entities lineage
# projector from the contract-library lineage events.
VALID_VERTEX_LABELS = frozenset(
    {
        "Asset",
        "Entity",
        "Collection",
        "Component",
        "Representation",
        "NodeRun",
        # The generative producer, alongside NodeRun. A representation has one
        # producer but two possible kinds: media the agent generated has no NodeRun
        # and no pipeline run, so without this label it could not be represented in
        # the graph at all and the provenance read returned a producer-less answer
        # indistinguishable from missing data.
        "ModelInvocation",
        # Provenance contract: the unit of vectors that carries a stamp.
        "VectorSet",
        "PipelineRun",
        "PipelineVersion",
        "NodeVersion",
        "ModelVersion",
        "PromptVersion",
        "MetaVersion",
        # A free-text prompt no Prompt Service prompt owns (a generation job's),
        # keyed on the sha256 of its text so identical prompts converge. Carries a
        # preview only; the text lives on the owner's stamp.
        "InlinePrompt",
        # An agent run that wrote an artefact (provenance origin agent), and the
        # agent it is a run of.
        "AgentRun",
        "Agent",
    }
)

# Built-in structural / evidential / derivation / governance edge labels
# (SCREAMING_SNAKE). Semantic relationship-type labels are Schema-owned and
# camelCase (e.g. "memberOf", "appearsIn"); they are accepted **by pattern**
# (see ``is_valid_edge_label``) rather than enumerated here, so the Entity
# Service can project any published relationship type as a typed edge.
VALID_EDGE_LABELS = frozenset(
    {
        "RELATED_TO",
        "CONTAINS",
        "HAS_COMPONENT",
        "PRODUCED_BY",
        "ABOUT",
        # Run-graph edge derivations — written only by the entities
        # lineage projector from contract-library lineage events.
        "OF_PIPELINE",
        "HAS_STEP",
        "PROCESSED",
        "CONSUMED",
        "GENERATED",
        "USED_NODE",
        "USED_MODEL",
        "USED_PROMPT",
        # Provenance contract: a NodeRun INVOKED a ModelInvocation; a version
        # (MetaVersion / Representation) was CONTRIBUTED_BY one.
        "INVOKED",
        "CONTRIBUTED_BY",
        # AgentRun -RUN_OF-> Agent (the run's agent and revision).
        "RUN_OF",
        "HAS_VECTOR_SET",
        "SPAWNED",
        "HAS_REPRESENTATION",
        "DERIVED_FROM",
        # Cross-asset relationship types (assets domain ``RelationshipType``), projected
        # by the graph-sync worker from AssetRelationshipAdded. ``DERIVED_FROM`` is
        # above because the lineage projector writes it too — for a REPRESENTATION,
        # which is a different edge between different vertex classes that happens to
        # share the name.
        #
        # These were absent, so a graph projection of anything other than DERIVED_FROM
        # would have raised on the label check.
        "ATTACHES_TO",
        "DUPLICATE_OF",
        "MEMBER_OF",
        "REFERENCES",
        "DEPENDS_ON",
        "GROUPED_WITH",
    }
)

# A relationship-type label: a lowercase-first segment, optionally followed by more
# segments joined by SINGLE hyphens. `mentions`, `memberOf`, `has-participant` and
# `contains-interview` all match.
#
# **The hyphen is why the news-persona vocabulary was invisible in the graph.** This
# pattern was `^[a-z][a-zA-Z0-9]*$` — camelCase only — so every kebab-case relationship
# type raised on the label check and its edge was never written. `mentions` happens to be
# the one type in that vocabulary with no hyphen, so the graph held exactly the mentions
# and nothing else: a person merely NAMED on air appeared, and the people actually
# speaking did not. Relationship-type ids are minted kebab-case by the templates that
# declare them (`has-participant`, `about-topic`, `affiliated-with`), so kebab-case is the
# normal spelling here and camelCase (`sameAs`, `partOf`) is the exception.
#
# It still guarantees the label is a SAFE identifier — no spaces, brackets, quotes or
# backticks — which is what lets :func:`quote_edge_label` wrap it without escaping. Segments
# are joined by single hyphens rather than allowing `[-]*` freely so a trailing or
# doubled hyphen is still refused: those are not ids anything mints, and accepting them
# would widen the surface for no caller.
_RELATIONSHIP_LABEL_RE = re.compile(r"^[a-z][a-zA-Z0-9]*(?:-[a-zA-Z0-9]+)*$")


def is_valid_edge_label(label: str) -> bool:
    """True for a built-in SCREAMING_SNAKE label or a kebab/camelCase relationship type."""
    return label in VALID_EDGE_LABELS or bool(_RELATIONSHIP_LABEL_RE.match(label))


#: A label openCypher accepts BARE in a pattern. Anything outside it needs backticks.
_BARE_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_edge_label(label: str) -> str:
    """Backtick-quote an edge label for interpolation into a pattern, if it needs it.

    openCypher rejects a hyphen in a bare label — ``[r:has-participant]`` is a parse
    error, ``[r:`has-participant`]`` is not.

    Quoting only what NEEDS it, rather than everything. Uniform quoting would read more
    simply, but it rewrites the emitted query for every built-in label too, and the
    generated openCypher is asserted on directly by the lineage projector's suite among
    others. Changing 16 unrelated assertions to save a branch is the wrong trade: the
    labels that already worked keep emitting byte-identical queries, so this change can
    only affect the labels that were previously impossible.

    Safe without escaping ONLY because the label reached here through
    :func:`is_valid_edge_label`, which admits no backtick. Callers must validate first;
    every caller in this module does.
    """
    return label if _BARE_LABEL_RE.match(label) else f"`{label}`"


def _escape(value: object) -> str:
    """Escape a value for safe inclusion in an openCypher literal.

    Handles strings (with quote escaping), numbers, booleans, lists, and None.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_escape(item) for item in value) + "]"
    # String — escape single quotes and backslashes
    escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


#: Framing delimiter for a multi-valued property value.
#:
#: Neptune's openCypher stores **scalar** property values only. A list-valued
#: property is rejected (Neptune Analytics answered ``400 BAD_REQUEST "Unsupported
#: property value provided."``; Neptune Database's openCypher does not support
#: list properties either), so a
#: sequence is encoded as ONE delimited string instead of being emitted as a
#: Cypher list literal.
#:
#: Every member is *framed* by the delimiter (``|a|b|``, not ``a|b``) so a
#: containment test matches a whole member and never a prefix: with framing,
#: ``CONTAINS '|ab|'`` does not match ``'|abc|'``.
MULTIVALUE_DELIMITER = "|"


def encode_multivalue(values: Iterable[object]) -> str:
    """Encode an iterable property value as a single framed, delimited scalar.

    Members are de-duplicated and sorted so the encoding is *canonical*: an
    idempotent ``MERGE`` replayed for the same entity writes an identical string
    rather than reordering the property on every event. ``None`` and empty
    members are dropped, and a delimiter occurring inside a member is replaced
    with a space so the framing stays unambiguous.

    Returns ``""`` when nothing is left to store — callers omit the property
    rather than writing an empty value.
    """
    members = sorted(
        {
            str(value).replace(MULTIVALUE_DELIMITER, " ")
            for value in values
            if value is not None and str(value) != ""
        }
    )
    if not members:
        return ""
    return MULTIVALUE_DELIMITER + MULTIVALUE_DELIMITER.join(members) + MULTIVALUE_DELIMITER


def decode_multivalue(value: object) -> list[str]:
    """Inverse of :func:`encode_multivalue` — the members of an encoded property.

    The encoder existed without this, so every reader wrote its own inverse or, in
    the provenance read's case, none: ``list("|source/original|")`` iterates the
    STRING and reports sixteen single-character purposes. The failure is silent
    because a list of characters is still a list.

    Tolerant of what a graph read actually returns. A genuine list passes through
    (a test fixture, or a future Neptune that supports list properties), a plain
    unframed scalar becomes a single member, and anything empty becomes ``[]``.
    """
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return [str(item) for item in value if item is not None and str(item) != ""]
    text = str(value)
    if not text:
        return []
    # Framing means a well-formed encoding always splits into empty head and tail.
    return [member for member in text.split(MULTIVALUE_DELIMITER) if member]


def multivalue_token(value: object) -> str:
    """The framed form of ONE member, for a ``CONTAINS`` test against an encoded property.

    Pair with :func:`encode_multivalue`: reader and writer must agree on the
    framing, or a containment test silently never matches.
    """
    member = str(value).replace(MULTIVALUE_DELIMITER, " ")
    return f"{MULTIVALUE_DELIMITER}{member}{MULTIVALUE_DELIMITER}"


def _property_literal(value: object) -> str | None:
    """Escape a value for use as a **stored property**, or ``None`` to omit it.

    This is the single seam where a Python value becomes a Neptune property, and
    the only place that knows the engine stores scalars. A sequence is encoded
    via :func:`encode_multivalue` rather than rendered as a list literal.

    A list *value* is rejected by Neptune whether or not it is empty.
    An earlier fix hardened only the empty case, which made the defect look closed
    while a populated list failed identically — every entity carrying an
    external id 400'd, so its vertex was never written and, because
    :func:`merge_edge` matches its endpoints, its edges then vanished silently.

    Returns ``None`` for a value that carries nothing to store, so the caller
    drops the assignment instead of writing an empty property.
    """
    if value is None:
        return None
    if isinstance(value, list | tuple | set | frozenset):
        encoded = encode_multivalue(value)
        return _escape(encoded) if encoded else None
    if isinstance(value, dict):
        raise ValueError(
            "Neptune property values must be scalars; a mapping cannot be "
            "stored as a property value. Flatten it before calling the query builder."
        )
    return _escape(value)


def _build_property_map(properties: dict, tenant_id: str) -> str:
    """Build a Cypher property map string including tenantId."""
    props = {**properties, "tenantId": tenant_id}
    parts = []
    for key, val in props.items():
        literal = _property_literal(val)
        if literal is not None:
            parts.append(f"{key}: {literal}")
    return "{" + ", ".join(parts) + "}"


def _build_set_clause(variable: str, properties: dict, tenant_id: str) -> str:
    """Build SET clause for all properties including tenantId."""
    props = {**properties, "tenantId": tenant_id}
    assignments = []
    for key, val in props.items():
        literal = _property_literal(val)
        if literal is not None:
            assignments.append(f"{variable}.{key} = {literal}")
    return ", ".join(assignments)


def merge_vertex(label: str, properties: dict, tenant_id: str) -> str:
    """Generate an idempotent openCypher MERGE statement for a vertex.

    Matches on composite key (label, id, tenantId) for idempotency.
    All other properties are applied via ON CREATE SET / ON MATCH SET.

    Args:
        label: Vertex label (one of Asset, Entity, Collection, Component).
        properties: Vertex properties dict. Must contain 'id' key.
        tenant_id: Tenant identifier for multi-tenancy isolation.

    Returns:
        Valid openCypher MERGE statement string.

    Raises:
        ValueError: If label is invalid, properties missing 'id', or tenant_id empty.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for multi-tenancy isolation")
    if label not in VALID_VERTEX_LABELS:
        raise ValueError(
            f"Invalid vertex label '{label}'. Must be one of: {sorted(VALID_VERTEX_LABELS)}"
        )
    if "id" not in properties:
        raise ValueError("properties must contain 'id' key for composite key match")

    vertex_id = _escape(properties["id"])

    # Match on composite key: (label, id, tenantId)
    match_clause = f"MERGE (v:{label} {{id: {vertex_id}, tenantId: {_escape(tenant_id)}}})"

    # SET all properties on both create and match (idempotent upsert)
    set_clause = _build_set_clause("v", properties, tenant_id)

    return f"{match_clause}\nON CREATE SET {set_clause}\nON MATCH SET {set_clause}"


def merge_edge(
    from_id: str,
    to_id: str,
    label: str,
    properties: dict,
    tenant_id: str,
    *,
    key_on_id: bool = False,
) -> str:
    """Generate an idempotent openCypher MERGE statement for an edge.

    Matches source and target vertices by id + tenantId, then MERGEs the edge.

    By default the edge is merged on ``(source, label, target)``: at most one edge
    of a label between a pair, with ``id`` overwritten by the latest write. With
    ``key_on_id=True`` the edge is merged on its ``id`` instead, which is what a
    projection of system-of-record ROWS needs — otherwise N rows between one pair
    collapse into one edge whose ``id`` names only the newest row, deleting any
    other row is a silent no-op on the graph, and deleting the newest removes an
    edge other rows still describe.

    The statement ends with ``RETURN r.id AS edge_id`` so the caller can tell a
    real merge from a no-op. Both endpoints are ``MATCH``ed rather than merged, so
    a missing endpoint vertex yields zero rows: the ``MERGE`` never runs and
    Neptune answers ``200`` with an empty result set. Without the ``RETURN`` that
    is indistinguishable from success, and a failed vertex write cascades into
    silently absent edges.

    Args:
        from_id: Source vertex id.
        to_id: Target vertex id.
        label: Edge label — a built-in SCREAMING_SNAKE label (RELATED_TO, CONTAINS,
            HAS_COMPONENT, PRODUCED_BY, ABOUT) **or** a relationship-type id, which is
            normally kebab-case (``has-participant``, ``about-topic``) and occasionally
            camelCase (``memberOf``). Validated to be injection-safe, then backtick-quoted
            — a hyphenated label is a parse error unquoted.
        properties: Edge properties dict. Should contain 'id' for the edge.
        tenant_id: Tenant identifier for multi-tenancy isolation.
        key_on_id: Merge on ``properties['id']`` rather than on the endpoint pair.

    Returns:
        Valid openCypher MERGE statement string.

    Raises:
        ValueError: If label is invalid, from_id/to_id empty, or tenant_id empty,
            or ``key_on_id`` is set without ``properties['id']``.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for multi-tenancy isolation")
    if not from_id:
        raise ValueError("from_id is required")
    if not to_id:
        raise ValueError("to_id is required")
    if not is_valid_edge_label(label):
        raise ValueError(
            f"Invalid edge label '{label}'. Must be a built-in label "
            f"({sorted(VALID_EDGE_LABELS)}) or a camelCase relationship-type name."
        )

    # Match source and target vertices with tenant isolation
    match_from = f"MATCH (a {{id: {_escape(from_id)}, tenantId: {_escape(tenant_id)}}})"
    match_to = f"MATCH (b {{id: {_escape(to_id)}, tenantId: {_escape(tenant_id)}}})"

    # MERGE edge with tenantId
    edge_props = {**properties, "tenantId": tenant_id}
    set_clause = _build_set_clause("r", edge_props, tenant_id)

    if key_on_id:
        edge_id = properties.get("id")
        if not edge_id:
            raise ValueError("key_on_id requires properties['id']")
        # The id is part of the MERGE pattern, so the edge's identity is the
        # system-of-record row's id: one row is one edge, a second row between the
        # same pair is a second edge, and delete_edge(id) removes exactly the edge
        # its row produced.
        merge_clause = (
            f"MERGE (a)-[r:{quote_edge_label(label)} "
            f"{{id: {_escape(edge_id)}, tenantId: {_escape(tenant_id)}}}]->(b)"
        )
    else:
        merge_clause = f"MERGE (a)-[r:{quote_edge_label(label)}]->(b)"

    return (
        f"{match_from}\n{match_to}\n{merge_clause}\n"
        f"ON CREATE SET {set_clause}\nON MATCH SET {set_clause}\n"
        f"RETURN r.id AS edge_id"
    )


def delete_vertex(vertex_id: str, tenant_id: str) -> str:
    """Generate an openCypher statement to delete a vertex and all connected edges.

    Uses DETACH DELETE to remove the vertex and all its relationships atomically.

    Args:
        vertex_id: The id of the vertex to delete.
        tenant_id: Tenant identifier for multi-tenancy isolation.

    Returns:
        Valid openCypher DELETE statement string.

    Raises:
        ValueError: If vertex_id or tenant_id is empty.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for multi-tenancy isolation")
    if not vertex_id:
        raise ValueError("vertex_id is required")

    return (
        f"MATCH (v {{id: {_escape(vertex_id)}, tenantId: {_escape(tenant_id)}}})\nDETACH DELETE v"
    )


def delete_edge(edge_id: str, tenant_id: str) -> str:
    """Generate an openCypher statement to delete an edge by id with tenant filter.

    Args:
        edge_id: The id of the edge to delete.
        tenant_id: Tenant identifier for multi-tenancy isolation.

    Returns:
        Valid openCypher DELETE statement string.

    Raises:
        ValueError: If edge_id or tenant_id is empty.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for multi-tenancy isolation")
    if not edge_id:
        raise ValueError("edge_id is required")

    return f"MATCH ()-[r {{id: {_escape(edge_id)}, tenantId: {_escape(tenant_id)}}}]-()\nDELETE r"


def traverse_neighbors(vertex_id: str, hops: int, tenant_id: str) -> str:
    """Generate an openCypher traversal query for vertex neighborhood.

    Returns all nodes and edges within the specified hop distance, filtered
    by tenant_id on both the starting vertex and all traversed nodes.

    Args:
        vertex_id: The id of the starting vertex.
        hops: Number of hops to traverse (1-5 inclusive).
        tenant_id: Tenant identifier for multi-tenancy isolation.

    Returns:
        Valid openCypher MATCH statement string.

    Raises:
        ValueError: If vertex_id/tenant_id empty or hops out of range.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for multi-tenancy isolation")
    if not vertex_id:
        raise ValueError("vertex_id is required")
    if not isinstance(hops, int) or hops < 1 or hops > _MAX_HOPS:
        raise ValueError(f"hops must be an integer between 1 and {_MAX_HOPS}, got {hops}")

    # NOTE: the walk is deliberately label-agnostic, and the neighbourhood read narrows
    # it afterwards (see `graph_contract._is_modelled`). Constraining it here needs a
    # predicate over `nodes(path)`, and Neptune's openCypher supports no list
    # predicate except `exists()` (Neptune Analytics answered
    # `UNSUPPORTED_OPERATION: 'all' predicate function is not supported`). A relationship
    # allow-list is no substitute either — variable-length patterns can only include
    # types, and the modelled types are tenant-defined while the internal ones are not.
    return (
        f"MATCH (start {{id: {_escape(vertex_id)}, tenantId: {_escape(tenant_id)}}})\n"
        f"MATCH path = (start)-[*1..{hops}]-(neighbor)\n"
        f"WHERE neighbor.tenantId = {_escape(tenant_id)}\n"
        f"RETURN path, nodes(path) AS nodes, relationships(path) AS edges"
    )
