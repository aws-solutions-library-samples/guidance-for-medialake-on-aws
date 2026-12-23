---
type: Domain Reference
title: Assets architecture
description: The components of the Assets service, what triggers each worker, the stores it uses,
  and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:AssetServiceStack
- domain-layer:domain-assets
sources:
- id: assets-stack
  title: infra/stacks/asset_service_stack.py
  resource: ../../../infra/stacks/asset_service_stack.py
- id: assets-event-outbox-construct
  title: infra/constructs/data/event_outbox.py
  resource: ../../../infra/constructs/data/event_outbox.py
- id: assets-api-handler
  title: backend/src/assets/api/handler.py
  resource: ../../../backend/src/assets/api/handler.py
- id: assets-downloads-handler
  title: backend/src/assets/downloads_api/handler.py
  resource: ../../../backend/src/assets/downloads_api/handler.py
- id: assets-workers
  title: backend/src/assets/workers
  resource: ../../../backend/src/assets/workers
provenance:
  extracted:
  - '94 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '46 event class(es) defined in domain/events.py; 26 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, event_factory, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: AssetVersionRestoreFailed, CollectionItemAdded, CollectionItemRemoved, ConnectorCreated, ConnectorDeleted, ConnectorDisabled, ConnectorEnabled, ConnectorUpdated, EmbeddedMetadataExtracted, EventTypes.BLOCK_SETTINGS_UPDATED, EventTypes.BLOCK_VERSION_PUBLISHED, MediaConvert Job State Change, RepresentationRemoved, ReviewDecisionSubmitted, StorageTierRequestFailed, StorageTierRetrievalDowngraded, TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: "assets", "download-jobs", "duplicate-review".'
  - '19 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Assets service.
---

# Assets architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Assets API function]
    gw --> dlapi[Downloads API function]
    api --> table[(assets table)]
    api --> outbox[(asset-outbox table)]
    api --> s3[(S3 buckets)]
    api --> bus{{Event bus}}
    outbox --> sweep[Outbox sweep]
    sweep --> bus
    dlapi --> jobs[(download-jobs table)]
    dlapi --> dlq[[downloads queue]]
    dlq --> dlw[Downloads worker]
    dlw --> s3
    bus --> idx[Asset indexer]
    table -- stream --> segidx[Segment indexer]
    table -- stream --> purge[Trash purge]
    idx --> os[(OpenSearch)]
    segidx --> os
    bus --> workers[Event workers]
    workers --> table
```

The diagram shows the two API functions, the tables and queues they use, and the workers that
react to the table's stream and to events.

The service is deployed by `AssetServiceStack`. The Assets API (`backend/src/assets/api/`) serves
every route under `/assets`. The Downloads API (`backend/src/assets/downloads_api/`) serves the
routes under `/downloads` in a separate function.

The write routes listed in `domain/lifecycle_fence.py` (edits, storage facts, erasure and
tiering) pass the lifecycle fence before the route runs. The lifecycle commands, rename and the
hold routes check the asset's state themselves. See [lifecycle](lifecycle.md).

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `trash_purge` | `assets` table stream: a time-to-live removal of an asset core; SQS `assets-removed-representation-files` (`RepresentationRemoved`) | Delete a purged asset's remaining rows; delete a removed representation's managed files. |
| `index_assets` | Every `media-lake.assets` event, and entity link events, through SQS | Rebuild asset search documents. |
| `index_segments` | `assets` table stream; entity link events through SQS | Project approved segment versions; refresh their entity fields. |
| `outbox_sweep` | Schedule, every minute | Publish outbox rows older than one minute. |
| `project_storage_roots` | Connector lifecycle events, through the `assets-project-storage-roots` queue | Project storage roots. |
| `reconcile_storage_roots` | Schedule, daily | Repair storage roots from the connectors service. |
| `handle_connector_deleted` | `ConnectorDeleted`, through SQS | Apply a connector's deletion mode to its assets. |
| `handle_version_restore_failed` | `AssetVersionRestoreFailed`, `StorageTierRequestFailed` and `StorageTierRetrievalDowngraded` from Connectors, through SQS | Record a failed restore by copy, a failed placement or retrieval, and a retrieval downgrade. |
| `apply_embedded_metadata` | `EmbeddedMetadataExtracted`, through SQS | Write embedded metadata blocks. |
| `project_namespace_eligibility` | `BlockVersionPublished` from Schema, through SQS | Record whether each segment lane is searchable and which of its fields are text. |
| `review_decision` | `ReviewDecisionSubmitted`, through SQS | Promote lanes held for an approved review. |
| `downloads` | The `assets-downloads` queue, including MediaConvert completions | Run download job steps. |
| `download_cut` | The `assets-downloads-cut` queue | Cut stills, crops and page ranges. |
| `download_sweep` | Schedule, every minute | Advance restored downloads and fail stalled ones. |
| `tier_bulk` | The `assets-tier-bulk` queue | Decide and send the items of a bulk placement. |
| `storage_tier_sweep` | Schedule, every 15 minutes | Settle open placement and retrieval requests and bulks. |

Every stream mapping sends failed batches to a dead-letter queue; `infra/tests/test_stream_dlq_invariant.py` checks this.

## Stores

See [data model](data-model.md#stores).

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

<!-- generated:facts:begin -->
## HTTP API (94 routes, verified from decorators)

- **GET** (34): `/assets/<asset_id>`, `/assets/<asset_id>/comments`, `/assets/<asset_id>/editions`, `/assets/<asset_id>/editions/<n>`, `/assets/<asset_id>/embedded`, `/assets/<asset_id>/embedding-sets`, `/assets/<asset_id>/embedding-sets/<set_id>`, `/assets/<asset_id>/holds`, `/assets/<asset_id>/identifiers`, `/assets/<asset_id>/link-snapshot`, `/assets/<asset_id>/marker-bars`, `/assets/<asset_id>/metadata`, `/assets/<asset_id>/metadata/<ns>/diff`, `/assets/<asset_id>/metadata/<ns>/versions`, `/assets/<asset_id>/relationships`, `/assets/<asset_id>/representations/<rep_id>/components`, `/assets/<asset_id>/representations/<rep_id>/embedded`, `/assets/<asset_id>/representations/<rep_id>/metadata`, `/assets/<asset_id>/representations/<rep_id>/versions`, `/assets/<asset_id>/representations/<rep_id>/versions/<version_id>`, `/assets/<asset_id>/segments`, `/assets/<asset_id>/segments/compare`, `/assets/<asset_id>/segments/diff`, `/assets/<asset_id>/segments/pending`, `/assets/<asset_id>/segments/versions`, `/assets/<asset_id>/share-links`, `/assets/<asset_id>/storage`, `/assets/bulk/tier/<bulk_id>`, `/assets/by-checksum`, `/assets/by-location`, `/assets/comments/mentionable`, `/assets/duplicate-review`, `/assets/duplicate-review/<candidate_id>`, `/assets/retrievals`
- **POST** (41): `/assets`, `/assets/<asset_id>/archive`, `/assets/<asset_id>/comments`, `/assets/<asset_id>/editions`, `/assets/<asset_id>/embedding-sets`, `/assets/<asset_id>/embedding-sets/<set_id>/finalize`, `/assets/<asset_id>/holds`, `/assets/<asset_id>/holds/<hold_id>/release`, `/assets/<asset_id>/link-as-version`, `/assets/<asset_id>/metadata/<ns>/versions/<n>/promote`, `/assets/<asset_id>/metadata/<ns>/versions/<n>/rollback`, `/assets/<asset_id>/playback-link`, `/assets/<asset_id>/relationships`, `/assets/<asset_id>/representations`, `/assets/<asset_id>/representations/<rep_id>/components`, `/assets/<asset_id>/representations/<rep_id>/remove`, `/assets/<asset_id>/representations/<rep_id>/retrieve`, `/assets/<asset_id>/representations/<rep_id>/tier`, `/assets/<asset_id>/representations/<rep_id>/versions/<version_id>/restore`, `/assets/<asset_id>/resolve`, `/assets/<asset_id>/resolve/frame`, `/assets/<asset_id>/restore`, `/assets/<asset_id>/segments`, `/assets/<asset_id>/segments/commit`, `/assets/<asset_id>/segments/edit`, `/assets/<asset_id>/segments/promote`, `/assets/<asset_id>/segments/redact`, `/assets/<asset_id>/segments/reject`, `/assets/<asset_id>/segments/restore`, `/assets/<asset_id>/segments/revert`, `/assets/<asset_id>/segments/review-hold`, `/assets/<asset_id>/share-links`, `/assets/<asset_id>/tier`, `/assets/<asset_id>/trash`, `/assets/<asset_id>/unarchive`, `/assets/bulk/tier`, `/assets/bulk/trash`, `/assets/duplicate-review/<candidate_id>/resolve`, `/assets/identifiers/lookup`, `/assets/previews`, `/assets/resolve`
- **PUT** (8): `/assets/<asset_id>/comments/<comment_id>`, `/assets/<asset_id>/identifiers`, `/assets/<asset_id>/media-timeline`, `/assets/<asset_id>/relationship-sets`, `/assets/<asset_id>/source-facts`, `/assets/<asset_id>/source-renditions`, `/assets/<asset_id>/thumbnail-crop`, `/assets/provenance-declarations`
- **PATCH** (6): `/assets/<asset_id>`, `/assets/<asset_id>/base`, `/assets/<asset_id>/classification`, `/assets/<asset_id>/locations/<location_id>`, `/assets/<asset_id>/metadata`, `/assets/<asset_id>/representations/<rep_id>`
- **DELETE** (5): `/assets/<asset_id>/comments/<comment_id>`, `/assets/<asset_id>/relationships/<target_asset_id>`, `/assets/<asset_id>/representations/<rep_id>/components/<component_id>`, `/assets/<asset_id>/share-links/<link_id>`, `/assets/<asset_id>/thumbnail-crop`

## Events

Defined in `domain/events.py` (46): `AssetCreated`, `AssetUpdated`, `AssetSourceRenditionsChanged`, `AssetMediaTimelineChanged`, `RepresentationRegistered`, `ComponentLocationAdded`, `RepresentationRemoved`, `ComponentRemoved`, `RepresentationReclassified`, `RepresentationReaffirmed`, `RepresentationSuperseded`, `RepresentationVersionPruned`, `EffectiveStorageClassChanged`, `StorageTierRequested`, `StorageTierChanged`, `StorageTierRequestFailed`, `StorageTierBulkCompleted`, `ArchiveRetrievalStarted`, `ArchiveRetrievalCompleted`, `ArchiveRetrievalExpired`, `AssetFileDeleteMarkerCreated`, `DuplicateReviewRequired`, `ObjectIngested`, `DuplicateReviewResolved`, `DerivativeReviewRequired`, `AssetMetadataUpdated`, `AssetReclassified`, `MetadataAliasUpdated`, `AssetSchemaApplied`, `AssetRelationshipAdded`, `AssetRelationshipRemoved`, `AssetStatusChanged`, `AssetThumbnailCropChanged`, `AssetEditionCreated`, `AssetMovedToTrash`, `AssetRestoredFromTrash`, `AssetHoldPlaced`, `AssetHoldReleased`, `AssetPermanentlyDeleted`, `AssetOrphaned`, `AssetAdopted`, `EmbeddingSetReady`, `DownloadRestoreStarted`, `DownloadReady`, `DownloadFailed`, `TenantDataErased`.

Confirmed emitted via direct `publish_event(Class(...))` (26): `ArchiveRetrievalStarted`, `AssetEditionCreated`, `AssetFileDeleteMarkerCreated`, `AssetMediaTimelineChanged`, `AssetOrphaned`, `AssetPermanentlyDeleted`, `AssetReclassified`, `AssetRelationshipAdded`, `AssetRelationshipRemoved`, `AssetSourceRenditionsChanged`, `AssetThumbnailCropChanged`, `AssetUpdated`, `ComponentLocationAdded`, `ComponentRemoved`, `DuplicateReviewResolved`, `EffectiveStorageClassChanged`, `EmbeddingSetReady`, `ObjectIngested`, `RepresentationReaffirmed`, `RepresentationReclassified`, `RepresentationRegistered`, `RepresentationSuperseded`, `RepresentationVersionPruned`, `StorageTierBulkCompleted`, `StorageTierRequestFailed`, `StorageTierRequested`.

Also emitted via factory/helper call(s): `make_metadata_event()`.

> Emission also uses indirection (event_factory, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `archive-retrieval-completed`, `archive-retrieval-expired`, `archive-retrieval-started`, `asset-storage-class-changed`, `block-settings-updated`, `block-version-published`, `collection-item-added`, `collection-item-removed`, `connector-created`, `connector-deleted`, `connector-disabled`, `connector-enabled`, `connector-updated`, `effective-storage-class-changed`, `entity-merged`, `entity-purging`, `entity-restored`, `entity-trashed`, `representation-removed`, `storage-tier-bulk-completed`, `storage-tier-changed`, `storage-tier-request-failed`, `storage-tier-requested`, `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`AssetVersionRestoreFailed`, `CollectionItemAdded`, `CollectionItemRemoved`, `ConnectorCreated`, `ConnectorDeleted`, `ConnectorDisabled`, `ConnectorEnabled`, `ConnectorUpdated`, `EmbeddedMetadataExtracted`, `EventTypes.BLOCK_SETTINGS_UPDATED`, `EventTypes.BLOCK_VERSION_PUBLISHED`, `MediaConvert Job State Change`, `RepresentationRemoved`, `ReviewDecisionSubmitted`, `StorageTierRequestFailed`, `StorageTierRetrievalDowngraded`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (19)

`apply_embedded_metadata`, `collection_ids`, `download_cut`, `download_sweep`, `downloads`, `handle_connector_deleted`, `handle_version_restore_failed`, `index_assets`, `index_segments`, `lane_maintenance`, `outbox_sweep`, `project_namespace_eligibility`, `project_storage_roots`, `reconcile_storage_roots`, `review_decision`, `storage_tier_sweep`, `tenant_erasure`, `tier_bulk`, `trash_purge`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (90)

`access_envelope`, `asset_identifiers`, `base_metadata`, `caller_connector`, `content_hash`, `crop_lane_rules`, `deletion_reconcile`, `derivation`, `download_jobs`, `download_names`, `download_ports`, `download_render`, `download_selection`, `download_service`, `download_worker`, `duplicate_resolution`, `edition_service`, `embedded_named_fields`, `embedded_pinsets`, `embedded_service`, `embedding_sets`, `events`, `generation_origin`, `global_metadata`, `lane_compare`, `lane_time`, `lifecycle`, `lifecycle_fence`, `link_service`, `link_snapshot`, `marker_bars`, `media_delivery`, `media_timeline`, `media_windows`, `metadata_enforcement`, `metadata_events`, `metadata_service`, `models`, `namespace_eligibility`, `original_location`, `original_source`, `pipeline_write_targets`, `placement_requests`, `playback_embed`, `playback_link`, `provenance_declarations`, `purposes`, `ref_resolution`, `register_request`, `registration`, `registration_service`, `relationship_service`, `relationship_sets`, `representation`, `representation_removal`, `representation_request`, `representation_search`, `representation_service`, `resolve_authz`, `resolve_request`, `resolve_service`, `resolver`, `restore_requests`, `review_hold`, `review_promote`, `roles`, `schema_validator`, `segment_service`, `segment_units`, `services`, `source_facts`, `source_facts_service`, `source_location`, `source_playback`, `source_renditions`, `storage`, `storage_roots`, `storage_service`, `storage_tier`, `summary_media`, `technical`, `thumbnail_crop`, `tier_bulk`, `tier_sweep`, `tiering_followups`, `tiering_service`, `upload_origin`, `validation`, `versions`, `zip_layout`

## DynamoDB tables (declared in service stack)

`"assets"`, `"download-jobs"`, `"duplicate-review"`

## shared_utilities imports (AST)

`(root)`, `agent_runs`, `api_helpers`, `cloudfront_signer`, `collection_membership`, `comments`, `config_utils`, `content_indexes`, `content_mapping`, `directory`, `document_events`, `entity_redirects`, `enums`, `event_constants`, `events`, `exceptions`, `health_route`, `id_utils`, `live_sources.clock`, `loose_index`, `metadata_gate`, `metadata_grants`, `metadata_grants_resolution`, `models`, `namespace_governance`, `outbox`, `pagination`, `provenance`, `purposes`, `refs`, `request_context`, `s3_utils`, `schema_client`, `service_signing`, `service_urls`, `source_copy_tags`, `sqs_send`, `tenant_index`, `tenant_keys`, `time_utils`, `ulid`
<!-- generated:facts:end -->
