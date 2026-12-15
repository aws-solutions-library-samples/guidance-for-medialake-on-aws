---
type: Domain Topic
title: Entities graph and vector projections
description: How the entity graph in Neptune is synchronised and traversed, how identity resolution proposes merges, how lineage events are projected, and what the graph read route returns.
status: draft
owners:
- media-platform
sources:
- id: graph-sync-handler
  title: backend/src/entities/workers/graph_sync/handler.py
  resource: ../../../backend/src/entities/workers/graph_sync/handler.py
- id: graph-sync-mapper
  title: backend/src/entities/workers/graph_sync/mapper.py
  resource: ../../../backend/src/entities/workers/graph_sync/mapper.py
- id: identity-resolution-handler
  title: backend/src/entities/workers/identity_resolution/handler.py
  resource: ../../../backend/src/entities/workers/identity_resolution/handler.py
- id: identity-resolution-resolver
  title: backend/src/entities/workers/identity_resolution/resolver.py
  resource: ../../../backend/src/entities/workers/identity_resolution/resolver.py
- id: lineage-projector-handler
  title: backend/src/entities/workers/lineage_projector/handler.py
  resource: ../../../backend/src/entities/workers/lineage_projector/handler.py
- id: lineage-projector
  title: backend/src/entities/workers/lineage_projector/projector.py
  resource: ../../../backend/src/entities/workers/lineage_projector/projector.py
- id: graph-gateway
  title: backend/src/entities/infra/graph_gateway.py
  resource: ../../../backend/src/entities/infra/graph_gateway.py
- id: graph-contract
  title: backend/src/entities/domain/graph_contract.py
  resource: ../../../backend/src/entities/domain/graph_contract.py
- id: get-entity-graph
  title: backend/src/entities/api/routes/get_entity_graph.py
  resource: ../../../backend/src/entities/api/routes/get_entity_graph.py
- id: graph-common
  title: backend/src/entities/api/routes/graph_common.py
  resource: ../../../backend/src/entities/api/routes/graph_common.py
- id: neptune-constants
  title: infra/constants/_services/neptune.py
  resource: ../../../infra/constants/_services/neptune.py
- id: graph-platform
  title: infra/constructs/data/neptune/graph_platform.py
  resource: ../../../infra/constructs/data/neptune/graph_platform.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
- id: graph-schema-test
  title: contracts/tests/test_entity_graph_schema.py
  resource: ../../../contracts/tests/test_entity_graph_schema.py
---

# Entities graph and vector projections

## Overview

The DynamoDB tables are the system of record. A Neptune Database Serverless cluster holds a graph
projection of entities, assets, collections and run lineage, queried with openCypher over HTTPS on port
8182 (SigV4, service `neptune-db`). Event-driven workers keep it current. The entity vectors used by
semantic search are the other projection (see [browse](browse.md)). The graph contract and the
projector inventory are in [the entity graph concept](../../concepts/entity-graph.md), and the stamp
model that lineage projects is in [provenance](../../concepts/provenance.md).

Lambdas receive `NEPTUNE_ENDPOINT` and `NEPTUNE_PORT`: the writer endpoint where they write, and the read
endpoint (the reader endpoint where the environment's `neptune` sizing routes reads there) where they only
read.

## Rules and behaviour

```mermaid
flowchart LR
    Bus{{App event bus}} -- "graph-sync event types" --> GSQ[graph-sync FIFO queue]
    GSQ --> GS[graph_sync]
    Bus -- EntityCreated --> IRQ[identity-resolution FIFO queue]
    IRQ --> IR[identity_resolution]
    IR -- "merge or review proposal" --> RQ[review queue]
    Bus -- "lineage event types" --> LPQ[lineage-projector queue]
    LPQ --> LP[lineage_projector]
    GS --> NW[(Neptune writer)]
    LP --> NW
    IR -. structural match .-> NR[(Neptune read endpoint)]
    IR -. keyword match .-> ES[(entity search projection)]
    GraphRoute[Graph read routes] -.-> NR
```

The diagram shows which events feed which graph worker, and the stores each worker and reader uses.

### Graph sync

`graph_sync` mirrors domain events into the graph.

- **Routing.** One EventsV2 FIFO subscriber matches the sources `media-lake.entities`,
  `media-lake.assets` and `media-lake.collections` and the detail types in
  `NeptuneGraph.GRAPH_SYNC_EVENT_TYPES`. It delivers to a FIFO queue with the event's `EventGroupId` as
  the message group, one per aggregate, so a poison event holds only its own entity, asset or
  collection. Where the Region has no EventsV2, a classic rule targets the same queue with the single
  group `graph-sync`. The queue redrives after 3 receives into a dead-letter queue, and the Lambda takes
  batches of 10.
- **Handled types.** `AssetCreated`, `AssetUpdated`, `AssetPermanentlyDeleted`, `EntityCreated`,
  `EntityUpdated`, `EntityDeleted`, `EntityMerged`, `RelationshipCreated`, `RelationshipDeleted`,
  `AssetRelationshipCreated`, `AssetRelationshipDeleted`, `AssetRelationshipAdded`,
  `AssetRelationshipRemoved`, `ComponentCreated` and `ComponentDeleted`. Collection membership is not a
  graph edge, and no `CollectionMember*` event exists. The handler's `EVENT_HANDLER_MAP` mirrors the infrastructure list. An unmapped type
  raises `ValueError`, which becomes a batch item failure. `FifoGroupGate` fails every later record of a
  failed record's group in the batch, so a group is never applied out of order.
- **Vertices.** Vertex events `MERGE` on `id` and `tenantId`. Delete events remove the vertex and its
  edges. `AssetPermanentlyDeleted` is the only asset removal. Moving an asset to Trash keeps its
  vertex. Asset names come from `title`, then `name`.
- **Edges keyed on the row id.** Entity to entity, asset to entity and asset to asset edges merge with
  `key_on_id`, so one relationship row is one edge. Two links between the same pair stay two edges, and
  an id-based delete removes exactly one. `RelationshipCreated` writes `start_date` and `end_date` when
  present, which become `startDate` and `endDate` in the graph contract.
- **No silent missing edges.** Every edge merge returns `r.id`. An empty result means an endpoint vertex
  is missing, and the worker raises `MissingEdgeEndpointError`. SQS retries the message until the vertex
  exists, and after the retries it reaches the dead-letter queue.
- **Merge rewire.** `EntityMerged` reads the merged vertex's distinct edge labels in each direction.
  Each label is validated with `is_valid_edge_label` and quoted. The worker copies each edge to the
  surviving vertex with its properties, skips edges that already point at it, and then detach-deletes the
  merged vertex. A Neptune 4xx counts as already applied.

### Identity resolution

`identity_resolution` consumes `EntityCreated` only and skips other types. It proposes merges and never
performs one. It runs through its own FIFO queue, grouped per entity, and the Lambda reads through the
Neptune read endpoint.

1. **Keyword pass.** A `multi_match` over `name^2`, `aliases` and `external_id_values`, filtered by tenant,
   returns at most 20 candidates and excludes the new entity. It reads the tenant's `entities_{t}_read`
   alias. A missing index means no candidates.
2. **Structural pass.** Each candidate scores `shared_ext_ids * 0.4 + shared_edges * 0.3 + proximity * 0.3`.
   Proximity is `1 / hops` for the shortest path of at most 3 hops. A Neptune 4xx reduces the pass to no
   structural scores and emits `StructuralMatchDegraded`. Other errors propagate and SQS retries the
   message.
3. **Name similarity.** Each candidate also gets a name-similarity score. Candidates of a different
   `entity_type` are skipped. A candidate the structural pass did not score is still added when its
   similarity is above zero.
4. **Decision.** A top structural `combined_score` of at least 0.85 enqueues a message with
   `proposed_action: "merge"`. Otherwise, when the larger of the combined score and the name similarity is
   at least 0.60, it enqueues `proposed_action: "review"`. Otherwise nothing happens. Name similarity can
   lead to a review and never to a merge proposal.

Both outcomes are SQS sends to `REVIEW_QUEUE_URL`, the standard queue
`entities-identity-resolution-review`. The worker publishes no `EntityMerged` and writes no row.
`POST /entities/{id}/merge` is the only merge writer. No code in this repository consumes the review
queue, so proposals wait there.

### Lineage projection

`lineage_projector` maps each detail type in `EVENT_PROJECTORS` to a pure function in `projector.py`. A
function turns the event's detail into an ordered list of openCypher `MERGE` statements, and the handler runs
them on the writer endpoint. The types are `NodeRunStarted`, `NodeRunCompleted`, `ExecutionStarted`,
`ExecutionCompleted`, `ExecutionFailed`, `AssetMetadataUpdated`, `EntityMetadataUpdated`,
`MetadataAliasUpdated`, `RepresentationRegistered`, `ModelInvoked`, `EmbeddingSetReady` and `EntityCreated`.
Four rules deliver them to one queue with a maximum Lambda concurrency of 50: node runs, pipeline
executions, `ModelInvoked`, and the scope-owner events.

- **Order-tolerant and idempotent.** Vertex ids are deterministic (`domain.lineage_ids`). Edge ids are
  derived from the endpoints and label. Every vertex that an edge references is merged as a stub first. A
  `Completed` event that arrives before its `Started`, or a redelivered event, converges on the same
  graph. `ExecutionStarted` sets no `status`, so a late start cannot overwrite a terminal status.
- **Unverified writes project nothing.** A metadata event with no `created_by_run_id` (a human write) or
  with `provenance_verified: false` produces no statements. A segment-grain version is keyed on its asset.
- **Cost on `USED_MODEL` edges.** Each edge stores `cost_amount` (a decimal string) and `cost_pico` (an
  integer at 1e-12 scale). An amount that is unparseable, out of range, or larger than a Neptune long is
  dropped and the edge is still written. Cost is never summed onto vertices.
- **Shared ownership of the `Entity` vertex.** `EntityCreated` reaches both graph workers. `graph_sync`
  owns the entity's own fields. The projector merges only `{id, stamp properties}` and the stamp's
  `GENERATED` and `CONTRIBUTED_BY` edges. Both merge on id, so arrival order does not matter.
- **Failures.** The handler requires `detail.tenant_id`. Every exception becomes a batch item failure. The
  handler does not inspect results and relies on the stub-first ordering. It emits `ProjectorLag` and
  `ProcessingDuration`. An alarm fires when the oldest queued message is more than 5 minutes old for 3
  periods.

### Graph read routes

`GET /entities/{id}/graph` returns a closed payload (`graph.schema.json`) for one focus entity. It needs
`entities:read` and answers with `Cache-Control: private`.

- `depth` is 1 to 5 (default 3). `hops` is an accepted alias of `depth`, and `depth` wins when both are given. A value
  outside the range is a 400, never clamped. `relationshipTypes` is checked against the active `RELTYPE#`
  rows of the system and tenant partitions before any I/O.
- The route answers 404 for an absent or trashed entity, and calls the gateway's `get_entity_graph`.
- Nodes are keyed by domain id. A vertex with no domain id, or a label other than `Entity` or `Asset`, is
  dropped with its edges. This keeps `Representation` vertices and `HAS_REPRESENTATION` edges out of the
  payload. Nodes carry only `id`, `kind`, `subtype`, `title`, `tombstone` and `undisplayedEdgeCount`.
  There is no property bag, so `tenantId` never reaches the wire. An edge survives only when both
  endpoints do.
- A breadth-first walk from the focus enforces `MAX_GRAPH_NODES` (500) and the per-node `EDGE_PAGE_SIZE`
  (25) together. No node ships more than 25 incident edges, and each node reports how many it withheld.
  `truncation.nodes.total` is counted before the cap and the type filter. Output is sorted, so it is
  deterministic.
- `focus.present: false` means the entity exists and has never been projected. It is not an error.
- Every gateway method opens and closes the Neptune client inside one `asyncio.run`. `run_shortest_path`
  deepens one hop at a time up to 6 hops, applies the tenant predicate to every intermediate vertex, and
  stops with `ShortestPathBudgetExceededError` after 5 seconds.

`GET /entities/assets/{assetId}/graph` returns the neighbourhood of an asset for the relationship graph
modal. `depth` is 1 to 2 (default 1), and `kinds` is a comma-separated subset of `asset`, `entity` and
`segment`. An out-of-range depth or an unknown kind is a 400. Its nodes carry `id`, `kind`, `name` and
`properties`, and it is not governed by the closed schema.

`contracts/tests/test_entity_graph_schema.py` asserts that every object in the schema is closed, that no
node or edge has a `properties` or `tenantId` field, and that `backend/src/entities/domain/graph_schema.json`
is byte-identical to `contracts/entity-graph/graph.schema.json`.

## Interfaces

| Route | Permission |
|---|---|
| `GET /entities/{id}/graph` | `entities:read` |
| `GET /entities/assets/{assetId}/graph` | `entities:read` |
| `GET /entities/graph/model` | `entities:read` |
| `GET /entities/lineage/traverse`, `GET /entities/representations/{id}/provenance` | `assets:read` (see [metadata](metadata.md)) |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| Invalid `depth` or `relationshipTypes` | 400 | The parameter is malformed or out of range. |
| Absent entity | 404 | The entity does not exist or is in Trash. |

## Limits

| Limit | Value |
|---|---|
| Graph depth | 1 to 5, default 3 |
| Nodes per graph response | 500 |
| Edges per node | 25 |
| Shortest-path hops | 6, within 5 seconds |
| Identity-resolution candidates | 20 |
| Merge proposal threshold | Combined score 0.85 |
| Review proposal threshold | 0.60 |
| Lineage queue concurrency | 50 |
| Graph-sync queue receives before the dead-letter queue | 3 |

## Related

- [Overview](overview.md)
- [Browse and read plane](browse.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Entity graph](../../concepts/entity-graph.md)
- [Provenance](../../concepts/provenance.md)
