---
type: Domain Reference
title: Me events
description: The events the Me service publishes and consumes, how they are delivered, and how the
  erasure worker handles deletion events.
status: draft
owners:
- media-platform
sources:
- id: me-events
  title: backend/src/me/domain/events.py
  resource: ../../../backend/src/me/domain/events.py
- id: me-erase-worker
  title: backend/src/me/workers/erase_user_data/handler.py
  resource: ../../../backend/src/me/workers/erase_user_data/handler.py
- id: users-service-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: shared-event-groups
  title: layers/shared-utilities/python/shared_utilities/event_groups.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_groups.py
- id: tenant-deletion-requested-schema
  title: contracts/events/tenant-deletion-requested.schema.json
  resource: ../../../contracts/events/tenant-deletion-requested.schema.json
- id: erasure-verification
  title: backend/src/audit/domain/erasure_verification.py
  resource: ../../../backend/src/audit/domain/erasure_verification.py
---

# Me events

## Overview

The Me service publishes five events with the source `media-lake.me`. None has a schema under
`contracts/events/`, so their classes in `backend/src/me/domain/events.py` are the definition. The
service consumes three events from other services to erase a person's preferences, and it publishes
`TenantDataErased` to acknowledge a tenant erasure. The event source is registered in the shared
event groups with the grouping keys `user_id` and `tenant_id`.

The platform adds `event_id` and `timestamp` to the detail of every published event, adds
`tenant_id` when the detail has none, and adds `correlation_id` and `performed_by` when the request
context carries them. The erasure worker runs outside an API request, so its `TenantDataErased`
event normally carries neither. The audit domain stores each `media-lake.` event, including
these. No other service subscribes to the events of the Me service.

## Delivery

- The Me API publishes after the write succeeds, with `publish_event`. There is no outbox, so an event
  that the bus refuses is lost. A refusal does not fail the request. It increments the `PublishFailed`
  metric in the `MediaLake/Events` namespace.
- `TenantDataErased` is published by the erasure worker after the deletion has finished.
- The erasure worker receives its input through a queue and is redriven on failure, as described in
  [Consumed events](#consumed-events).

## Emitted events

| Event | Published when | Detail fields |
|---|---|---|
| `SettingsUpdated` | `PATCH /me/settings` has written the settings. | `user_id`, `tenant_id`, `namespaces`: the namespace keys in the request. |
| `FavoriteAdded` | A favorite is added. | `user_id`, `tenant_id`, `item_id`, `item_type`. |
| `FavoriteRemoved` | A favorite is removed. | `user_id`, `tenant_id`, `item_id`, `item_type`. |
| `RecentAssetsCleared` | `DELETE /me/recent-assets` removed at least one row. | `user_id`, `tenant_id`, `removed_count`. |
| `TenantDataErased` | The worker has erased a deleted tenant's preferences. | `tenant_id`, `domain` (`me`), `records_deleted`, `erasure_contract_version`. |

Recording a recent asset, removing one recent asset, and every search history and saved search
operation publish no event.

`TenantDataErased` is the acknowledgement that the erasure verification of the audit domain waits
for. The verification lists `me` among the domains whose acknowledgement it expects, so a missing
acknowledgement keeps the tenant erasure unverified.

## Consumed events

| Event | Source | Action |
|---|---|---|
| `TenantDeletionRequested` | `media-lake.tenants` | Delete every `TENANT#{t}#USER#*` partition of the tenant, then publish `TenantDataErased`. |
| `MemberRemoved` | `media-lake.tenants` | Delete the partition `TENANT#{t}#USER#{u}` of that member. The person's `USER#{u}` settings remain. |
| `UserDeleted` | `media-lake.users` | Delete the partition `TENANT#{t}#USER#{u}`. When `identity_deleted` is not `false`, also delete `USER#{u}`. |

The schema of `TenantDeletionRequested` is the contract `openwiki/contracts/tenant-deletion-requested.md`.
The worker reads `tenant_id`, `user_id`, `identity_deleted` and `erasure_contract_version` from the
detail. `identity_deleted` defaults to true when absent. `erasure_contract_version` defaults to `1`
and is echoed in the acknowledgement.

### Delivery to the worker

A subscription on the application bus matches the sources `media-lake.tenants` and
`media-lake.users` with the three detail types. It feeds a managed queue named
`{prefix}-{env}-me-erase-user-data` through an EventBridge rule, or through the EventsV2 subscriber
where the Region has it. The worker reads the queue with partial-batch reporting.

| Setting | Value |
|---|---|
| Batch size | 10 |
| Maximum concurrency | 5 |
| Receives before dead-lettering | 5 |
| Main queue retention | 4 days |
| Rule delivery retries (classic rule path only) | 185 attempts, for at most 24 hours |
| Dead-letter queue retention | 14 days |

An event that EventBridge cannot deliver to the queue, and a record that the worker fails five times,
land in the same dead-letter queue, which supports replay.

### Worker behaviour

- A record whose body is not JSON is logged, counted as `MalformedRecordsDropped` and dropped.
- Any other failure is reported in `batchItemFailures`, so the record is redelivered and then
  dead-lettered. The worker acknowledges no erasure whose deletion did not finish. Deletion is
  idempotent, so redelivery is safe.
- `TenantDeletionRequested` with an empty tenant or with the tenant `default` deletes nothing, publishes
  no acknowledgement and logs a warning.
- `MemberRemoved` and `UserDeleted` without a `user_id` delete nothing. A detail type other than the
  three is ignored with a warning. Without `ME_TABLE_NAME`, the worker raises, so the retry and
  dead-letter path engages.
- A partition is deleted by querying its keys with a strongly consistent read and removing them in
  batches. A tenant is deleted by a consistent scan of the table filtered on the partition-key prefix
  `TENANT#{t}#USER#`, because the table has no tenant index and tenant deletion is rare.
- The worker counts `PreferencesErased` and `TenantPreferencesErased` by the number of items deleted.

## Related

- [Overview](overview.md)
- [Settings](settings.md)
- [Lists](lists.md)
- [Architecture](architecture.md)
- [Tenants](../tenants/overview.md)
- [Users](../users/overview.md)
- [Audit](../audit/overview.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
