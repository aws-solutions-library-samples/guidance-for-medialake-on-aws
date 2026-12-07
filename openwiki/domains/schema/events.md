---
type: Domain Reference
title: Schema events
description: The events the Schema service publishes and consumes, how it delivers them, and
  which services react to them.
status: draft
owners:
- media-platform
sources:
- id: schema-events
  title: backend/src/schema/domain/events.py
  resource: ../../../backend/src/schema/domain/events.py
- id: schema-events-gateway
  title: backend/src/schema/infra/events.py
  resource: ../../../backend/src/schema/infra/events.py
- id: schema-outbox-sweep
  title: backend/src/schema/workers/outbox_sweep/handler.py
  resource: ../../../backend/src/schema/workers/outbox_sweep/handler.py
- id: schema-path-removal
  title: backend/src/schema/workers/path_removal/handler.py
  resource: ../../../backend/src/schema/workers/path_removal/handler.py
- id: schema-name-history-relay
  title: backend/src/schema/workers/name_history_relay/handler.py
  resource: ../../../backend/src/schema/workers/name_history_relay/handler.py
- id: shared-outbox
  title: layers/shared-utilities/python/shared_utilities/outbox.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/outbox.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: schema-construct
  title: infra/constructs/domain/schema_service.py
  resource: ../../../infra/constructs/domain/schema_service.py
---

# Schema events

## Overview

The Schema service publishes its events with source `media-lake.schema`. Where an event has a
schema, the schema in `contracts/events/` is the contract. The event classes are in
`backend/src/schema/domain/events.py`. Detail keys are snake_case. The type names come from
`shared_utilities.event_constants`, so the service never spells a source or a detail type itself.

## Delivery

Every event goes through the schema outbox.

- The route builds the event and records an outbox entry. The entry fixes the `event_id`, and
  keeps the event's own `tenant_id`, which is the partition that the write lands in.
- The repository writes the record and the outbox row in one `TransactWriteItems`. A lost condition
  on the record raises the error of the single write, such as `SCHEMA-063` or `SCHEMA-060`, and
  records nothing. With no `OUTBOX_TABLE_NAME` the write is a plain write and records no event.
- After the commit, the route publishes the entry and deletes the row once the bus accepts it. The
  publish never raises. A refused entry keeps its row.
- The sweep runs every minute and publishes each row older than one minute with the recorded
  `event_id`. EventsV2 deduplicates the repeat.
- An event whose envelope lacks a required field is logged as a warning and recorded anyway.

| Writer | Record write | Event |
|---|---|---|
| Publish | Version row, status `draft` expected | `BlockVersionPublished` |
| Deprecate, archive | Version row, stored status expected | `BlockVersionDeprecated`, `BlockVersionArchived` |
| Block `PATCH` | Block row, or the rename transaction | `BlockDeprecated` or `BlockArchived` on a status change; `BlockPresentationUpdated` on a presentation change |
| Block copy | Source block status | `BlockDeprecated`, when the source was active |
| Crop lane create | Major 1 | `BlockVersionPublished` |
| Mount delete | Profile and mount delete | `PathRemovalRequested` |
| Catalog seeder | Each new major, or the row alone for a stored major | `BlockVersionPublished` with tenant `SYSTEM` |

## Emitted events

| Event | Published when | Contract |
|---|---|---|
| `BlockVersionPublished` | A major becomes active. | `block-version-published`; page `openwiki/contracts/block-version-published.md` |
| `BlockVersionDeprecated` | A major is deprecated. | `block-version-deprecated`; page `openwiki/contracts/block-version-deprecated.md` |
| `BlockVersionArchived` | A major is archived. | `block-version-archived`; page `openwiki/contracts/block-version-archived.md` |
| `BlockDeprecated` | A block becomes deprecated, by `PATCH` or by a copy. | `block-deprecated`; page `openwiki/contracts/block-deprecated.md` |
| `BlockArchived` | A block is archived. | `block-archived`; page `openwiki/contracts/block-archived.md` |
| `BlockPresentationUpdated` | A block's presentation changes. | `contracts/events/block-presentation-updated.schema.json` |
| `PathRemovalRequested` | A mount is removed from a profile. | `contracts/events/path-removal-requested.schema.json` |
| `ResourceRenamed`, `ResourceDeleted` | The name-history relay reads a name revision or tombstone row. | `contracts/events/resource-renamed.schema.json`, `contracts/events/resource-deleted.schema.json` |

The `SchemaProfileUpdated` contract, `contracts/events/schema-profile-updated.schema.json` (see `openwiki/contracts/schema-profile-updated.md`), has no
emitter in the service.

### Event content

- `BlockVersionPublished` carries the block identifier and namespace, the major, the plane, the
  generated mapping, the queryable field names and the map from wire name to field identifier. It
  also carries the scope, display name, presentation, relationship contract, key policy, content
  hash and `updated_at`, which the Entities service needs to project types. The mapping travels in
  the event, so consumers never read the Schema service back and the applied mapping is the one that
  was published.
- `BlockVersionDeprecated` and `BlockVersionArchived` carry the block, namespace and major.
  Archiving one major does not signal the removal of a block.
- `BlockDeprecated` marks a block lineage that accepts no new majors. Existing majors keep
  resolving.
- `BlockArchived` is the removal signal of a block. It has no restore counterpart.
- `BlockPresentationUpdated` carries the new and the previous presentation, the status and
  `updated_at`. A consumer compares the display roles inside the event. `updated_at` lets a
  consumer ignore a late older event.
- `PathRemovalRequested` carries `profile_id`, `mount_id`, `block_id`, `major`,
  `profile_revision`, `removed_paths` (path and disposition) and `reindex_required`. It is grouped
  by `profile_id`.
- The lifecycle events carry the write tenant, which is `SYSTEM` when a platform caller edits a
  seeded block, and `performed_by`.

## Consumers

| Consumer | Event | Effect |
|---|---|---|
| Entities `project_schema_types` | `BlockVersionPublished`, `BlockPresentationUpdated`, `BlockDeprecated`, `BlockArchived`, `BlockVersionDeprecated`, `BlockVersionArchived` | Projects entity and relationship blocks into the type catalogs. |
| Entities read plane and view drift | `BlockVersionPublished`, `BlockPresentationUpdated`, `BlockDeprecated`, `BlockArchived` | Rebuilds display bindings and flags views whose bound field or type is retired. |
| Assets `project_namespace_eligibility` | `BlockVersionPublished` | Records whether each segment lane is searchable. |
| Indexes content-index reconciler | `BlockVersionPublished` | Applies the mapping to the tenant content indexes. A system event fans out over every tenant. |
| Templates lineage | `BlockArchived` | Marks an imported block that a tenant archived as not live. |
| Schema `path_removal` | `PathRemovalRequested` | Records the plan. |

## Path removal

The `path_removal` worker reads `PathRemovalRequested` from the `schema-path-removal` queue, which
the bus rule delivers to, in batches of up to 10 with partial-batch failure reporting. It writes one
`PATHREMOVAL#{profileId}#{mountId}#{profileRevision}` row in the owning tenant's partition, with a
conditional put, so a redelivery writes nothing. A message that lacks the tenant, profile, mount
or profile revision fails and retries. The worker edits no index. The Indexes service owns
mappings.

## Name history

The `name_history_relay` worker reads the schema table stream. It announces each inserted
`NAMEREV#` row as `ResourceRenamed` and each `TOMBSTONE#` row as `ResourceDeleted`. A record that
fails to announce is returned as a batch item failure, so only that record retries. The behaviour
lives in `shared_utilities.name_history_relay`. A block `PATCH` that changes the display name writes
a name revision, and a copy writes a revision that marks the source superseded.

## Outbox sweep

The `outbox_sweep` worker runs on a one-minute schedule. It publishes the rows that the writer
could not, and reports the metrics `OutboxSwept`, `OutboxPublishFailed`, `OutboxStuck`,
`OutboxOldestPendingSeconds` and `OutboxSweepErrors` with `service=schema-outbox-sweep`. Alarms
read those metrics.

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Profiles and composition](profiles.md)
- [Architecture](architecture.md)
