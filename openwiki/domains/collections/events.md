---
type: Domain Reference
title: Collections events
description: The events the Collections service publishes through its relay, the events it consumes, the realtime messages it pushes, and how each is delivered and kept idempotent.
status: draft
owners:
- media-platform
sources:
- id: collections-events
  title: backend/src/collections/domain/events.py
  resource: ../../../backend/src/collections/domain/events.py
- id: collections-stream-events
  title: backend/src/collections/domain/stream_events.py
  resource: ../../../backend/src/collections/domain/stream_events.py
- id: collections-realtime
  title: backend/src/collections/domain/realtime.py
  resource: ../../../backend/src/collections/domain/realtime.py
- id: collections-stream-relay
  title: backend/src/collections/infra/stream_relay.py
  resource: ../../../backend/src/collections/infra/stream_relay.py
- id: collections-relay-worker
  title: backend/src/collections/workers/relay/handler.py
  resource: ../../../backend/src/collections/workers/relay/handler.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: event-constants
  title: layers/shared-utilities/python/shared_utilities/event_constants.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_constants.py
---

# Collections events

## Overview

The Collections service publishes its events with source `media-lake.collections`. Each event has a
schema in `contracts/events/` named `collection-*.schema.json`, and `contracts/consumers.json`
registers who consumes it. Events carry identifiers and pointers, never bulk data. The builders are
in `backend/src/collections/domain/events.py`.

## Delivery

A service write never publishes. The API, the lifecycle worker, the saved-match consumer, the path
rewrite worker and the purge worker only write table rows. One function, the relay, reads the table
stream and publishes. A bus failure therefore cannot lose an event, and every event carries a
version that its consumers use for last-writer-wins.

```mermaid
flowchart LR
    writers[API and workers] --> table[(collections table)]
    table -- stream, both images --> relay[Relay]
    relay -- PutEvents --> bus{{Event bus}}
    relay -- RealtimePublishRequested --> bus
    relay -. failed records .-> dlq[Dead-letter queue]
    bus --> auth[Auth projection]
    bus --> ws[WebSocket transport]
    bus --> others[Audit, Notifications, Assets, Entities, Pipelines]
```

The diagram shows how a row change becomes events on the bus.

- **What the relay reads.** Core rows, item rows and rule rows, in batches of 25 or after 5
  seconds. It receives the old and the new image of each row.
- **How it decides.** It compares the images and never asks what the writer meant, so every writer
  is covered. A row that it cannot classify fails its record and ends in the dead-letter queue. A
  row of another partition kind that the table also holds (a collection type, a user's favorites, a
  grantee lookup, the erasure checkpoint) is not a collection's: the relay and the indexer skip it
  at debug level, count it as `skipped`, and fail nothing.
- **Event ids.** An id is `evt-` followed by 32 hex digits of a hash of the row key, the row's
  version, the event type and, when one change makes several events of a type, a qualifier. A
  redelivered record produces the same ids, and the timestamp is the stream record's creation time,
  not the clock. Consumers deduplicate on the id.
- **Versions.** Core events carry the row's `version`, item events carry `itemVersion`, rule events
  carry `ruleVersion`, and `CollectionMoved` and `CollectionAccessChanged` carry `pathVersion`. A
  removed row's version is its last version plus one.
- **Failure.** Events go out in as few `PutEvents` calls as the bus allows, and each entry is judged
  on its own. A record fails when any of its events is refused, and the stream retries it 3 times
  before it moves to the dead-letter queue, which has an alarm. When a record fails, every later
  record of the same collection in the batch fails too, so a retry replays them in order. Some may
  be published again under the same ids.
- **Metrics.** `EventsPublished`, `PublishFailures`, `RealtimePublished`, `RealtimeRejected` and
  `RelayLagSeconds`, the age of the oldest record in the batch.

## Emitted events

| Event | Published when | Main fields | Consumers |
|---|---|---|---|
| `CollectionCreated` | A core row is inserted. | `version`, `owner`, `parent_id`, `type_id`, `performed_by` | Audit, Pipelines |
| `CollectionUpdated` | `name`, `description`, `metadata`, `type_id` or `cover` changed. | `version`, `owner`, `type_id`, `changed_fields` | Audit, Pipelines |
| `CollectionMoved` | `parent_id` changed. | `old_parent_id`, `new_parent_id`, `pathVersion`, `version` | The path rewrite worker |
| `CollectionDeleted` | `status` became `deleted`. | `root_id`, `deleted_at`, `purge_at`, `version` | Audit |
| `CollectionRecovered` | `status` returned to `active`. | `root_id`, `recovered_at`, `version` | Audit |
| `CollectionPurged` | A core row is removed. | `root_id`, `purged_at` | Audit |
| `CollectionAccessChanged` | A row is inserted, or its status, owner, parent, path, path version, `inherit` or any grant's level or expiry changed, or it is removed. | `version`, `status`, `owner`, `parent_id`, `path`, `pathVersion`, `inherit`, `grants`, and `pathRewriteBlocked` (only ever `true`) | The Auth projection, the WebSocket transport |
| `CollectionGranted` | A user or team grant is new, or its level or expiry changed. A tenant-wide grant publishes none. | `collection_name`, `grantee`, `level`, `expires_at`, `granted_by` | Notifications, Audit |
| `CollectionGrantRevoked` | A user, team or tenant-wide grant is removed. | `collection_name`, `grantee`, `revoked_by`, `reason` (`manual`, `member_removed`, `user_deleted` or `team_deleted`) | Audit |
| `CollectionOwnerChanged` | `owner` changed. | `old_owner`, `new_owner`, `reason`, `performed_by` | Audit |
| `CollectionItemAdded` | An item became present: added by hand, matched by a rule or restored. | `ref`, `ref_key`, `kind`, `asset_id`, `itemVersion`, `addedVia`, `added_by` | Assets, Entities, Audit, Pipelines, the WebSocket transport |
| `CollectionItemRemoved` | An item stopped being present: removed, excluded, missed by the last rule or deleted. | `ref`, `ref_key`, `kind`, `asset_id`, `itemVersion`, `removedVia`, `removed_by` | Assets, Entities, Audit, Pipelines, the WebSocket transport |
| `CollectionRuleStateChanged` | A rule row is new, or its state or version changed, or it is removed. | `rule_id`, `ruleVersion`, `state`, `backfill` | Pipelines, the WebSocket transport |

The contracts are `contracts/events/collection-created.schema.json` and its siblings, one per event.

Every event above except `CollectionAccessChanged` and `CollectionRuleStateChanged` (derived
facts, not acts) carries an `activity` block for the Activity log, attached by `classify` through
`with_activity` and `ACTIVITY_BY_TYPE` (`backend/src/collections/domain/events.py`). The resource
is the collection, labelled with its name at the moment of the change (the grant events use their
own `collection_name`). The actor is the writer the row or event names (`performed_by`,
`granted_by`, `revoked_by`, `added_by` or `removed_by`); the relay has no request context, so the
actor has no display name. `CollectionPurged` has no actor.

Notes on specific events:

- `CollectionAccessChanged.grants` holds `users`, `teams` and `tenant`, each keyed by grantee id
  with the `level` and an optional `expiresAt`. `status` is `active`, `deleted` or `purged`. A
  purge publishes it with `purged` and the row's last version plus one. Every path rewrite of a
  descendant publishes it too.
- `CollectionItemAdded` and `CollectionItemRemoved` fire on a change of presence only. `addedVia`
  and `removedVia` are `manual` or `rule:{ruleId}`. The pipeline template that reacts to additions
  reads `collection_id` and `asset_id`, so those names are stable.
- `CollectionRuleStateChanged` has the state `deleted` once, when the rule row is removed. Its
  `backfill` holds `backfillId`, `hitCount` and `completedAt` when known.
- `CollectionOwnerChanged.reason` is `transfer`, `member_removed`, `user_deleted`, `team_deleted` or
  `reassign`.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `SavedMatchHit`, `SavedMatchMiss`, `SavedMatchBackfillCompleted`, `SavedMatchFailed` | `media-lake.search` | The saved-match consumer | [Rules](rules.md) |
| `CollectionMoved` | `media-lake.collections` | The path rewrite worker | [Hierarchy](hierarchy.md) |
| `AssetPermanentlyDeleted` | `media-lake.assets` | The lifecycle worker | [Lifecycle](lifecycle.md) |
| `ObjectDeleted` | `media-lake.connectors` | The lifecycle worker | Same as an asset deletion |
| `EntityDeleted`, `EntityMerged` | `media-lake.entities` | The lifecycle worker | Items removed or moved |
| `MemberRemoved`, `UserDeleted` | `media-lake.users` | The lifecycle worker | Owners, grants and favorites |
| `TeamDeleted` | `media-lake.teams` | The lifecycle worker | Owners and grants |
| `TenantDeletionRequested` | `media-lake.tenants` | The erasure sweeper | Erasure of the tenant |

Each rule on the bus feeds a queue with its own dead-letter queue. A queue that is not drained
raises an alarm when more than 1,000 messages are visible for three 5-minute periods. The
saved-match queue also carries `CollectionRuleJob` messages, sent directly to it, that continue a
sweep or a rule delete.

The erasure sweeper publishes `TenantDataErased` with `domain: collections` when it finishes. The
schema is `contracts/events/tenant-data-erased.schema.json`.

## Realtime messages

The relay also publishes `RealtimePublishRequested` events for the WebSocket transport. They are
best effort: a rejected message is counted and never fails a record, because the next change
replaces it and a client reloads on connect. A batch coalesces them to at most one message per
collection and type, and one tenant hint per tenant, so a 250-item add is one message.

| Channel | Message type | Sent when | Payload |
|---|---|---|---|
| `collections:collection:{collectionId}` | `collections.membership_changed` | An item became present or stopped being present. | `{"collectionId": ...}` |
| `collections:collection:{collectionId}` | `collections.order_changed` | A present item's order key changed. | `{"collectionId": ...}` |
| `collections:collection:{collectionId}` | `collections.rule_state_changed` | A rule's state or version changed. | `{"collectionId": ...}` |
| `collections:tenant:{tenantId}` | `collections.refresh` | A core row produced an event, or its automatic cover changed. | `{"hint": "refresh"}` |

The collection channel is access-checked when a client subscribes, and the transport drops the
subscription when `CollectionAccessChanged` lowers the subscriber's level below `viewer`. A message
carries no name, count, item id or rule id: it says that something changed, and the subscriber
reads what through the API under the access it holds. The tenant channel is open to every member
of the tenant, so it carries no id, name or count.

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Data model](data-model.md)
- [Sharing and access](sharing.md)
