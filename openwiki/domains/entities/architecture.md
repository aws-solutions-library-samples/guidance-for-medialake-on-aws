---
type: Domain Reference
title: Entities architecture
description: The components of the Entities service, what triggers each worker, the stores it uses, its alarms and code-derived structural facts.
status: draft
owners:
- media-platform
sources:
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
- id: graph-platform
  title: infra/constructs/data/neptune/graph_platform.py
  resource: ../../../infra/constructs/data/neptune/graph_platform.py
- id: neptune-constants
  title: infra/constants/_services/neptune.py
  resource: ../../../infra/constants/_services/neptune.py
- id: entities-api-handler
  title: backend/src/entities/api/handler.py
  resource: ../../../backend/src/entities/api/handler.py
- id: entities-keep-warm
  title: backend/src/entities/api/keep_warm.py
  resource: ../../../backend/src/entities/api/keep_warm.py
- id: views-api-handler
  title: backend/src/entities/views_api/handler.py
  resource: ../../../backend/src/entities/views_api/handler.py
- id: entities-workers
  title: backend/src/entities/workers
  resource: ../../../backend/src/entities/workers
provenance:
  extracted:
  - '133 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '20 event class(es) defined in domain/events.py; 10 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, event_factory.'
  - 'CDK detail_type patterns in the service stack: ,
                    , AssetMetadataUpdated, AssetMovedToTrash, AssetPermanentlyDeleted, AssetReclassified, AssetRelationshipCreated, AssetRestoredFromTrash, CollectionItemAdded, CollectionItemRemoved, EmbeddingSetReady, EntityCreated, EntityDeleted, EntityMerged, EntityMetadataUpdated, EntityPurged, EntityUpdated, EventTypes.BLOCK_ARCHIVED, EventTypes.BLOCK_DEPRECATED, EventTypes.BLOCK_PRESENTATION_UPDATED, EventTypes.BLOCK_SETTINGS_UPDATED, EventTypes.BLOCK_VERSION_ARCHIVED, EventTypes.BLOCK_VERSION_DEPRECATED, EventTypes.BLOCK_VERSION_PUBLISHED, ExecutionCompleted, ExecutionFailed, ExecutionStarted, FaceIndexErasureRequested, FacePurgeRequested, MetadataAliasUpdated, ModelInvoked, NodeRunCompleted, NodeRunStarted, PipelineCreated, PipelineCreatedFromTemplate, PipelineDeleted, PipelineDeployed, PipelineUpdated, RelationshipCreated, RelationshipDeleted, RelationshipUpdated, RepresentationRegistered, ReviewDecisionSubmitted, VoiceprintPurgeRequested, s
                    # production metadata mirror — bindings must re-resolve.
                    , s `resolvable_major` moves down, so a
                    # field filter is not validated against a major new writes no longer use.
                    SchemaSvc.EventTypes.BLOCK_VERSION_DEPRECATED,
                    SchemaSvc.EventTypes.BLOCK_VERSION_ARCHIVED,
                    # A mutable presentation PATCH re-labels the catalog row
                    # (title/subtitle/thumbnail pointers, plural, columns)
                    # without a publish. Absent here, an author, s field values, which
                    # the document carries as `metadata_fields` for filter, sort and counts.
                    # The indexer ignores the asset scope.
                    .'
  - 'DynamoDB table_name values declared in the service stack: NeptuneGraph.ENTITIES_CONTROL_TABLE_NAME, NeptuneGraph.ENTITIES_DATA_TABLE_NAME, NeptuneGraph.ENTITY_VIEWS_TABLE_NAME.'
  - '19 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Entities service.
---

# Entities architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Entities API function]
    gw --> vapi[Entity views API function]
    api --> data[(entities-data)]
    api --> ctl[(entities-control)]
    vapi --> views[(entity-views)]
    data -- stream --> relay[Activity relay]
    relay --> bus{{Event bus}}
    relay --> act[(Activity index)]
    bus --> idx[index_entities]
    bus --> rp[project_read_plane]
    bus --> emb[update_entity_embedding]
    bus --> gs[graph_sync]
    bus --> ir[identity_resolution]
    bus --> lp[lineage_projector]
    bus --> ru[rollup]
    bus --> ps[project_schema_types]
    bus --> rv[revalidate_views]
    idx --> os[(Entity search index)]
    rp --> os
    emb --> vec[(Entity vectors)]
    gs --> nep[(Neptune)]
    lp --> nep
    api -- reads --> os
    api -- reads --> nep
    api --> rek[Rekognition]
    api --> bedrock[Bedrock]
    api --> loc[Amazon Location]
    erasure[Erasure worker] --> data
    erasure --> rek
```

The diagram shows the two API functions, the three tables, the Activity relay that turns committed writes
into events, the workers that project those events into search, vectors and the graph, and the external
services the API calls.

`EntityServiceStack` deploys both API functions, the `entities-data`, `entities-control` and `entity-views`
tables, and every worker except `graph_sync` and `identity_resolution`. The `NeptuneGraphPlatform` construct
in the data plane stack deploys those two, together with the Neptune cluster.

Two Lambda functions serve the HTTP API. The entities API (`backend/src/entities/api/`) serves the routes under
`/entities`. The entity views API (`backend/src/entities/views_api/`) serves `/entity-views`. A schedule invokes
the entities API every 4 minutes with `{"action": "entities-keep-warm"}`. The handler answers it before the API
middleware and runs the graph read's own steps against sentinel ids, which keeps the function and the Neptune
read path warm. A missed tick is not retried.

The entities API function runs in the VPC, so that it can reach Neptune and OpenSearch. Its Neptune endpoint is
the read endpoint.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `activity_relay` stream handler | `entities-data` stream, inserts of `ACT#` rows, batches of 100 | Deliver Activity rows to the event bus and the Activity index. |
| `activity_relay` sweeper | Schedule, every 5 minutes | Deliver rows still pending after the grace period. |
| Activity purge (`activity_relay/purge.py`) | `EntityPurged` | Delete a purged entity's Activity documents. |
| `index_entities` | Entity events, through the `entities-index` queue and a parked queue | Entity search documents. |
| `project_read_plane` | Entity, relationship, schema and asset events, through a queue | Relationship documents and display sub-documents. |
| `update_entity_embedding` | Entity lifecycle events, through the `entities-embedding` queue, concurrency 10 | Entity vectors. |
| `project_schema_types` | Schema block events, through a queue | Type catalogs. |
| `rollup` | `AssetMetadataUpdated` and `EntityMerged`, through a queue of batches of 5 | Appearance aggregates. |
| `revalidate_views` (event handler) | Schema and pipeline events, through a queue | View drift flags. |
| `revalidate_views` (sweep) | Schedule, every `EntityViewDrift.SWEEP_SCHEDULE_HOURS` hours | Re-check every published view. |
| `lineage_projector` | Four event rules, through a queue, concurrency 50 | Lineage graph. |
| `graph_sync` | A FIFO subscriber or classic rule, through a FIFO queue | Entity and asset graph. |
| `identity_resolution` | `EntityCreated`, through a FIFO queue | Merge and review proposals. |
| `erasure` handler | Asynchronous invoke by the API, `FaceIndexErasureRequested`, `TenantDeletionRequested`, and the `purge-sweep` and `purge-resume` schedules | Purge sagas, index erasure, tenant erasure. |
| `erasure` sweeper | Schedule, daily | Retention and reconciliation. |
| `projection_verifier` | Invoked by the purge saga | Report remaining projections of a purging entity. |
| `count_drift` | Schedule, daily | Compare projected link counts with `REL#` rows. |
| `cursor_key_rotation` | Secrets Manager rotation, every 30 days | Rotate the cursor-signing key. |
| `provision_face_index` | Tenant lifecycle events, the deploy-time seed and a schedule every 6 hours | Face-index projection and default indexes. |

The purge schedules run every 5 minutes for `purge-resume`, which always exists, and every
`entities.trash.sweep_interval_minutes` for `purge-sweep`, which exists only when
`entities.trash.auto_purge_enabled` is true.

## Stores

| Store | Content |
|---|---|
| `entities-data` | Entity partitions and sparse indexes, with a stream. See [data model](data-model.md). |
| `entities-control` | Catalogs, leases, jobs and idempotency records, with a time-to-live attribute. |
| `entity-views` | View definitions. |
| OpenSearch | Tenant `entities` content index, `entity-activity-0001`, `entities-vectors-0001`. |
| Neptune Database Serverless | The graph projection. |
| Display bucket | Key-art objects. |
| Rekognition | Tenant face collections. |
| Secrets Manager | The cursor-signing key `entities-cursor-key`. |

The two entity tables take their removal policy, deletion protection and point-in-time recovery window
from `entities.storage`.

## Alarms

| Alarm | Fires when |
|---|---|
| `ActivityPending{Event,Index}Alarm` | Activity has been pending a sink longer than `entities.alarms.relay_pending_age_minutes`. |
| `ActivityRelayIteratorAgeAlarm` | The relay is behind the stream by more than `entities.alarms.relay_iterator_age_minutes`. |
| `ActivityRelayFailedAlarm` | The relay reports failed rows. |
| `EntityCountDriftAlarm`, `EntityCountDriftErrorsAlarm` | The drift check reports any mismatch, or fails. |
| `EntityBatchRejectedRateAlarm` | The share of rejected batch operations exceeds `entities.alarms.batch_rejected_percent`. |
| `EntitySizeRefusalsAlarm` | Size refusals occur. |
| `EntityPurgeWorkerErrors`, `EntityPurgeResumerSilent` | The purge worker errors, or the resumer stops running. |
| Purge job and Trash alarms | A purge job stops progressing (`PurgeJobOldestDueSeconds`) or an entry is overdue (`TrashOldestOverdueSeconds`). |
| `LineageProjectorLagAlarm` | The oldest queued lineage event is over 5 minutes old for 3 periods. |
| `EntityView*Alarm` | Drift, sweep stall, sweep failure, seed gap or unchecked views. |
| `FaceIndexSeedGapsAlarm` | A tenant keeps needing face-index repair. |

Every worker queue has a dead-letter queue with a depth alarm. The runbooks are
`openwiki/runbooks/runbook-entity-activity-relay.md`, `openwiki/runbooks/runbook-entity-count-drift.md`,
`openwiki/runbooks/runbook-entity-purge.md` and `openwiki/runbooks/runbook-entity-restore-cutover.md`.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Infrastructure architecture](../../concepts/infrastructure-architecture.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (133 routes, verified from decorators)

- **GET** (60): `/entities`, `/entities/<entity_id>`, `/entities/<entity_id>/activity`, `/entities/<entity_id>/affiliations`, `/entities/<entity_id>/context-summary`, `/entities/<entity_id>/evidence`, `/entities/<entity_id>/faces`, `/entities/<entity_id>/faces/appearances`, `/entities/<entity_id>/graph`, `/entities/<entity_id>/key-art`, `/entities/<entity_id>/metadata/<namespace>/diff`, `/entities/<entity_id>/metadata/<namespace>/versions`, `/entities/<entity_id>/observations`, `/entities/<entity_id>/purge`, `/entities/<entity_id>/relationships`, `/entities/<entity_id>/rollups`, `/entities/<entity_id>/sections/assets`, `/entities/<entity_id>/sections/relationships`, `/entities/<entity_id>/versions`, `/entities/<entity_id>/versions/diff`, `/entities/<entity_id>/voices`, `/entities/art-credits`, `/entities/assets/<asset_id>/graph`, `/entities/assets/<asset_id>/relationships`, `/entities/assets/<asset_id>/rollups`, `/entities/by-evidence`, `/entities/face-collection`, `/entities/faces/labels`, `/entities/faces/proposals`, `/entities/facets`, `/entities/geo/geocode`, `/entities/geo/places/<place_id>`, `/entities/geo/reverse`, `/entities/geo/suggest`, `/entities/graph/model`, `/entities/identity/human-decisions`, `/entities/lineage/traverse`, `/entities/maps/glyphs/<font_stack>/<range_name>`, `/entities/maps/sprites/<file_name>`, `/entities/maps/static`, `/entities/maps/style-descriptor`, `/entities/maps/tiles/<z>/<x>/<y>`, `/entities/match-exclusions`, `/entities/relationship-types`, `/entities/representations/<representation_id>/provenance`, `/entities/search/semantic`, `/entities/settings/faces`, `/entities/settings/voiceprints`, `/entities/trash`, `/entities/types`, `/entities/voices/labels`, `/entities/voices/proposals`, `/entity-views`, `/entity-views/<entity_type_id>`, `/entity-views/<entity_type_id>/rebuild`, `/entity-views/<entity_type_id>/template-diff`, `/entity-views/<entity_type_id>/versions`, `/entity-views/<entity_type_id>/wizard`, `/entity-views/overview`, `/entity-views/resolve`
- **POST** (52): `/entities`, `/entities/<entity_id>/archive`, `/entities/<entity_id>/erase`, `/entities/<entity_id>/evidence`, `/entities/<entity_id>/faces`, `/entities/<entity_id>/merge`, `/entities/<entity_id>/metadata/<namespace>/versions/<n>/promote`, `/entities/<entity_id>/metadata/<namespace>/versions/<n>/rollback`, `/entities/<entity_id>/observations/move`, `/entities/<entity_id>/promote`, `/entities/<entity_id>/purge`, `/entities/<entity_id>/relationships`, `/entities/<entity_id>/restore`, `/entities/<entity_id>/verify`, `/entities/assets/<asset_id>/relationships`, `/entities/batch`, `/entities/batch-get`, `/entities/bulk/delete`, `/entities/faces/clusters/<cluster_id>/merge`, `/entities/faces/clusters/<cluster_id>/person`, `/entities/faces/clusters/<cluster_id>/split`, `/entities/faces/clusters/bind`, `/entities/faces/clusters/resolve`, `/entities/faces/clusters/retire`, `/entities/faces/proposals`, `/entities/faces/resolve`, `/entities/faces/transient-collections`, `/entities/geo/parse`, `/entities/identify`, `/entities/identity/conflicts`, `/entities/identity/evidence-agreements`, `/entities/identity/name-variant-scan`, `/entities/import/omc`, `/entities/match-exclusions`, `/entities/resolve`, `/entities/trash/empty`, `/entities/trash/empty/preview`, `/entities/voices/<cluster_id>/merge`, `/entities/voices/<cluster_id>/person`, `/entities/voices/<cluster_id>/split`, `/entities/voices/bind`, `/entities/voices/proposals/<proposal_id>/decide`, `/entities/voices/resolve`, `/entity-views`, `/entity-views/<entity_type_id>/archive`, `/entity-views/<entity_type_id>/publish`, `/entity-views/<entity_type_id>/rebuild`, `/entity-views/<entity_type_id>/rebuild/accept`, `/entity-views/<entity_type_id>/rollback`, `/entity-views/wizard/draft`, `/entity-views/wizard/generate`, `/entity-views/wizard/plan`
- **PUT** (7): `/entities/<entity_id>/key-art/<slot>`, `/entities/<entity_id>/location`, `/entities/<entity_id>/primary-asset`, `/entities/settings/faces`, `/entities/settings/voiceprints`, `/entity-views/<entity_type_id>/draft`, `/entity-views/<entity_type_id>/wizard`
- **PATCH** (2): `/entities/<entity_id>`, `/entities/<entity_id>/metadata`
- **DELETE** (12): `/entities/<entity_id>`, `/entities/<entity_id>/evidence/<modality>/<evidence_key>`, `/entities/<entity_id>/evidence/face`, `/entities/<entity_id>/evidence/voice`, `/entities/<entity_id>/faces/<face_id>`, `/entities/<entity_id>/key-art/<slot>`, `/entities/<entity_id>/relationships/<relationship_id>`, `/entities/faces/transient-collections/<collection_id>`, `/entities/match-exclusions/<entity_a>/<entity_b>`, `/entity-views/<entity_type_id>/draft`, `/entity-views/<entity_type_id>/rebuild`, `/entity-views/<entity_type_id>/wizard`

## Events

Defined in `domain/events.py` (20): `EntityMerged`, `EntityCreated`, `EntityUpdated`, `EntityDeleted`, `EntityTrashed`, `EntityPurging`, `EntityPurged`, `EntityRestored`, `FaceIndexErasureRequested`, `TenantDataErased`, `RelationshipCreated`, `AssetRelationshipCreated`, `RelationshipUpdated`, `RelationshipDeleted`, `VoiceprintPurgeRequested`, `FacePurgeRequested`, `IdentityProposalOpened`, `IdentityProposalClosed`, `IdentityProposalApplyFailed`, `IdentityNameScanRequested`.

Confirmed emitted via direct `publish_event(Class(...))` (10): `EntityDeleted`, `EntityPurged`, `EntityPurging`, `FaceIndexErasureRequested`, `FacePurgeRequested`, `IdentityNameScanRequested`, `IdentityProposalApplyFailed`, `IdentityProposalClosed`, `RelationshipUpdated`, `VoiceprintPurgeRequested`.

Also emitted via factory/helper call(s): `deleted_event()`, `make_view_lifecycle_event()`, `opened_event()`.

> Emission also uses indirection (event_factory), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `asset-metadata-updated`, `block-archived`, `block-deprecated`, `block-presentation-updated`, `block-settings-updated`, `block-version-archived`, `block-version-deprecated`, `block-version-published`, `collection-item-added`, `collection-item-removed`, `content-index-reconciled`, `entity-created`, `entity-merged`, `entity-metadata-updated`, `entity-purged`, `entity-purging`, `entity-restored`, `entity-trashed`, `metadata-alias-updated`, `node-run-completed`, `node-run-started`, `representation-registered`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`,
                    `, `AssetMetadataUpdated`, `AssetMovedToTrash`, `AssetPermanentlyDeleted`, `AssetReclassified`, `AssetRelationshipCreated`, `AssetRestoredFromTrash`, `CollectionItemAdded`, `CollectionItemRemoved`, `EmbeddingSetReady`, `EntityCreated`, `EntityDeleted`, `EntityMerged`, `EntityMetadataUpdated`, `EntityPurged`, `EntityUpdated`, `EventTypes.BLOCK_ARCHIVED`, `EventTypes.BLOCK_DEPRECATED`, `EventTypes.BLOCK_PRESENTATION_UPDATED`, `EventTypes.BLOCK_SETTINGS_UPDATED`, `EventTypes.BLOCK_VERSION_ARCHIVED`, `EventTypes.BLOCK_VERSION_DEPRECATED`, `EventTypes.BLOCK_VERSION_PUBLISHED`, `ExecutionCompleted`, `ExecutionFailed`, `ExecutionStarted`, `FaceIndexErasureRequested`, `FacePurgeRequested`, `MetadataAliasUpdated`, `ModelInvoked`, `NodeRunCompleted`, `NodeRunStarted`, `PipelineCreated`, `PipelineCreatedFromTemplate`, `PipelineDeleted`, `PipelineDeployed`, `PipelineUpdated`, `RelationshipCreated`, `RelationshipDeleted`, `RelationshipUpdated`, `RepresentationRegistered`, `ReviewDecisionSubmitted`, `VoiceprintPurgeRequested`, `s
                    # production metadata mirror — bindings must re-resolve.
                    `, `s `resolvable_major` moves down, so a
                    # field filter is not validated against a major new writes no longer use.
                    SchemaSvc.EventTypes.BLOCK_VERSION_DEPRECATED,
                    SchemaSvc.EventTypes.BLOCK_VERSION_ARCHIVED,
                    # A mutable presentation PATCH re-labels the catalog row
                    # (title/subtitle/thumbnail pointers, plural, columns)
                    # without a publish. Absent here, an author`, `s field values, which
                    # the document carries as `metadata_fields` for filter, sort and counts.
                    # The indexer ignores the asset scope.
                    `

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (19)

`activity_relay`, `collection_ids`, `count_drift`, `cursor_key_rotation`, `derive_depictions`, `erasure`, `graph_sync`, `identity_proposals`, `identity_resolution`, `identity_review_apply`, `index_entities`, `lineage_projector`, `project_read_plane`, `project_schema_types`, `projection_verifier`, `provision_face_index`, `revalidate_views`, `rollup`, `update_entity_embedding`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (58)

`action_slots`, `activity`, `asset_access`, `auto_merge`, `batch_plan`, `core_versions`, `depiction_derivation`, `edge_metadata`, `edge_time`, `entity_types`, `errors`, `events`, `evidence`, `face_collection`, `face_registry`, `face_settings`, `field_summary`, `geo`, `graph_contract`, `graph_models`, `graph_schema`, `hierarchy`, `identity`, `key_art`, `lineage_ids`, `lineage_traversal`, `link_authority`, `metadata_enforcement`, `metadata_fields`, `metadata_models`, `metadata_service`, `metadata_write`, `name_match`, `omc_import`, `operations`, `person_resolution`, `placeholders`, `primary_asset`, `provenance`, `read_plane`, `relationship_identity`, `relationship_types`, `relationships`, `schema_events`, `schema_validator`, `view_definitions`, `view_diff`, `view_drift`, `view_generation`, `view_overview`, `view_readopt`, `view_semantics`, `view_update_availability`, `voice_evidence`, `voice_registry`, `wizard_rules`, `workflow_projection`, `write_errors`

## DynamoDB tables (declared in service stack)

`NeptuneGraph.ENTITIES_CONTROL_TABLE_NAME`, `NeptuneGraph.ENTITIES_DATA_TABLE_NAME`, `NeptuneGraph.ENTITY_VIEWS_TABLE_NAME`

## shared_utilities imports (AST)

`(root)`, `agent_runs`, `api_helpers`, `block_versions`, `collection_membership`, `content_indexes`, `content_mapping`, `directory`, `display_art`, `document_events`, `dynamo_utils`, `entity_redirects`, `event_constants`, `events`, `exceptions`, `fifo_batch`, `health_route`, `identity_features`, `loose_index`, `metadata_gate`, `metadata_grants`, `metadata_grants_resolution`, `models`, `name_normalization`, `namespace_governance`, `pagination`, `provenance`, `request_context`, `reserved_tenants`, `runtime_registry`, `schema_client`, `service_signing`, `service_urls`, `sqs_send`, `system_identity`, `tenant_index`, `time_utils`
<!-- generated:facts:end -->
