"""GraphSyncWorker Lambda handler.

Consumes domain events from SQS (via EventBridge) and translates them
into idempotent openCypher MERGE statements against the Neptune graph.

Entry point: handler()

Each SQS record body contains an EventBridge event envelope with:
- ``detail-type``: one of 15 supported domain event types
- ``detail``: event payload containing ``tenant_id`` and event-specific data

Returns ``batchItemFailures`` for partial batch retry on individual
message failures.

"""

import asyncio
import json
import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from neptune_client import (
    NeptuneClient,
    delete_edge,
    delete_vertex,
    is_valid_edge_label,
    merge_edge,
    merge_vertex,
    quote_edge_label,
)
from neptune_client.client import NeptuneClientError
from neptune_client.queries import _escape

from shared_utilities import background_middleware
from shared_utilities import entity_keys as ek
from shared_utilities.fifo_batch import FifoGroupGate

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Slow query thresholds. Traversal-style queries (MERGE,
# DELETE, MATCH) use the 200ms threshold; ANN / vector-search queries use the
# 300ms threshold. The GraphSyncWorker only writes (MERGE/DELETE), so 200ms is
# the typical threshold here, but we keep the ANN path explicit so the helper
# is reusable and accurate if vector-search queries are ever issued from this
# worker (e.g., dedupe checks).
SLOW_QUERY_TRAVERSAL_MS = 200
SLOW_QUERY_ANN_MS = 300

# Labels read back from the graph (via `type(r)`) are re-validated before being
# interpolated into a rewire query — defense-in-depth against an unexpected stored
# label. The rule lives in `neptune_client` and is IMPORTED rather than restated: this
# module used to carry its own `^[A-Za-z][A-Za-z0-9_]*$`, which — like the write-side
# pattern it was meant to mirror — excluded the hyphen. Two copies of one rule is how
# they drift, and the consequence here was worse than on the write side: a merge
# rewire silently DROPPED every kebab-case edge instead of failing, so merging two
# entities lost their participants and topics rather than moving them.

# Neptune client — built lazily from NEPTUNE_ENDPOINT / NEPTUNE_PORT.
_neptune_client: NeptuneClient | None = None

#: Statuses whose entities must have NO graph vertex: Trash and an in-progress purge
#: (mirrors ``domain.events.projection_state``; this Lambda has no domain layer).
_NO_VERTEX_STATUSES = frozenset({"deleted", "purging"})

#: Opt-in: set to ``1`` by a stack that has given this worker read access to the entities
#: data table. Off by default so a deployment without that grant behaves as before rather
#: than failing every entity write on an ``AccessDenied``.
_CHECK_ENV = "GRAPH_SYNC_CHECK_ENTITY_STATE"

_entities_table: Any = None


def _entity_core(tenant_id: str, entity_id: str) -> dict[str, Any] | None:
    """The entity's ``CORE`` row, or ``None`` when absent."""
    global _entities_table  # noqa: PLW0603
    if _entities_table is None:
        import boto3

        _entities_table = boto3.resource("dynamodb").Table(ek.data_table_name())
    response = _entities_table.get_item(
        Key={"PK": ek.entity_pk(tenant_id, entity_id), "SK": ek.CORE}, ConsistentRead=True
    )
    return response.get("Item")


def _vertex_wanted(tenant_id: str, entity_id: str) -> bool:
    """Whether a late ``EntityCreated``/``EntityUpdated`` may (re)create the vertex.

    A purge removes the vertex and then deletes ``CORE``; an event that was queued
    before that and is processed after it would MERGE the vertex straight back, with
    nothing left to remove it. So the row is read first: absent, trashed or ``purging``
    means no vertex. Active only where the stack sets
    ``GRAPH_SYNC_CHECK_ENTITY_STATE=1`` (and so grants this worker the entities table);
    without it the worker behaves as before and the purge's projection verification
    catches a stray vertex and has it removed again.
    """
    if os.environ.get(_CHECK_ENV) != "1":
        return True
    core = _entity_core(tenant_id, entity_id)
    if core is None or core.get("status") in _NO_VERTEX_STATUSES:
        logger.info(
            "Skipping graph write for an entity that is gone, trashed or purging",
            extra={"tenant_id": tenant_id, "entity_id": entity_id},
        )
        return False
    return True


def _get_neptune_client() -> NeptuneClient:
    """Return a module-level NeptuneClient, creating it on first call."""
    global _neptune_client  # noqa: PLW0603
    if _neptune_client is None:
        _neptune_client = NeptuneClient.from_env()
    return _neptune_client


async def _execute_and_close(client: NeptuneClient, query: str, tenant_id: str) -> dict:
    """Execute one query and close the client's HTTP transport on the same loop.

    The handler calls :func:`asyncio.run` once **per record**, opening and
    closing a fresh event loop each time. An ``httpx.AsyncClient`` binds its
    transport to the loop it is first used on, so reusing the module-level
    client across ``asyncio.run`` calls makes every record after the first fail
    (the transport is bound to an already-closed loop). Closing the client here
    lets its lazy ``_client`` property rebuild the transport on the next loop —
    correctness over connection reuse, which is the right trade-off for this
    low-volume sync worker. The botocore SigV4 session on the client is retained.
    """
    try:
        return await client.execute_query(query, tenant_id=tenant_id)
    finally:
        await client.close()


def _run_query(
    query: str,
    tenant_id: str,
    *,
    threshold_ms: int = SLOW_QUERY_TRAVERSAL_MS,
) -> dict:
    """Execute an openCypher query synchronously via asyncio.

    Wraps the async NeptuneClient.execute_query for use in the
    synchronous Lambda handler context. Times each query and logs a warning
    when its duration exceeds the slow-query threshold.

    Args:
        query: openCypher statement to execute.
        tenant_id: Tenant identifier for isolation.
        threshold_ms: Slow-query threshold in milliseconds. Defaults to the
            traversal threshold (200ms). Pass ``SLOW_QUERY_ANN_MS`` for ANN /
            vector-search queries.
    """
    client = _get_neptune_client()
    start_ns = time.perf_counter_ns()
    try:
        return asyncio.run(_execute_and_close(client, query, tenant_id))
    finally:
        duration_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
        if duration_ms > threshold_ms:
            logger.warning(
                "Slow Neptune query detected",
                extra={
                    "duration_ms": duration_ms,
                    "threshold_ms": threshold_ms,
                    "tenant_id": tenant_id,
                    # Truncate to keep log size bounded
                    "query_preview": query[:500],
                },
            )


class MissingEdgeEndpointError(RuntimeError):
    """An edge MERGE matched no endpoint, so no edge was written.

    :func:`merge_edge` builds ``MATCH (a) MATCH (b) MERGE (a)-[r]->(b)``. When
    either endpoint vertex is absent the MATCH yields no rows, the MERGE never
    runs, and Neptune answers ``200`` with an empty result set. Treating that as
    success let one failed vertex write cascade into silently missing edges: an
    interview vertex rejected for its list-valued ``external_ids`` took all three
    of its relationships with it, and not one error line was emitted anywhere.

    Raising instead surfaces it as a batch item failure — the message is retried
    (the endpoint may simply be a moment behind) and, if it never resolves,
    becomes a visible DLQ message rather than silent data loss.
    """


def _vertex_properties(core: dict[str, Any]) -> dict[str, Any]:
    """Entity vertex properties from a CORE row, as EntityCreated/EntityUpdated carry them."""
    external = core.get("external_ids") or {}
    return {
        "id": core.get("entity_id", ""),
        "name": core.get("name", ""),
        "entity_type": core.get("entity_type_id", ""),
        "external_ids": [f"{k}:{v}" for k, v in external.items()]
        if isinstance(external, dict)
        else [],
    }


def _run_edge_merge(query: str, tenant_id: str, *, context: dict[str, Any]) -> None:
    """Run an edge MERGE and require that it actually matched both endpoints.

    ``merge_edge`` ends in ``RETURN r.id AS edge_id``, so an empty result set is
    the unambiguous signal that an endpoint was missing.
    """
    result = _run_query(query, tenant_id)
    records = result.get("results") if isinstance(result, dict) else None
    if not records:
        # An endpoint that is in Trash, being purged or gone has no vertex on purpose
        #: the edge is not wanted, so retrying it until it
        # dead-letters only blocks the queue. Restore re-sends the links.
        endpoints = [
            str(context[k]) for k in ("source_id", "target_id", "entity_id") if context.get(k)
        ]
        if os.environ.get(_CHECK_ENV) == "1":
            cores = {e: _entity_core(tenant_id, e) for e in endpoints}
            unwanted = [
                e
                for e, core in cores.items()
                if not core or core.get("status") in _NO_VERTEX_STATUSES
            ]
            if unwanted:
                logger.info(
                    "Skipping an edge whose endpoint is gone, trashed or purging",
                    extra={"tenant_id": tenant_id, "entity_ids": unwanted},
                )
                return
            # Every entity endpoint is live, so a vertex is merely behind (a restore
            # re-sends its links before its own EntityUpdated arrives). Rebuild the
            # vertex from CORE and try once more, instead of failing the record and
            # holding up the FIFO group for a visibility timeout.
            for core in cores.values():
                _run_query(merge_vertex("Entity", _vertex_properties(core), tenant_id), tenant_id)
            result = _run_query(query, tenant_id)
            if isinstance(result, dict) and result.get("results"):
                return
        raise MissingEdgeEndpointError(
            f"Edge MERGE matched no endpoint vertex — no edge was written: {context}"
        )


# Every domain event type supported by the GraphSyncWorker.
# Must stay in sync with infra/constants NeptuneGraph.GRAPH_SYNC_EVENT_TYPES.
GRAPH_SYNC_EVENT_TYPES: list[str] = [
    "AssetCreated",
    "AssetUpdated",
    "AssetPermanentlyDeleted",
    "EntityCreated",
    "EntityUpdated",
    "EntityDeleted",
    "EntityMerged",
    "RelationshipCreated",
    "RelationshipUpdated",
    "RelationshipDeleted",
    "AssetRelationshipCreated",
    "AssetRelationshipDeleted",
    # Asset -> ASSET, from the ASSETS service. Near-identical names to the two above,
    # which are asset -> entity from the entities service. That similarity is how these
    # went unrouted: the assets domain published them, nothing subscribed, and the
    # relationship graph held no asset-to-asset edge while the Related tab list showed
    # them all along.
    "AssetRelationshipAdded",
    "AssetRelationshipRemoved",
    "CollectionMemberAdded",
    "CollectionMemberRemoved",
    "ComponentCreated",
    "ComponentDeleted",
]

# Event routing map: detail-type → handler method name.
# Handler methods are implemented below.
EVENT_HANDLER_MAP: dict[str, str] = {
    "AssetCreated": "_handle_asset_created",
    "AssetUpdated": "_handle_asset_updated",
    # Hard-purge (irreversible) removes the Asset vertex + its edges.
    # Soft-tombstone (AssetMovedToTrash) is reversible, so the vertex is retained until purge.
    "AssetPermanentlyDeleted": "_handle_asset_deleted",
    "EntityCreated": "_handle_entity_created",
    "EntityUpdated": "_handle_entity_updated",
    "EntityDeleted": "_handle_entity_deleted",
    "EntityMerged": "_handle_entity_merged",
    "RelationshipCreated": "_handle_relationship_created",
    "RelationshipUpdated": "_handle_relationship_updated",
    "RelationshipDeleted": "_handle_relationship_deleted",
    "AssetRelationshipCreated": "_handle_asset_relationship_created",
    "AssetRelationshipDeleted": "_handle_asset_relationship_deleted",
    # Asset -> ASSET, from the assets service. Distinct from the two above, which are
    # asset -> ENTITY from the entities service.
    "AssetRelationshipAdded": "_handle_asset_to_asset_relationship_added",
    "AssetRelationshipRemoved": "_handle_asset_to_asset_relationship_removed",
    "CollectionMemberAdded": "_handle_collection_member_added",
    "CollectionMemberRemoved": "_handle_collection_member_removed",
    "ComponentCreated": "_handle_component_created",
    "ComponentDeleted": "_handle_component_deleted",
}


def _validate_event_envelope(body: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Validate EventBridge envelope structure and extract required fields.

    Args:
        body: Parsed JSON body from SQS record (EventBridge envelope).

    Returns:
        Tuple of (detail_type, detail, tenant_id).

    Raises:
        ValueError: If required fields are missing or invalid.
    """
    detail_type = body.get("detail-type")
    if not detail_type:
        raise ValueError("Missing required field 'detail-type' in event envelope")

    detail = body.get("detail")
    if not isinstance(detail, dict):
        raise ValueError("Missing or invalid 'detail' field in event envelope")

    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError("Missing required field 'tenant_id' in event detail")

    return detail_type, detail, tenant_id


def _route_event(detail_type: str, detail: dict[str, Any]) -> None:
    """Route an event to the appropriate handler method by detail-type.

    Args:
        detail_type: The EventBridge detail-type string.
        detail: The event detail payload.

    Raises:
        ValueError: If the detail-type is not a supported event type.
    """
    handler_name = EVENT_HANDLER_MAP.get(detail_type)
    if handler_name is None:
        raise ValueError(
            f"Unsupported event type '{detail_type}'. Supported types: {GRAPH_SYNC_EVENT_TYPES}"
        )

    handler_fn = globals().get(handler_name)
    if handler_fn is None:
        raise NotImplementedError(
            f"Handler '{handler_name}' for event type '{detail_type}' is not yet implemented"
        )

    handler_fn(detail)


# ---------------------------------------------------------------------------
# Event handler stubs — full implementations to follow
# ---------------------------------------------------------------------------


def _asset_display_name(detail: dict[str, Any]) -> str:
    """The asset's display name, wherever the producer put it.

    ``AssetCreated`` carries the display name as ``title`` (the assets domain's
    field), while this worker historically read ``name`` — the producer emitted
    the value and the consumer discarded it, so every Asset vertex projected
    before this ladder stored ``name: ""`` and the graph modal rendered
    "Untitled" against real filenames. Observed on a dev environment, where all six linked
    assets rendered as "Untitled" while the asset list API showed their real
    filenames. Title first (the producing domain's spelling), then ``name`` for
    any older or hand-built envelope.
    """
    return str(detail.get("title") or detail.get("name") or "")


def _handle_asset_created(detail: dict[str, Any]) -> None:
    """MERGE Asset vertex with id, tenant_id, name, asset_type, mime_type."""
    tenant_id = detail["tenant_id"]
    properties = {
        "id": detail["asset_id"],
        "name": _asset_display_name(detail),
        "asset_type": detail.get("asset_type", ""),
        "mime_type": detail.get("mime_type", ""),
    }
    query = merge_vertex("Asset", properties, tenant_id)
    _run_query(query, tenant_id)


def _handle_asset_updated(detail: dict[str, Any]) -> None:
    """MERGE Asset vertex with updated properties."""
    tenant_id = detail["tenant_id"]
    properties: dict[str, Any] = {"id": detail["asset_id"]}
    # The display name rides the same title-then-name ladder as AssetCreated. Keyed on the
    # KEY being present, not on the value being truthy: an event carrying `title: ""` is an
    # intentional clear and must reach the vertex, while an event omitting it must not.
    if "title" in detail or "name" in detail:
        properties["name"] = _asset_display_name(detail)
    # Include any updated fields present in the event detail
    for field in ("asset_type", "mime_type"):
        if field in detail:
            properties[field] = detail[field]
    query = merge_vertex("Asset", properties, tenant_id)
    _run_query(query, tenant_id)


def _handle_asset_deleted(detail: dict[str, Any]) -> None:
    """DELETE Asset vertex and all connected edges."""
    tenant_id = detail["tenant_id"]
    query = delete_vertex(detail["asset_id"], tenant_id)
    _run_query(query, tenant_id)


def _handle_entity_created(detail: dict[str, Any]) -> None:
    """MERGE Entity vertex with id, tenant_id, name, entity_type, external_ids.

    ``external_ids`` arrives as a list of ``"source:value"`` strings and is
    handed to the query builder as-is: that layer encodes it to the framed
    delimited scalar Neptune can actually store, and omits the
    property when the list is empty. It must NOT be special-cased here — the
    previous guard skipped only the empty list, so the first entity that carried
    a real external id still 400'd and never reached the graph at all.
    """
    tenant_id = detail["tenant_id"]
    if not _vertex_wanted(tenant_id, detail["entity_id"]):
        return
    properties: dict[str, Any] = {
        "id": detail["entity_id"],
        "name": detail.get("name", ""),
        "entity_type": detail.get("entity_type", ""),
        "external_ids": detail.get("external_ids") or [],
    }
    query = merge_vertex("Entity", properties, tenant_id)
    _run_query(query, tenant_id)


def _handle_entity_updated(detail: dict[str, Any]) -> None:
    """MERGE Entity vertex with updated properties."""
    tenant_id = detail["tenant_id"]
    if not _vertex_wanted(tenant_id, detail["entity_id"]):
        return
    properties: dict[str, Any] = {"id": detail["entity_id"]}
    # Include any updated fields present in the event detail. external_ids is
    # forwarded unchanged when supplied — encoding and the omit-when-empty rule
    # belong to the query builder (see _handle_entity_created).
    for field in ("name", "entity_type", "external_ids"):
        if field in detail:
            properties[field] = detail[field]
    query = merge_vertex("Entity", properties, tenant_id)
    _run_query(query, tenant_id)


def _handle_entity_deleted(detail: dict[str, Any]) -> None:
    """DELETE Entity vertex and all connected edges."""
    tenant_id = detail["tenant_id"]
    query = delete_vertex(detail["entity_id"], tenant_id)
    _run_query(query, tenant_id)


def _handle_entity_merged(detail: dict[str, Any]) -> None:
    """Rewire all edges from the merged vertex to canonical (label-preserving), then delete.

    openCypher cannot ``CREATE`` a relationship with a *dynamic* type, so we
    first discover the distinct edge labels on the merged vertex (per direction)
    and then run one rewire per label with the label as a literal — this keeps
    **typed** relationships (``memberOf``, ``appearsIn``, …) intact instead of
    flattening them all to ``RELATED_TO``. Steps:

    1. For each distinct outgoing label: copy ``merged-[:L]->other`` to
       ``canonical-[:L]->other`` (same edge properties) and delete the original.
    2. Same for incoming edges.
    3. DETACH DELETE the merged vertex.

    Idempotent: a 4xx (merged vertex already gone) is treated as a no-op.
    """
    tenant_id = detail["tenant_id"]
    canonical_id = detail["canonical_entity_id"]
    merged_id = detail["merged_entity_id"]

    try:
        for label in _distinct_edge_labels(merged_id, tenant_id, outgoing=True):
            _run_query(
                _rewire_query(merged_id, canonical_id, tenant_id, label, outgoing=True),
                tenant_id,
            )
        for label in _distinct_edge_labels(merged_id, tenant_id, outgoing=False):
            _run_query(
                _rewire_query(merged_id, canonical_id, tenant_id, label, outgoing=False),
                tenant_id,
            )
        _run_query(delete_vertex(merged_id, tenant_id), tenant_id)
    except NeptuneClientError as e:
        # A 4xx (e.g. the merged vertex no longer exists) means the merge was
        # already applied — log and treat as an idempotent no-op.
        if e.status_code and 400 <= e.status_code < 500:
            logger.warning(
                "Merged vertex may not exist — treating as no-op for idempotency",
                extra={
                    "merged_id": merged_id,
                    "canonical_id": canonical_id,
                    "tenant_id": tenant_id,
                    "error": str(e),
                },
            )
        else:
            raise


def _distinct_edge_labels(merged_id: str, tenant_id: str, *, outgoing: bool) -> list[str]:
    """Return the distinct edge labels on the merged vertex for one direction.

    Labels come from the graph (validated on write) but are re-checked against a
    safe-identifier pattern before being interpolated into a rewire query, as
    defense-in-depth. Returns ``[]`` if the result is not a parseable record set.
    """
    if outgoing:
        pattern = (
            f"MATCH (merged {{id: {_escape(merged_id)}, tenantId: {_escape(tenant_id)}}})-[r]->()"
        )
    else:
        pattern = (
            f"MATCH ()-[r]->(merged {{id: {_escape(merged_id)}, tenantId: {_escape(tenant_id)}}})"
        )
    result = _run_query(f"{pattern}\nRETURN DISTINCT type(r) AS label", tenant_id)

    records = result.get("results", []) if isinstance(result, dict) else []
    if not isinstance(records, list):
        return []
    labels: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        label = record.get("label")
        if isinstance(label, str) and is_valid_edge_label(label):
            labels.append(label)
    return labels


def _rewire_query(
    merged_id: str, canonical_id: str, tenant_id: str, label: str, *, outgoing: bool
) -> str:
    """Build a label-preserving rewire query for one edge label + direction.

    ``label`` is validated by :func:`is_valid_edge_label` before interpolation, then
    backtick-quoted by :func:`quote_edge_label` — a hyphenated label is a parse error
    unquoted, which is what kept `has-participant` out of the graph entirely. The
    ``WHERE other.id <> canonical`` guard avoids creating self-loops when an edge
    already pointed at the canonical vertex.
    """
    merged_match = f"(merged {{id: {_escape(merged_id)}, tenantId: {_escape(tenant_id)}}})"
    canonical_match = f"(canonical {{id: {_escape(canonical_id)}, tenantId: {_escape(tenant_id)}}})"
    quoted = quote_edge_label(label)
    if outgoing:
        return (
            f"MATCH {merged_match}-[r:{quoted}]->(other)\n"
            f"MATCH {canonical_match}\n"
            f"WHERE other.id <> {_escape(canonical_id)}\n"
            f"CREATE (canonical)-[new_r:{quoted}]->(other)\n"
            f"SET new_r = properties(r)\n"
            f"DELETE r"
        )
    return (
        f"MATCH (other)-[r:{quoted}]->{merged_match}\n"
        f"MATCH {canonical_match}\n"
        f"WHERE other.id <> {_escape(canonical_id)}\n"
        f"CREATE (other)-[new_r:{quoted}]->(canonical)\n"
        f"SET new_r = properties(r)\n"
        f"DELETE r"
    )


def _handle_relationship_created(detail: dict[str, Any]) -> None:
    """MERGE a typed entity→entity edge with confidence property.

    Creates or updates the edge between two entities with the confidence score and
    edge metadata. Keyed on ``relationship_id`` (see
    :func:`_handle_asset_relationship_created`), so two links between one pair that
    differ by time anchor — two stints at one organisation — are two edges, as they
    are two rows.
    """
    tenant_id = detail["tenant_id"]
    edge_label = detail.get("relationship_type", "RELATED_TO")
    properties: dict[str, Any] = {
        "id": detail["relationship_id"],
        "confidence": detail.get("confidence", 1.0),
    }
    if "created_by" in detail:
        properties["created_by"] = detail["created_by"]
    # The TIME ANCHOR. `graph_contract` exposes `startDate`/`endDate` per edge and
    # the renderer needs them (DESIGN's dashed-violet stroke, and the range column
    # in the Graph Modal's list rendering) — but nothing wrote them, so the read
    # side was looking for properties that never existed and every real edge
    # reported `startDate: null`. Same shape of defect as the asset title this
    # worker used to discard: the read plane was right, the write dropped the data.
    #
    # Written with the property names the read ladder tries FIRST, and only when
    # present, so an edge with no anchor keeps no empty keys.
    for prop, key in (("start_date", "start_date"), ("end_date", "end_date")):
        value = detail.get(key)
        if isinstance(value, str) and value.strip():
            properties[prop] = value.strip()

    query = merge_edge(
        from_id=detail["source_id"],
        to_id=detail["target_id"],
        label=edge_label,
        properties=properties,
        tenant_id=tenant_id,
        key_on_id=True,
    )
    _run_edge_merge(
        query,
        tenant_id,
        context={
            "relationship_id": detail["relationship_id"],
            "relationship_type": edge_label,
            "source_id": detail["source_id"],
            "target_id": detail["target_id"],
        },
    )


def _handle_relationship_updated(detail: dict[str, Any]) -> None:
    """Re-MERGE an open-identity link's edge by id with its new properties.

    ``RelationshipUpdated`` names the same ``relationship_id`` as the
    create, so the id-keyed MERGE finds the existing edge and overwrites its
    properties. An asset-sourced link (``source_type == "asset"``) merges through
    the asset handler, whose properties never include the calendar anchor.
    """
    # A null confidence means "not stated", which the create handlers read as absent.
    shaped = {k: v for k, v in detail.items() if not (k == "confidence" and v is None)}
    if str(detail.get("source_type") or "") == "asset":
        _handle_asset_relationship_created(
            {**shaped, "asset_id": detail["source_id"], "entity_id": detail["target_id"]}
        )
        return
    _handle_relationship_created(shaped)


def _handle_relationship_deleted(detail: dict[str, Any]) -> None:
    """DELETE edge by id and tenant_id."""
    tenant_id = detail["tenant_id"]
    query = delete_edge(detail["relationship_id"], tenant_id)
    _run_query(query, tenant_id)


def _handle_asset_relationship_created(detail: dict[str, Any]) -> None:
    """MERGE edge between Asset and Entity.

    Creates or updates an edge connecting an Asset vertex to an Entity vertex.
    The edge label is determined by the relationship_type field (defaults to ABOUT).

    Keyed on ``relationship_id`` so the graph holds one edge per system-of-record
    row and the id-based delete removes exactly that edge. The Entity Service
    derives the id from the link's identity, so a replayed link is the same row and
    therefore the same edge.
    """
    tenant_id = detail["tenant_id"]
    edge_label = detail.get("relationship_type", "ABOUT")
    properties: dict[str, Any] = {
        "id": detail["relationship_id"],
    }
    if "confidence" in detail:
        properties["confidence"] = detail["confidence"]

    query = merge_edge(
        from_id=detail["asset_id"],
        to_id=detail["entity_id"],
        label=edge_label,
        properties=properties,
        tenant_id=tenant_id,
        key_on_id=True,
    )
    _run_edge_merge(
        query,
        tenant_id,
        context={
            "relationship_id": detail["relationship_id"],
            "relationship_type": edge_label,
            "asset_id": detail["asset_id"],
            "entity_id": detail["entity_id"],
        },
    )


def _handle_asset_relationship_deleted(detail: dict[str, Any]) -> None:
    """DELETE asset relationship edge by id and tenant_id."""
    tenant_id = detail["tenant_id"]
    query = delete_edge(detail["relationship_id"], tenant_id)
    _run_query(query, tenant_id)


def _handle_asset_to_asset_relationship_removed(detail: dict[str, Any]) -> None:
    """DELETE an asset→asset edge by its minted id.

    The assets route resolves exactly one ``relationship_id`` and refuses an
    ambiguous delete, so this removes precisely the edge that went away rather than
    every edge of that type between the pair.
    """
    tenant_id = detail["tenant_id"]
    _run_query(delete_edge(detail["relationship_id"], tenant_id), tenant_id)


def _handle_asset_to_asset_relationship_added(detail: dict[str, Any]) -> None:
    """MERGE an edge between two Assets.

    Distinct from :func:`_handle_asset_relationship_created`, which joins an Asset to
    an ENTITY from the entities service. This one is the ASSETS service's cross-asset
    relationship — ``DERIVED_FROM``, ``MEMBER_OF`` and friends.

    These events were published and never subscribed to, so the relationship graph
    contained no asset-to-asset edge at all while the Related tab list, which reads
    the DynamoDB rows directly, showed them. The two near-identical detail-type names
    (``…Created`` for asset→entity, ``…Added`` for asset→asset) are how that survived.

    Keyed on the minted ``relationship_id`` rather than on ``(source, target, type)``:
    a ``multi_instance`` type such as ``DERIVED_FROM`` legitimately has several edges
    between one pair — four crops of one photo are four revocable relationships — and
    keying on the triple would collapse them into one line. (This docstring said so
    before the query did: ``merge_edge`` merged on the triple until ``key_on_id``
    existed, so the four crops were one edge naming only the last crop's id.)
    """
    tenant_id = detail["tenant_id"]
    edge_label = detail.get("type") or "RELATED_TO"
    properties: dict[str, Any] = {"id": detail["relationship_id"]}

    query = merge_edge(
        from_id=detail["source_asset_id"],
        to_id=detail["target_asset_id"],
        label=edge_label,
        properties=properties,
        tenant_id=tenant_id,
        key_on_id=True,
    )
    _run_edge_merge(
        query,
        tenant_id,
        context={
            "relationship_id": detail["relationship_id"],
            "relationship_type": edge_label,
            "source_asset_id": detail["source_asset_id"],
            "target_asset_id": detail["target_asset_id"],
        },
    )


def _handle_collection_member_added(detail: dict[str, Any]) -> None:
    """MERGE CONTAINS edge between a Collection and a member (Entity/Asset).

    Creates or updates a CONTAINS edge from the collection vertex to the
    member vertex with edge metadata.
    """
    tenant_id = detail["tenant_id"]
    properties: dict[str, Any] = {
        "id": detail.get("membership_id", f"{detail['collection_id']}_{detail['member_id']}"),
    }
    if "added_by" in detail:
        properties["added_by"] = detail["added_by"]

    query = merge_edge(
        from_id=detail["collection_id"],
        to_id=detail["member_id"],
        label="CONTAINS",
        properties=properties,
        tenant_id=tenant_id,
    )
    _run_edge_merge(
        query,
        tenant_id,
        context={
            "collection_id": detail["collection_id"],
            "member_id": detail["member_id"],
        },
    )


def _handle_collection_member_removed(detail: dict[str, Any]) -> None:
    """DELETE CONTAINS edge between a Collection and a member.

    Removes the CONTAINS edge by its id and tenant_id.
    """
    tenant_id = detail["tenant_id"]
    edge_id = detail.get("membership_id", f"{detail['collection_id']}_{detail['member_id']}")
    query = delete_edge(edge_id, tenant_id)
    _run_query(query, tenant_id)


def _handle_component_created(detail: dict[str, Any]) -> None:
    """MERGE Component vertex with id and tenant_id."""
    tenant_id = detail["tenant_id"]
    properties: dict[str, Any] = {"id": detail["component_id"]}
    # Include optional component properties if present
    for field in ("name", "component_type", "mime_type"):
        if field in detail:
            properties[field] = detail[field]
    query = merge_vertex("Component", properties, tenant_id)
    _run_query(query, tenant_id)


def _handle_component_deleted(detail: dict[str, Any]) -> None:
    """DELETE Component vertex and all connected edges."""
    tenant_id = detail["tenant_id"]
    query = delete_vertex(detail["component_id"], tenant_id)
    _run_query(query, tenant_id)


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@tracer.capture_method
def _process_record(record: dict[str, Any]) -> None:
    """Process a single SQS record containing an EventBridge event envelope.

    Emits the ``ProcessingDuration`` CloudWatch metric (in milliseconds) for
    every record regardless of outcome. The metric is
    emitted in a ``finally`` block so failed records are also represented in
    the latency distribution.

    Args:
        record: Raw SQS record dict from the event payload.

    Raises:
        json.JSONDecodeError: If the record body is not valid JSON.
        ValueError: If required fields are missing.
        NotImplementedError: If the event handler is not yet implemented.
    """
    start_ns = time.perf_counter_ns()
    try:
        body_raw = record.get("body", "")
        body = json.loads(body_raw)

        detail_type, detail, tenant_id = _validate_event_envelope(body)

        logger.info(
            "Processing graph sync event",
            extra={
                "detail_type": detail_type,
                "tenant_id": tenant_id,
                "event_id": body.get("id", "unknown"),
            },
        )

        _route_event(detail_type, detail)
    finally:
        duration_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
        metrics.add_metric(
            name="ProcessingDuration",
            unit=MetricUnit.Milliseconds,
            value=duration_ms,
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch handler for graph sync events.

    Processes up to 10 SQS records per invocation. Each record contains
    an EventBridge event payload with a domain event (e.g., EntityCreated).

    Returns batchItemFailures for partial retry on individual message failures.
    Successfully processed messages are removed from the queue automatically.
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    processed_count = 0

    # FIFO: after a record fails, every later record of its message group must
    # fail too, or Lambda deletes them and the group is applied out of order.
    gate = FifoGroupGate()
    for record in records:
        message_id = record.get("messageId", "")
        if gate.blocked(record):
            batch_item_failures.append({"itemIdentifier": message_id})
            continue
        try:
            _process_record(record)
            processed_count += 1

        except json.JSONDecodeError as e:
            logger.error(
                "Malformed JSON in SQS record body",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                    "body_preview": record.get("body", "")[:200],
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})

        except ValueError as e:
            logger.error(
                "Invalid event structure — missing required fields",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                    "body_preview": record.get("body", "")[:200],
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})

        except NotImplementedError as e:
            logger.error(
                "Event handler not yet implemented",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})

        except Exception as e:
            logger.exception(
                "Unexpected error processing graph sync event",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                },
            )
            gate.fail(record)
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="EventsProcessed", unit=MetricUnit.Count, value=processed_count)
    metrics.add_metric(name="EventsFailed", unit=MetricUnit.Count, value=len(batch_item_failures))

    logger.info(
        "Graph sync batch processing complete",
        extra={
            "total_records": len(records),
            "processed": processed_count,
            "failures": len(batch_item_failures),
        },
    )

    return {"batchItemFailures": batch_item_failures}
