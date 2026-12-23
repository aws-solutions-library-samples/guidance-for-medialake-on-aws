---
type: Domain Reference
title: Entities events
description: The events the Entities service publishes and consumes, how they are delivered, and which worker reacts to each.
status: draft
owners:
- media-platform
sources:
- id: entities-events
  title: backend/src/entities/domain/events.py
  resource: ../../../backend/src/entities/domain/events.py
- id: entities-activity
  title: backend/src/entities/domain/activity.py
  resource: ../../../backend/src/entities/domain/activity.py
- id: relay-sinks
  title: backend/src/entities/workers/activity_relay/sinks.py
  resource: ../../../backend/src/entities/workers/activity_relay/sinks.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
- id: neptune-constants
  title: infra/constants/_services/neptune.py
  resource: ../../../infra/constants/_services/neptune.py
- id: graph-platform
  title: infra/constructs/data/neptune/graph_platform.py
  resource: ../../../infra/constructs/data/neptune/graph_platform.py
---

# Entities events

## Overview

The Entities service publishes its events with source `media-lake.entities`. Where an event has a
schema, the schema in `contracts/events/` is the contract. The schemas that have a contract page are
named below. The other events are defined by their classes in `backend/src/entities/domain/events.py`.

## Delivery

- **Entity writes use the Activity outbox.** A route or batch operation passes an `event_for` builder to
  the repository. The events are stored on the Activity row in the same transaction as the change, and the
  Activity relay publishes them. Routes never call `publish_event` for entity writes. See
  [activity](activity.md).
- **Event ids** are the operation id for the first event and `{operationId}.e{n}` for the next, so a
  redelivered event carries the same id. On EventsV2 the id is the deduplication id.
- **Direct publishes.** The purge saga publishes `EntityPurging`, `EntityDeleted`, `EntityPurged` and
  `RelationshipDeleted`. The erasure worker publishes `TenantDataErased`. The platform face-index route
  publishes `FaceIndexErasureRequested`. The entity-views routes publish `EntityViewPublished`,
  `EntityViewArchived` and `EntityViewRolledBack`.
- **Consumers read the row.** The projection workers reconcile each event against the authoritative
  `CORE` row, so a late or reordered event converges on the current state.

## Published events

| Event | Published when | Contract |
|---|---|---|
| `EntityCreated` | An entity is created. | `contracts/events/entity-created.schema.json` |
| `EntityUpdated` | Core fields change, the primary asset changes, or an entity is restored. | |
| `EntityDeleted` | An entity moves to Trash, and again in the purge saga. It is the projection-removal trigger. | `contracts/events/entity-deleted.schema.json` |
| `EntityTrashed` | An entity moves to Trash. It is the audit record. | `contracts/events/entity-trashed.schema.json` |
| `EntityRestored` | An entity is restored from Trash. | `contracts/events/entity-restored.schema.json` |
| `EntityPurging` | A purge job starts. | `contracts/events/entity-purging.schema.json` |
| `EntityPurged` | The purge saga reaches its projection step. | `contracts/events/entity-purged.schema.json` |
| `EntityMerged` | A merge commits. | `contracts/events/entity-merged.schema.json` |
| `DocumentIndexed` | `index_entities` wrote the entity's search document, live or Trash. Carries `tenant_id`, `kind` (`entity`), `id` and `docSeq`, the `doc_seq` the document was written under. A write the index refused as stale is not announced. | `contracts/events/document-indexed.schema.json` |
| `DocumentDeleted` | `index_entities` deleted the entity's search document: its row is gone or `purging`, or `EntityPurged` arrived. The delete is by query with no version; `docSeq` orders the event. | `contracts/events/document-deleted.schema.json` |
| `EntityMetadataUpdated` | A metadata namespace write reaches production. | `openwiki/contracts/entity-metadata-updated.md` |
| `MetadataAliasUpdated` | A metadata alias moves (promote or rollback). | `openwiki/contracts/metadata-alias-updated.md` |
| `RelationshipCreated` | An entity-to-entity link is created. | |
| `AssetRelationshipCreated` | An asset-to-entity link is created. | |
| `RelationshipDeleted` | A link is removed, by the unlink route or the purge saga. | |
| `FaceIndexErasureRequested` | A platform administrator requests erasure of a face index. | |
| `TenantDataErased` | Every face index of a deleted tenant is erased. The event carries `domain: entities`. | `contracts/events/tenant-data-erased.schema.json` (its description names the Templates and Indexes producers only) |
| `EntityViewPublished` | A view version is published. | `openwiki/contracts/entity-view-published.md` |
| `EntityViewArchived` | A view is archived. | `openwiki/contracts/entity-view-archived.md` |
| `EntityViewRolledBack` | A view is rolled back to a prior version. | `openwiki/contracts/entity-view-rolled-back.md` |

The view lifecycle events carry identifiers only, never a definition body. `tenant_id` is the partition
id, which is `SYSTEM` for platform views.

## Consumed events

| Event | Source | Consumer | Effect |
|---|---|---|---|
| `EntityCreated`, `EntityUpdated`, `EntityDeleted`, `EntityMerged`, `EntityTrashed`, `EntityRestored`, `EntityPurging`, `EntityPurged`, `EntityMetadataUpdated`, `MetadataAliasUpdated` | `media-lake.entities` | `index_entities` | Entity search documents. |
| `RelationshipCreated`, `AssetRelationshipCreated`, `RelationshipDeleted`, `EntityUpdated`, `EntityDeleted`, `EntityMerged`, `EntityTrashed`, `EntityRestored`, `EntityPurging`, `EntityMetadataUpdated`, `MetadataAliasUpdated` | `media-lake.entities` | `project_read_plane` | Relationship documents and display sub-documents. |
| `BlockVersionPublished`, `BlockPresentationUpdated`, `BlockSettingsUpdated` | Schema | `project_read_plane` | Refresh of the display of entities of a type, and of asset predicates. A settings change of an asset-scope block refreshes the predicate set only. |
| `AssetMetadataUpdated`, `AssetReclassified`, `AssetMovedToTrash`, `AssetRestoredFromTrash`, `AssetPermanentlyDeleted`, `RepresentationRegistered` | `media-lake.assets` | `project_read_plane` | Asset snapshots on link documents, and primary-asset repair. |
| `CollectionItemAdded`, `CollectionItemRemoved` (entity items only) | `media-lake.collections` | `collection_ids` | Records the item's version and presence on the entity's `COLLECTIONS` row, ignoring an older `itemVersion`, then queues a rebuild of the search document on the `index_entities` queue (a `CollectionIdsChanged` message, not a bus event). The document carries `collection_ids`. |
| `EntityCreated`, `EntityUpdated`, `EntityDeleted`, `EntityMerged`, `EntityTrashed`, `EntityRestored`, `EntityPurging`, `EntityPurged` | `media-lake.entities` | `update_entity_embedding` | Entity vectors. |
| The graph-sync event types (see [graph](graph.md)) | `media-lake.entities`, `media-lake.assets`, `media-lake.collections` | `graph_sync` | Neptune vertices and edges. |
| `EntityCreated` | `media-lake.entities` | `identity_resolution` | Merge and review proposals. |
| `NodeRunStarted`, `NodeRunCompleted`, `ExecutionStarted`, `ExecutionCompleted`, `ExecutionFailed`, `ModelInvoked`, `AssetMetadataUpdated`, `EntityMetadataUpdated`, `MetadataAliasUpdated`, `RepresentationRegistered`, `EmbeddingSetReady`, `EntityCreated` | Pipelines, Assets, Models, Entities | `lineage_projector` | Lineage vertices and edges. |
| `AssetMetadataUpdated`, `EntityMerged` | `media-lake.assets`, `media-lake.entities` | `rollup` | Appearance aggregates. |
| `EntityPurged` | `media-lake.entities` | Activity purge | Deletion of Activity documents. |
| `BlockVersionPublished`, `BlockPresentationUpdated`, `BlockSettingsUpdated`, `BlockVersionDeprecated`, `BlockVersionArchived`, `BlockDeprecated`, `BlockArchived` | Schema | `project_schema_types` | Entity-type and relationship-type catalogs. The type row also keeps whether the live version is open and the block's loose-blob switch, which the entity indexer reads. |
| `BlockVersionPublished`, `BlockDeprecated`, `BlockArchived` | Schema | `revalidate_views` | Re-check of published views. |
| `PipelineCreated`, `PipelineCreatedFromTemplate`, `PipelineUpdated`, `PipelineDeployed`, `PipelineDeleted` | `media-lake.pipelines` | `revalidate_views` | Workflow-existence projection and re-check. |
| `FaceIndexErasureRequested` | `media-lake.entities` | `erasure` | Erasure of one face index. |
| `TenantDeletionRequested` | Tenants | `erasure` | Erasure of every face index of the tenant. |
| `TenantCreated`, `TenantReactivated` and the other tenant lifecycle events | Tenants | `provision_face_index` | Tenant lifecycle projection and default face index. |

`contracts/consumers.json` registers the consumers that read an event schema. It lists the entity search
indexer, the embedding worker, the graph sync worker, the read-plane projector, the Activity purge, the
schema-type projector and the lineage projector.

An EventBridge pattern that names a wrong detail type matches nothing without any error. The rules of the
service therefore list every detail type explicitly, and a missing name is a code error.

## Related

- [Overview](overview.md)
- [Activity](activity.md)
- [Graph and vector projections](graph.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
