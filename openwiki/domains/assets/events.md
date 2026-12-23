---
type: Domain Reference
title: Assets events
description: The events the Assets service publishes and consumes, how they are delivered, and
  generated examples.
status: draft
owners:
- media-platform
sources:
- id: assets-events
  title: backend/src/assets/domain/events.py
  resource: ../../../backend/src/assets/domain/events.py
- id: assets-metadata-events
  title: backend/src/assets/domain/metadata_events.py
  resource: ../../../backend/src/assets/domain/metadata_events.py
- id: assets-event-outbox
  title: backend/src/assets/infra/event_outbox.py
  resource: ../../../backend/src/assets/infra/event_outbox.py
- id: shared-outbox
  title: layers/shared-utilities/python/shared_utilities/outbox.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/outbox.py
- id: assets-index-assets
  title: backend/src/assets/workers/index_assets
  resource: ../../../backend/src/assets/workers/index_assets
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: assets-stack
  title: infra/stacks/asset_service_stack.py
  resource: ../../../infra/stacks/asset_service_stack.py
---

# Assets events

## Overview

The Assets service publishes its events with source `media-lake.assets`. Where an event has a
schema, the schema in `contracts/events/` is the contract, and its page under
`openwiki/contracts/` documents it. The other events are described by their classes in
`backend/src/assets/domain/events.py`.

## Delivery

- **Lifecycle commands use an outbox.** Archive, unarchive, trash, restore, placing and releasing
  a hold, renaming, and the connector and storage reconciliations that trash, archive or restore
  an asset record their events in the `asset-outbox` table in the same transaction as the change.
  A refused command or a no-op records nothing.
- After the transaction, the route or worker publishes the recorded events and deletes each row
  once the event bus accepts it. A refused or unsent event keeps its row.
- The outbox sweep runs every minute and publishes every row older than one minute, oldest first
  within each of 16 shards. The events of one asset share a shard. A republished event keeps its
  `event_id`, so the event bus and the pipelines trigger treat it as the same event. Rows are
  never deleted unpublished; a 14-day time-to-live is a backstop only.
- Alarms fire on a stuck row, on a row older than 15 minutes and on sweep errors. The
  [asset outbox runbook](../../runbooks/runbook-asset-outbox.md) explains each alarm and how to
  republish a stuck event.
- **Other writes publish after the write.** Registration, metadata, segment and representation
  writes, the purge worker and link as version publish their events after the write succeeds,
  without an outbox.
- **Trigger suppression.** A registration with `suppressTriggers: true` marks every event it
  publishes; the pipelines trigger starts no execution for them.

## Emitted events

| Event | Published when | Contract |
|---|---|---|
| `AssetCreated` | An asset is created. | — |
| `AssetUpdated` | An asset is renamed, or its source facts change (`updatedFields: ["source_facts"]`). | — |
| `AssetReclassified` | An asset's media type is corrected. | `asset-reclassified` |
| `AssetStatusChanged` | An asset is archived or unarchived. | — |
| `AssetMovedToTrash` | An asset is trashed. | — |
| `AssetRestoredFromTrash` | An asset is restored from the trash. | — |
| `AssetHoldPlaced` | A hold is placed. | — |
| `AssetHoldReleased` | A hold is released. | — |
| `AssetPermanentlyDeleted` | An asset is purged, or merged into another by link as version. | — |
| `AssetOrphaned` | An asset's connector was deleted. | — |
| `AssetFileDeleteMarkerCreated` | A location's source object got a delete marker. | — |
| `AssetThumbnailCropChanged` | The thumbnail crop is set or cleared. | — |
| `AssetEditionCreated` | An edition is cut. | — |
| `AssetRelationshipAdded` | A relationship to another asset is created. | — |
| `AssetRelationshipRemoved` | A relationship to another asset is removed. | — |
| `RepresentationRegistered` | A representation is registered. | `representation-registered` |
| `RepresentationReaffirmed` | A registration repeated an identity with the same bytes. | — |
| `RepresentationSuperseded` | A representation got a new version. | — |
| `RepresentationReclassified` | A representation's purposes changed. | — |
| `RepresentationVersionPruned` | A version was removed by retention or lost its bytes. | — |
| `ComponentLocationAdded` | A location is added to a component. | — |
| `ComponentRemoved` | A component is removed. | — |
| `EffectiveStorageClassChanged` | A location's storage class, status or delete marker was recorded, and the representation's and asset's effective class and status were recomputed. Published on every such update, whether or not the values changed. | `effective-storage-class-changed` |
| `ObjectIngested` | A held duplicate is promoted to an asset. | — |
| `DuplicateReviewRequired` | A registration is held for duplicate review. | — |
| `DuplicateReviewResolved` | A person resolves a held registration. | — |
| `AssetMetadataUpdated` | A metadata or segment write reaches production. | `asset-metadata-updated` |
| `MetadataAliasUpdated` | A metadata or segment alias moves: promoted or rolled back. | `metadata-alias-updated` |
| `EmbeddingSetReady` | An embedding set becomes ready. | — |
| `DownloadRestoreStarted` | A download's archived files are sent for restore. | — |
| `DownloadReady` | A download can be fetched. | — |
| `DownloadFailed` | A download could not be completed. | — |
| `DocumentIndexed` | `index_assets` wrote the asset's search document. Carries `tenant_id`, `kind` (`asset`), `id` and `docSeq`, the sequence the document was written under. A write the index refused as stale is not announced. | `document-indexed` |
| `DocumentDeleted` | `index_assets` deleted the asset's search document after `AssetPermanentlyDeleted`. `docSeq` is the last allocated sequence plus one. | `document-deleted` |
| `TenantDataErased` | The tenant erasure worker has deleted a deleted tenant's rows and Media Lake's own files, with `domain` set to `assets`. | `tenant-data-erased` |

### Storage tiering

| Event | Published when | Contract |
|---|---|---|
| `StorageTierRequested` | A placement request is sent to the connector. | `storage-tier-requested` |
| `StorageTierChanged` | A placement reaches its target class. | `storage-tier-changed` |
| `StorageTierRequestFailed` | The connector reported a failed placement or retrieval, and it marked a live request failed. A download's retrieval failure (request id `dl-{jobId}-{index}`) goes to the download job and is not published. | `storage-tier-request-failed` |
| `StorageTierBulkCompleted` | Every item of a bulk placement is terminal. Published once per bulk. | `storage-tier-bulk-completed` |
| `ArchiveRetrievalStarted` | A retrieval is sent to the connector. | `archive-retrieval-started` |
| `ArchiveRetrievalCompleted` | A retrieved copy is readable, with its expiry. | `archive-retrieval-completed` |
| `ArchiveRetrievalExpired` | A retrieved copy's expiry has passed and its bytes are offline again. | `archive-retrieval-expired` |

`EffectiveStorageClassChanged` follows the `effective-storage-class-changed` contract. The
notifications downloads bridge turns completions, failures and bulk completions into the
requester's notification, and the pipelines async-job router correlates these events on
`detail.request_id`. See [storage tiering](storage.md).

`DocumentIndexed` and `DocumentDeleted` are published by the indexer itself, after the write or the
delete, and group per document. Segment documents carry neither. The audit of every writer of a
search document is the
audit of document writers in the Collections redesign records.

`AssetRelationshipAdded` and `AssetRelationshipRemoved` name their endpoints `source_asset_id`
and `target_asset_id`.

`AssetSchemaApplied` and `DerivativeReviewRequired` are defined in `domain/events.py` but not
published.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `ConnectorCreated`, `ConnectorUpdated`, `ConnectorEnabled`, `ConnectorDisabled`, `ConnectorDeleted` | Connectors | `project_storage_roots` | Projects the connector's storage root. See [ingest](ingest.md). |
| `ConnectorDeleted` | Connectors | `handle_connector_deleted` | Applies the connector's deletion mode to its assets: keep them, unlink them (`AssetOrphaned`), or unlink and archive them. |
| `TenantDeletionRequested` | Tenants | `tenant_erasure` | Deletes the tenant's rows in the assets, duplicate-review and download-jobs tables (read by key prefix, resumable) and the files under `tenant/{t}/` in the derived bucket and `tenants/{t}/downloads/` in the downloads bucket, then acknowledges. Connector buckets are never touched; search documents go with the indexes domain's per-tenant indexes. Through a queue with a dead-letter queue. |
| `AssetVersionRestoreFailed` | Connectors | `handle_version_restore_failed` | Records a failed restore by copy. |
| `StorageTierRequestFailed` | Connectors | `handle_version_restore_failed` | Marks the placement or retrieval request failed and republishes the failure. For a download's retrieval, fails the download job instead. |
| `StorageTierRetrievalDowngraded` | Connectors | `handle_version_restore_failed` | Records that S3 refused `Expedited` and the retrieval continues as `Standard`. |
| `EmbeddedMetadataExtracted` | Pipeline nodes | `apply_embedded_metadata` | Writes embedded metadata blocks. |
| `CollectionItemAdded`, `CollectionItemRemoved` | Collections | `collection_ids` | Records the item's version and presence on the asset core, ignoring an older `itemVersion`, then asks `index_assets` to rebuild the document. A segment item counts for its owning asset (`asset_id`). Entity items are not routed here. |
| `BlockVersionPublished` | Schema | `project_namespace_eligibility` | Records, for a segment-plane block, whether the lane is searchable and which of its fields are text. For an asset or per-file (`representation`) block it records the named fields, openness and loose-blob switch the asset indexer shapes values with. |
| `ReviewDecisionSubmitted` | Reviews | `review_decision` | Promotes lanes held for an approved review. |
| Every `media-lake.assets` event | Assets | `index_assets` | Rebuilds the asset's search document. |
| `AssetRelationshipCreated`, `RelationshipCreated`, `RelationshipDeleted`, `EntityCreated`, `EntityUpdated`, `EntityMerged`, `EntityDeleted`, `EntityTrashed`, `EntityRestored`, `EntityPurging` | Entities | `index_assets`, `index_segments` | Refreshes the entity fields of search documents. |
| `MediaConvert Job State Change` | AWS | Downloads worker | Settles a download clip. |

`contracts/consumers.json` registers the contract consumers.

## Search projection

The `index_assets` worker receives every event with source `media-lake.assets` and rebuilds the
asset's search document from the asset core. It allocates a sequence number before it reads the asset and writes that number
as the OpenSearch external version, so an older rebuild cannot overwrite a newer one. A purging
asset is not indexed. For a relationship event it rebuilds both endpoints.

The document carries `collection_ids`, derived from the core's `collection_items`. The
`collection_ids` worker changes the core and sends the rebuild request as a message of detail type
`CollectionIdsChanged` straight to the `index_assets` queue; it publishes no bus event. The segment
indexer sees the core change on the table stream and writes the same `collection_ids` to the asset's
segment documents.

The document goes to the tenant's own `assets_{t}` index as `document_kind: asset`, through
`shared_utilities.content_indexes.resolve_write_target`; the indexes service creates and maps
that index. A write that finds the index missing is parked on the indexers' parked queue
(`infra/parked_writes.py`), redelivered every 15 minutes for 24 hours (96 receives), then
dead-lettered. The cluster's `auto_create_index` setting excludes the content families, so a late
write never creates an index. A late event for a tenant whose erasure has begun (the assets erasure worker's
`TENANTERASURE#<tenant>/ERASING` marker row, written before its first delete and removed after the
closing pass) or whose asset rows are already gone is dropped at INFO, with no park and no error, and
its `asset_seq` row is discarded. A missing index for any other tenant still parks.

## Examples

The examples are generated from the event schemas and validated against them.

<!-- generated:event-example:asset-metadata-updated:begin -->
### Emitted event example: `AssetMetadataUpdated`

Schema-valid `detail` from the event contract (`openwiki/contracts/asset-metadata-updated.md`); published with `source: media-lake.assets`:

```json
{
  "tenant_id": "t-0a1b2c3d",
  "scope": "asset",
  "grain": "whole",
  "resource_id": "resource-123",
  "namespace": "<namespace>",
  "compliance_status": "compliant",
  "at": "2026-09-06T12:00:00Z",
  "created_by_run_id": "created_by_run-123",
  "versioned": false
}
```
<!-- generated:event-example:asset-metadata-updated:end -->

<!-- generated:event-example:representation-registered:begin -->
### Emitted event example: `RepresentationRegistered`

Schema-valid `detail` from the event contract (`openwiki/contracts/representation-registered.md`); published with `source: media-lake.assets`:

```json
{
  "tenant_id": "t-0a1b2c3d",
  "asset_id": "asset-01HZX4Y2K3",
  "representation_id": "representation-123",
  "purposes": [
    "<purposes>"
  ],
  "structure": "<structure>",
  "version_id": "version-123",
  "produced_by": {
    "kind": "node_run",
    "nodeRunId": "<nodeRunId>"
  },
  "created_at": "2026-09-06T12:00:00Z"
}
```
<!-- generated:event-example:representation-registered:end -->

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)

<!-- generated:event-example:asset-source-renditions-changed:begin -->
### Emitted event example: `AssetSourceRenditionsChanged`

Schema-valid `detail` from the event contract (`openwiki/contracts/asset-source-renditions-changed.md`); published with `source: media-lake.assets`:

```json
{
  "asset_id": "asset-01HZX4Y2K3",
  "tenant_id": "t-0a1b2c3d",
  "connector_id": "connector-123",
  "source_ref": "<source_ref>",
  "timestamp": "2026-09-06T12:00:00Z",
  "revision": 1,
  "observed_at": "2026-09-06T12:00:00Z"
}
```
<!-- generated:event-example:asset-source-renditions-changed:end -->
