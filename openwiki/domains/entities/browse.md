---
type: Domain Topic
title: Entities browse, search and read plane
description: How entity lists, search, facets and field filters are served from the search projection, how the page read plane and the type catalogs are projected, and how semantic search works.
status: draft
owners:
- media-platform
sources:
- id: list-entities-route
  title: backend/src/entities/api/routes/list_entities.py
  resource: ../../../backend/src/entities/api/routes/list_entities.py
- id: entity-facets-route
  title: backend/src/entities/api/routes/entity_facets.py
  resource: ../../../backend/src/entities/api/routes/entity_facets.py
- id: entity-query
  title: backend/src/entities/api/routes/entity_query.py
  resource: ../../../backend/src/entities/api/routes/entity_query.py
- id: browse-cursor
  title: backend/src/entities/api/routes/browse_cursor.py
  resource: ../../../backend/src/entities/api/routes/browse_cursor.py
- id: search-gateway
  title: backend/src/entities/infra/search_gateway.py
  resource: ../../../backend/src/entities/infra/search_gateway.py
- id: metadata-fields
  title: backend/src/entities/domain/metadata_fields.py
  resource: ../../../backend/src/entities/domain/metadata_fields.py
- id: get-entity-route
  title: backend/src/entities/api/routes/get_entity.py
  resource: ../../../backend/src/entities/api/routes/get_entity.py
- id: context-summary-route
  title: backend/src/entities/api/routes/context_summary.py
  resource: ../../../backend/src/entities/api/routes/context_summary.py
- id: section-assets-route
  title: backend/src/entities/api/routes/section_assets.py
  resource: ../../../backend/src/entities/api/routes/section_assets.py
- id: section-relationships-route
  title: backend/src/entities/api/routes/section_relationships.py
  resource: ../../../backend/src/entities/api/routes/section_relationships.py
- id: list-entity-types-route
  title: backend/src/entities/api/routes/list_entity_types.py
  resource: ../../../backend/src/entities/api/routes/list_entity_types.py
- id: graph-schema-route
  title: backend/src/entities/api/routes/graph_schema.py
  resource: ../../../backend/src/entities/api/routes/graph_schema.py
- id: semantic-route
  title: backend/src/entities/api/routes/search_entities_semantic.py
  resource: ../../../backend/src/entities/api/routes/search_entities_semantic.py
- id: index-entities-logic
  title: backend/src/entities/workers/index_entities/logic.py
  resource: ../../../backend/src/entities/workers/index_entities/logic.py
- id: index-entities-models
  title: backend/src/entities/workers/index_entities/models.py
  resource: ../../../backend/src/entities/workers/index_entities/models.py
- id: project-read-plane-logic
  title: backend/src/entities/workers/project_read_plane/logic.py
  resource: ../../../backend/src/entities/workers/project_read_plane/logic.py
- id: project-schema-types-handler
  title: backend/src/entities/workers/project_schema_types/handler.py
  resource: ../../../backend/src/entities/workers/project_schema_types/handler.py
- id: embedding-handler
  title: backend/src/entities/workers/update_entity_embedding/handler.py
  resource: ../../../backend/src/entities/workers/update_entity_embedding/handler.py
- id: entity-vector-gateway
  title: backend/src/entities/infra/entity_vector_gateway.py
  resource: ../../../backend/src/entities/infra/entity_vector_gateway.py
- id: count-drift-handler
  title: backend/src/entities/workers/count_drift/handler.py
  resource: ../../../backend/src/entities/workers/count_drift/handler.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
---

# Entities browse, search and read plane

## Overview

DynamoDB holds each entity under its own partition and has no tenant-wide listing, so product
browse, search, facets and link counts read the tenant's `entities` content index in OpenSearch.
Workers project entities and links into that index from events. The projection is eventually
consistent with writes. Detail reads (`GET /entities/{id}`) go to DynamoDB.

## Rules and behaviour

### The projection workers

| Worker | Trigger | Projects |
|---|---|---|
| `index_entities` | `media-lake.entities` events `EntityCreated`, `EntityUpdated`, `EntityDeleted`, `EntityMerged`, `EntityTrashed`, `EntityRestored`, `EntityPurging`, `EntityPurged`, `EntityMetadataUpdated` and `MetadataAliasUpdated`, through the `entities-index` queue | Entity documents in the tenant's `entities` content index. |
| `project_read_plane` | Entity, relationship, schema and asset event families, through its own queue | Relationship documents, with display sub-documents for both endpoints, in the same index. |
| `project_schema_types` | Schema service block events, through its own queue | The `ENTITYTYPE#` and `RELTYPE#` catalog rows in `entities-control`. |
| `update_entity_embedding` | Entity lifecycle events, through the `entities-embedding` queue | One embedding per live entity. |

`index_entities`:

- Reconciles every event against the authoritative `CORE` row, never by event name. A live entity
  gets the full document. An entity in Trash gets a minimal document (name, type, `status`,
  `deleted_at`, `purge_at`, `created_by`). A purging or absent entity has its document deleted, and
  a late event cannot recreate it.
- Allocates the entity's next `doc_seq` (the `SEQ` row, see [data model](data-model.md)) before it
  reads `CORE`, and writes the document with that value as its OpenSearch external version. Of two
  overlapping rebuilds the later reader carries the higher `doc_seq` and wins. A write that meets a
  version conflict is stale and is dropped, not retried. The same value is stored in the document as
  `doc_seq`, which is how an event consumer orders entity documents.
- On `EntityMerged` it indexes both sides, so the loser stays queryable under
  `lifecycleState: merged` and the survivor reflects what it absorbed.
- Writes `name_sort` (the lowercased name) and `metadata_fields`, nested rows `{k, s, l, n, b}` for
  the scalar values of the entity type's own namespace. It reads the namespace from the type's catalog
  row. A failed catalog read fails the record, so SQS retries it, and no empty rows are indexed.
- Takes `EntityMetadataUpdated` and `MetadataAliasUpdated`, named by `resource_id`, so every value
  change reaches the rows.
- Parks a write whose tenant index does not exist yet, in a parked queue, instead of failing it. A late event for a tenant whose lifecycle row is `deleted` (set when the erasure begins) or
  whose entity rows are gone is dropped at INFO and its sequence row discarded. A missing index for
  any other tenant still parks. The read-plane projector (`projectreadplanefn`) drops a missing-index
  failure for a `deleted` tenant the same way; for any other tenant it still fails and retries. The
  Indexes domain deletes `entities_{t}` only after the entities erasure has acknowledged, so the
  lifecycle row is already `deleted` whenever the index is gone.

`project_read_plane`:

- `RelationshipCreated` and `AssetRelationshipCreated` read the forward `REL#` row and the endpoint
  truth, with an asset snapshot from the Assets API, and index the relationship document.
  `RelationshipDeleted` deletes it, tolerating a missing document.
- `EntityUpdated` and `EntityMetadataUpdated` rebuild the entity's display sub-document on each side.
  `EntityDeleted` and `EntityMerged` tombstone the display sub-documents and keep the snapshot,
  because relationship documents are never deleted on entity delete. The `REL#` rows are not repointed
  to the survivor on a merge, so the merged endpoint is tombstoned.
- A published entity-scope schema block, or a presentation edit that moves a display-role binding, re-resolves the presentation bindings and refreshes the
  display of every entity of that type. An asset-scope block refreshes the predicate field set and the
  snapshots of linked assets.
- A publish for a reserved partition (`SYSTEM`, `PLATFORM`, in any casing) is acknowledged without
  a sweep (`_skips_platform_partition`). The catalog seeder announces every shipped block under
  `SYSTEM`, no relationship document belongs to that partition, and `content_indexes.search`
  refuses it as a tenant, so a sweep would fail every delivery and dead-letter the event. A
  platform publish is not fanned out to real tenants here.
- `ContentIndexReconciled` with `trigger` `platform-publish`, which the Indexes domain emits for each
  tenant when it fans out a block published under `SYSTEM`, is how a tenant catches up after that
  publish. Family `assets` in state `active` refreshes that tenant's predicate field set and
  linked-asset snapshots. Family `entities` in state `active` re-displays the entities of every type
  the tenant resolves, its own types first and the shared platform types after, each slug once.
  Every other trigger is acknowledged and ignored, because the event is also published by every
  15-minute sweep and a tenant's own publish already reaches this worker. The event names no type
  and carries no timestamp, so these display sweeps are not ordered against the per-type
  presentation watermark and do not advance it. Other families, and runs that mapped nothing, are
  ignored. The rule (`ReadPlaneContentIndexReconciledRule`) is in
  `infra/stacks/entity_service_stack.py`.
- Asset events (`AssetMetadataUpdated`, `AssetReclassified`, `AssetRestoredFromTrash`,
  `RepresentationRegistered`) refresh the snapshot, predicates and search text of the edges an asset
  sources. `AssetMovedToTrash` and `AssetPermanentlyDeleted` tombstone the asset's snapshot and repoint the
  `primary_asset_id` of entities whose primary it was.
- A direct invocation rebuilds a tenant's whole read plane from the forward `REL#` rows, or
  reconciles `primary_asset_id` across the tenant.

`project_schema_types`:

- `BlockVersionPublished` with scope `entity` upserts the `ENTITYTYPE#` row and records the published
  major as resolvable. Scope `relationship` upserts the `RELTYPE#` row with the contract (source and
  target types, cardinality, reverse label, circularity, endpoint constraints) and records its
  major the same way, so a relationship row also carries `major_statuses` and `resolvable_major`.
  Other scopes are ignored.
- `BlockPresentationUpdated` for an entity scope block re-labels the `ENTITYTYPE#` row (title, subtitle and thumbnail pointers, plural, columns) without a new major.
- `BlockVersionDeprecated` and `BlockVersionArchived` demote that major on the entity-type row, or on
  the relationship-type row when the block is a relationship block. The view validator reads a
  relationship type's edge fields from its artifact at that row's `resolvable_major`.
  `resolvable_major` is the highest active major, otherwise the highest deprecated one.
- `BlockDeprecated` and `BlockArchived` remove the row from both prefixes, because those events carry
  no scope.
- The rule names every detail type that the worker consumes, so a missing name is a code error and not a
  silent gap.

### List and search

`GET /entities` serves two modes on one route.

- **Browse** (no `q`) reads the projection, most recently updated first (`updated_at` descending, then
  `entity_id` ascending), and pages with a signed cursor that carries both sort values.
- **Search** (`q` present) reads the tenant's read alias for matches over `name`, `aliases` and
  external ids. It is relevance-ranked unless `sort` is given.

Both exclude `deleted` and `purging` documents, and by default exclude `draft` and `merged` entities.
The route recognises `pageSize` (default 50, at most 100), `cursor`, `q`, `type`, `status`,
`identityKind`, `verificationState`, `lifecycleState`, `relationshipType`, `sort` and `field.<name>`.
Any other parameter is a 400, because returning an unfiltered list for a filter the route does not
implement would look like a filtered one. `lifecycleState` takes a comma-separated list, or `all`.

`relationshipType` makes the route resolve the relationship type's contract and limit results to its
target types and its target `identityKind` constraint, which serves the link picker. An unknown type
is a 404, never an unfiltered list.

An unavailable index answers 503 `SEARCH_UNAVAILABLE`.

### Field filters and sort

An entity type's own metadata fields can be filtered, sorted and counted before paging.

- `field.<name>=<value>` filters. Repeating a parameter ORs its values.
- `sort` is `[-]name`, `createdAt`, `updatedAt` or `field.<name>`. There is no sort by type, asset
  count or relationship count.
- A field query needs exactly one `type`. The route resolves the type's compiled capabilities, from the
  resolvable major recorded on the type catalog row (major 1 when none is recorded), and refuses with a
  400 naming a field that the schema does not mark filterable or sortable. An unreadable schema is 503
  `SCHEMA_UNAVAILABLE`.

### Facets

`GET /entities/facets` (`entities:read`) returns default-visible totals and per-type counts from one
size-zero aggregation. It excludes deleted, draft and merged entities and keeps rows with no
lifecycle state. A projection failure or an incomplete aggregation answers 503, never a zero that
looks authoritative. With `type`, it adds `fields`, which lists each filterable field's name, type,
flags and up to 50 value counts (a field's own selection does not narrow its own counts), and
`matching`.

### Detail, summary and sections

| Route | Content |
|---|---|
| `GET /entities/{id}` | The entity from DynamoDB, with `coreVersion`, trash fields, the resolved display image and live `assetCount` and `relationshipCount`. `?resolve=true` follows `mergedInto`. |
| `GET /entities/{id}/context-summary` | Counts per relationship type and direction and per asset type, ancestry chains from hierarchy relationship types, a server-evaluated action set, and the resolved view echo. `Cache-Control: private`, no `ETag`. |
| `GET /entities/{id}/sections/relationships` | One group of relationship rows for a (type, direction), paged from the read plane. Each row carries `createdBy`, the bare actor id, and `linkedBy`, which names it: the actor's type and its name. A pipeline's or an agent's name is the one it had when the link was written, with the run to open. A person's name is looked up when the row is read, by the entity service on its own identity (`backend/src/entities/infra/people_directory.py`, the `entity-service` ceiling's `users:list`), so a reader who may not list the tenant's users still sees who made the link; it is empty when the directory cannot name them. `linkedBy` is `null` for a link written before stamping. An optional `targetFields` query (comma-separated, at most 24 plain field names, a typed 400 otherwise) names fields of each linked entity to carry on its row as `counterpart.fields`; it holds only the names that have a scalar value, read from the linked entity's `metadata` in the same pass that reads its status (`backend/src/entities/api/routes/section_relationships.py`). A relationship table sends the names its `target` and `length` columns read. |
| `GET /entities/{id}/sections/assets` | Asset-link rows from the read plane, with `assetType` and `predicates` filters (at most 10 keys, scalar values). |
| `GET /entities/assets/{assetId}/relationships`, `GET /entities/assets/{assetId}/graph`, `GET /entities/assets/{assetId}/rollups` | The asset side: its links, its graph neighbourhood and who appears in it. |
| `GET /entities/types`, `GET /entities/relationship-types` | The type catalogs, system and tenant types merged. They need `entities:read`, not Schema permissions. |
| `GET /entities/graph/model` | The tenant's entity and relationship vocabularies with counts, for a query planner. Counts are null and `countsAvailable` is false when the read plane is down. |

Section routes take `pageSize` (default 25, at most 100; out of range is a 400, never clamped) and an
opaque cursor. They answer 404 for an absent or trashed entity. The context summary's actions
(`update`, `link`, `delete`) are false for an entity in Trash, a purging one and a merged one.

### Semantic search

`GET /entities/search/semantic` (`entities:read`) embeds `q` with Titan Text Embeddings V2
(1024 dimensions, normalized) and runs a k-NN search on the tenant's vectors in the
`entities-vectors-0001` index.

- `q` is required. `k` defaults to 10 and must be 1 to 1000, otherwise 400. A malformed Bedrock
  response is a 500.
- The tenant filter is inside the k-NN clause, so `k` counts the tenant's entities. The gateway also
  drops any hit whose document id lacks the `{tenant}:` prefix. The answer is one page, with
  `has_more` false, sorted by score. The route applies no lifecycle filter. Visibility depends on the
  embedding worker having removed the vectors of deleted and merged entities.

`update_entity_embedding`:

- For `EntityCreated` and `EntityUpdated` it re-reads the row with a consistent read and embeds
  `name`, `description` and `aliases`. The document id is `{tenant}:{entity}`.
- It skips Bedrock when the stored `text_hash` (model, width and text) matches. When only
  `entity_type_id` or `lifecycle_state` changed, it does a partial update without upsert.
- After indexing it re-reads the row and embeds again if the text changed in between. It makes at most 3
  passes, then fails the record so that SQS retries it.
- It removes the vector for a trashed, purging or merged-away entity, or one with no text.
  `EntityDeleted` deletes the vector. `EntityMerged` deletes the loser's vector and resyncs the survivor.
- The queue drives the Lambda with a maximum concurrency of 10.

### Count drift

Link counts are read from the projection. The daily `count_drift` worker compares them with the
authoritative `REL#` rows for a sample of entities per tenant and publishes `CountDrift` (see
[activity](activity.md)). Recovery is the read-plane rebuild.

### Batch read by id

`POST /entities/batch-get` takes `{entityIds: [...]}` (1 to 100 ids, else 400) and answers 200
with one summary per distinct id, in request order. It needs `entities:read` at the edge. It reads
the `CORE` rows with the repository's `batch_get`. Each summary has `result`:

| `result` | When | Fields |
|---|---|---|
| `found` | The caller may read the entity. | `entityId`, `entityTypeId`, `name`, `status`, `lifecycleState`, `mergedInto`, `trashed`, and the resolved art `thumbnail` and `thumbnailAssetType`. |
| `not_found` | No such entity in the tenant, or the entity is being purged. | `entityId` only. |
| `no_access` | The caller lacks `entities:read`, or the entity is in the trash and the caller lacks `entities:restore`. | `entityId` only. |

A caller without `entities:read` gets `no_access` for every id without any read, so it cannot
tell which ids exist. These are the visibility rules the [activity](activity.md) feed applies to
the entities it names. Collections hydrate entity items through this route, in chunks of 100.

## Interfaces

| Route | Permission |
|---|---|
| `GET /entities`, `GET /entities/facets`, `GET /entities/types`, `GET /entities/relationship-types`, `GET /entities/graph/model` | `entities:read` |
| `GET /entities/{id}`, `GET /entities/{id}/context-summary`, `GET /entities/{id}/sections/relationships`, `GET /entities/{id}/sections/assets` | `entities:read` |
| `GET /entities/search/semantic` | `entities:read` |
| `POST /entities/batch-get` | `entities:read` |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `SEARCH_UNAVAILABLE` | 503 | The search projection cannot answer. |
| `SCHEMA_UNAVAILABLE` | 503 | The type's schema could not be read for a field query. |
| Unrecognised parameter | 400 | `GET /entities` received a parameter it does not implement. |

## Limits

| Limit | Value |
|---|---|
| List page size | Default 50, at most 100 |
| Section page size | Default 25, at most 100 |
| Facet values per field | 50 |
| Semantic `k` | 1 to 1000, default 10 |
| Embedding passes per record | 3 |
| Embedding queue concurrency | 10 |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)
- [Activity](activity.md)
- [Graph and vector projections](graph.md)
- [Search](../search/overview.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
