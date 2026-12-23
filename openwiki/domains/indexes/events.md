---
type: Domain Reference
title: Indexes events
description: The events the Indexes service publishes and consumes, how they are delivered, and which defined events no code publishes.
status: draft
owners:
- media-platform
sources:
- id: indexes-events
  title: backend/src/indexes/domain/events.py
  resource: ../../../backend/src/indexes/domain/events.py
- id: indexes-create-worker
  title: backend/src/indexes/workers/create_search_index/handler.py
  resource: ../../../backend/src/indexes/workers/create_search_index/handler.py
- id: indexes-delete-worker
  title: backend/src/indexes/workers/delete_search_index/handler.py
  resource: ../../../backend/src/indexes/workers/delete_search_index/handler.py
- id: indexes-service-construct
  title: infra/constructs/domain/index_service.py
  resource: ../../../infra/constructs/domain/index_service.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: shared-event-groups
  title: layers/shared-utilities/python/shared_utilities/event_groups.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_groups.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Indexes events

## Overview

The Indexes service publishes its events with source `media-lake.indexes`. The events describe the
lifecycle of search indexes and the reconcile runs of the per-tenant content indexes. Vector indexes and vector routes publish no events. Search index events have no
schema in `contracts/events/`, so their event classes in `backend/src/indexes/domain/events.py` and the
worker modules describe the payloads. The events group on the `index_id` field. The service
consumes two of its own events to drive its workers, plus the tenant and schema events listed below, and the Audit service records all of them.

## Delivery

- The API routes publish an event with `publish_event` after the record write succeeds. The routes
  do not read the result, and a failed or suppressed publish is not retried.
- The workers publish their outcome event after they update the record.
- The service does not use an outbox.
- Each payload carries its dataclass fields in `snake_case` and the platform's envelope fields,
  including `event_id` and `tenant_id`.
- A rule on the application bus delivers each request event to its worker. Each rule retries a
  failed invocation twice.

## Emitted events

| Event | Published by | Published when | Fields | Contract |
|---|---|---|---|---|
| `SearchIndexCreateRequested` | `POST /indexes/search-indexes` | A search index record is created. | `tenant_id`, `index_id`, `index_type`, `storage_backend` | — |
| `SearchIndexCreated` | Create worker | The physical index is provisioned and the record is `active`. | `tenant_id`, `index_id`, `index_type`, `storage_backend`, `physical_index_name` | — |
| `SearchIndexFailed` | Create worker | Provisioning raised an error and the record is `failed`. | `tenant_id`, `index_id`, `index_type`, `storage_backend`, `error_message` | — |
| `SearchIndexActivated` | `POST /indexes/search-indexes/<index_id>/activate` | A deactivated index is activated. | `tenant_id`, `index_id` | — |
| `SearchIndexDeactivated` | `POST /indexes/search-indexes/<index_id>/deactivate` | An active index is deactivated. | `tenant_id`, `index_id` | — |
| `SearchIndexDeleteRequested` | `DELETE /indexes/search-indexes/<index_id>` | A search index is moved to `deleting`. | `tenant_id`, `index_id` | — |
| `SearchIndexDeleted` | Delete worker | The physical index is removed and the record is `deleted`. | `tenant_id`, `index_id` | — |
| `ContentIndexReconciled` | Content index reconciler | A reconcile run of one family and tenant completes, whether or not anything changed. | `tenant_id`, `family`, `state`, `revision`, `mapped_fields`, `paths_added`, `paths_ready`, `flagged_paths`, `trigger` | `content-index-reconciled` |
| `TenantDataErased` | Content index reconciler | One family's indexes of a deleted tenant are erased. | `tenant_id`, `family`, `erased`, `erased_at`, `domain` (`indexes`) | `tenant-data-erased` |

After a run in which a mapping backfill finished, the reconciler also publishes one `DocumentIndexed`
for each asset or entity document the backfill covered, under the Assets or Entities source and with the
document's stored `doc_seq`. It reads them back with the backfill's own query, so the set is the
documents written since the path was published. Segment documents carry no document events. See the
audit of document writers in the Collections redesign records. Search consumes both events: it
re-registers the tenant's saved matches on an active `assets` or `entities` `ContentIndexReconciled`,
and its match worker evaluates each announced document against the new mapping (see
[saved matches](../search/saved-matches.md)).

`ContentIndexReconciled` and `TenantDataErased` group on `tenant_id`. `flagged_paths` maps `namespace.path` to the kind, type and the searchable, filterable and sortable flags of every flagged block path, so a consumer derives bindings without a schema call. See [content indexes](content-indexes.md).

The workers publish `SearchIndexCreated`, `SearchIndexFailed` and `SearchIndexDeleted` from definitions
of the event classes inside their own modules, with the same fields as the classes in
`domain/events.py`, and do not import `domain/events.py`.

The service publishes no mapping-drift event. The unused `SearchIndexMappingDriftDetected` class and
its `DriftSummary` payload were deleted.

## Consumed events

| Event | Source | Consumer |
|---|---|---|
| `SearchIndexCreateRequested` | `media-lake.indexes` | Create worker, through the rule `{resource_prefix}-{environment}-index-create-requested`. |
| `SearchIndexDeleteRequested` | `media-lake.indexes` | Delete worker, through the rule `{resource_prefix}-{environment}-index-delete-requested`. |
| Every event with a source that starts with `media-lake.` | The application bus | [Audit](../audit/overview.md), which records the events and maps the source `media-lake.indexes` to the resource type `search-index`. |
| `TenantCreated`, `TenantReactivated`, `TenantDeletionRequested` | `media-lake.tenants` | Each family's router. |
| `TenantDataErased` with `domain` `assets` or `entities` | `media-lake.assets`, `media-lake.entities` | The router of that family only (rule `ReconcileErasureAck`); it releases the index deletion. |
| `BlockVersionPublished`, `BlockSettingsUpdated` | `media-lake.schema` | The routers of the `assets` and `entities` families. |
| Sweep tick, every 15 minutes | EventBridge schedule | Each family's router. |

`contracts/consumers.json` registers this service as consuming `block-version-published`, `block-settings-updated`, `tenant-created` and `tenant-deletion-requested`.
