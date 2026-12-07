---
type: Domain Reference
title: Collections events
description: The events the Collections service publishes and consumes, the realtime messages it pushes, and how each is delivered.
status: draft
owners:
- media-platform
sources:
- id: collections-events
  title: backend/src/collections/domain/events.py
  resource: ../../../backend/src/collections/domain/events.py
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-dependencies
  title: backend/src/collections/api/dependencies.py
  resource: ../../../backend/src/collections/api/dependencies.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: event-constants
  title: layers/shared-utilities/python/shared_utilities/event_constants.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_constants.py
---

# Collections events

## Overview

The Collections service publishes its events with source `media-lake.collections`. The classes in
`backend/src/collections/domain/events.py` define the fields of each event. The service has no
event contract schemas under `contracts/events/`, so these classes are the contract. Events carry
identifiers and pointers, not bulk metadata.

## Delivery

- **After the write.** A service operation publishes its events once the table write has
  succeeded. There is no outbox. A write that succeeds and whose event fails to publish leaves the
  change in place and loses the event. The service logs the failure and does not fail the request.
- **Best effort in workers.** The cleanup worker, the rule evaluator and the API publish through
  the same shared call. A publish error is logged and never fails cleanup or evaluation.
- **No event for some changes.** The service emits nothing for rule creation, update or deletion,
  for a purge, or for a reinclude.
- **Realtime messages.** A change to membership or order also pushes a message on the realtime
  transport (`RealtimePublishRequested`), to the channels `collections:collection:{collectionId}`
  and `collections:tenant:{tenantId}`. The message payload always carries `collectionId`.

  | Message type | Pushed when | Payload |
  |---|---|---|
  | `collections.membership_changed` | Items are added, removed or replaced. | `added`, `removed`, `itemCount`. |
  | `collections.order_changed` | An item is moved. | `refKey`, `position`. |
  | `collections.rule_evaluated` | A reconciliation added or removed an item. | `added`, `removed`, `assetCount`. |

## Published events

| Event | Emitted when | Fields besides `collection_id` and `tenant_id` |
|---|---|---|
| `CollectionCreated` | A collection is created. | `name`, `collection_type_id`, `owner_id`, `owner_team_id`, `parent_collection_id`, `membership_type`, `creation_source`, `performed_by`, `performed_at`. |
| `CollectionUpdated` | Fields change, or cover art is set or cleared. | `changes` (field to `{old, new}`), `version`, `performed_by`, `performed_at`. |
| `CollectionDeleted` | A collection is soft-deleted. A cascade emits one per collection. | `name`, `collection_type_id`, `owner_id`, `owner_team_id`, `asset_count`, `deletion_type` (`soft`), `recoverable_until`, `performed_by`, `performed_at`. |
| `CollectionRecovered` | A collection is recovered. | `performed_by`, `performed_at`. |
| `CollectionMoved` | A collection gets a new parent. | `old_parent_collection_id`, `new_parent_collection_id`, `performed_by`, `performed_at`. |
| `CollectionOwnershipTransferred` | Ownership moves to a team. | `source_team_id`, `target_team_id`, `performed_by`, `performed_at`. |
| `CollectionItemAdded` | One item is added, by a caller or by a rule. | `ref`, `ref_key`, `asset_id`, `added_by`, `added_via`, `new_item_count`. |
| `CollectionItemsRemoved` | Items are removed in one call, by a caller, a rule or the cleanup worker. | `ref_keys`, `asset_ids`, `removed_by`, `removed_via`, `new_item_count`. |
| `CollectionShared` | A member is added or changed. | `principal_type`, `principal_id`, `permission`, `shared_by`, `shared_at`, `expires_at`. |
| `ShareRevoked` | A member is removed. | `principal_type`, `principal_id`, `revoked_by`, `revoked_at`. |
| `CollectionFavorited` | A user favorites a collection. | `user_id`. |
| `CollectionUnfavorited` | A user removes a favorite. | `user_id`. |
| `DynamicRuleEvaluated` | An evaluation finishes. | `rule_id`, `rule_name`, `assets_added`, `assets_removed`, `total_matches`, `evaluation_duration_ms`, `triggered_by`. |
| `CollectionTypeCreated` | A collection type is created. | `type_id`, `name`, `performed_by`. No `collection_id`. |
| `CollectionTypeUpdated` | A collection type is updated. | `type_id`, `performed_by`. No `collection_id`. |
| `CollectionTypeDeleted` | A collection type is deleted. | `type_id`, `performed_by`. No `collection_id`. |

Notes on the fields:

- `added_via` and `removed_via` are `manual`, `rule`, `pipeline` or `portal_auto_assign`. The
  cleanup worker sets `removed_via` to `asset_deleted` and `removed_by` to `system`.
- `new_item_count` is the cached count before the call plus or minus the change. An item added by a
  rule reports 0, and a removal by the cleanup worker reports 0.
- `triggered_by` is `manual`, `scheduler`, `asset_metadata_updated` or `event`.
- `CollectionMoved` is not consumed by any worker of this service.
- The service's constants name the team events `TeamArchived` and `TeamRestored` as consumed, but no rule subscribes to them.
- The audit domain indexes events of source `media-lake.collections` as audit records of resource
  type `collection`.

## Consumed events

| Event | Source | Worker | Effect |
|---|---|---|---|
| `AssetPermanentlyDeleted` | `media-lake.assets` | `asset_cleanup` | Removes the asset's items from every collection. |
| `ObjectDeleted` | `media-lake.connectors` | `asset_cleanup` | Removes the items of the asset named by `inventory_id` or `asset_id`. |
| `AssetMetadataUpdated` | `media-lake.assets` | `rule_evaluator` | Evaluates every dynamic and hybrid collection of the event's tenant. |

The `AssetMetadataUpdated` schema is `contracts/events/asset-metadata-updated.schema.json`, and
its page is `openwiki/contracts/asset-metadata-updated.md`. The first two events have no schema
under `contracts/events/`. The cleanup rule routes a failed delivery to the `collections-cleanup`
queue after 2 retries, and the evaluator rules route to the `collections-rules` queue after 2
retries. See [items and ordering](membership.md) and [dynamic rules](rules.md).
