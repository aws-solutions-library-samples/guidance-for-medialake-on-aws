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
| Draft publish | New version row, the superseded row, the draft delete and the block counters, in one transaction | `BlockVersionPublished` |
| Deprecate, archive | The major's live row, stored status and hash expected | `BlockVersionDeprecated`, `BlockVersionArchived` |
| Block config `PATCH` | The config row and the block's `publish_seq`, in one transaction | `BlockSettingsUpdated`, only when `indexing`, `loose_blob_index` or `applies_to` changed |
| Block `PATCH` | Block row, or the rename transaction | `BlockDeprecated` or `BlockArchived` on a status change; `BlockPresentationUpdated` on a presentation change |
| Block copy | Source block status | `BlockDeprecated`, when the source was active |
| Crop lane create | Its `1.0.0`, through the draft publish | `BlockVersionPublished` |
| Catalog seeder | Each new major, or the row alone for a stored major | `BlockVersionPublished` with tenant `SYSTEM` |

## Emitted events

| Event | Published when | Contract |
|---|---|---|
| `BlockVersionPublished` | A version is published: a new major, minor or patch. | `block-version-published`; page `openwiki/contracts/block-version-published.md` |
| `BlockVersionDeprecated` | A major's live row is deprecated. | `block-version-deprecated`; page `openwiki/contracts/block-version-deprecated.md` |
| `BlockVersionArchived` | A major's live row is archived. | `block-version-archived`; page `openwiki/contracts/block-version-archived.md` |
| `BlockDeprecated` | A block becomes deprecated, by `PATCH` or by a copy. | `block-deprecated`; page `openwiki/contracts/block-deprecated.md` |
| `BlockArchived` | A block is archived. | `block-archived`; page `openwiki/contracts/block-archived.md` |
| `BlockSettingsUpdated` | A block's index flags, loose-blob switch or applies-to change in place. | `block-settings-updated`; page `openwiki/contracts/block-settings-updated.md` |
| `BlockPresentationUpdated` | A block's presentation changes. | `contracts/events/block-presentation-updated.schema.json` |
| `ResourceRenamed`, `ResourceDeleted` | The name-history relay reads a name revision or tombstone row. | `contracts/events/resource-renamed.schema.json`, `contracts/events/resource-deleted.schema.json` |

Profiles, mounts and their events (`PathRemovalRequested`, `SchemaProfileUpdated`) were removed
with the composition model.

### Event content

- `BlockVersionPublished` carries the block identifier and namespace, the full `version` with its
  `major`, `minor` and `patch`, the block's `publish_seq`, the plane, the generated mapping and the queryable field names. It also carries the scope, display name, `applies_to` (a non-empty list on an entity block marks an extension, which the
  Entities service must not turn into a type),
  presentation, relationship contract, field summary and `updated_at`, which the Entities service
  needs to project types. The publish route and the catalog seeder send the same fields, and the
  contract declares every one of them. Both take the field summary from one function,
  `summarise_major` in `domain/field_summary.py`: it covers `entity` and `relationship` blocks
  only and is `null` for other scopes or when the summary is over 64 KiB, which consumers read
  as unknown. A test in `tests/schema/workers/test_published_event_matches_contract.py` checks
  that both builders set the same event fields by name, and that the seeder's event for every
  seeded major equals the route's event for the same records. A field that no consumer reads is not sent: the map from
  wire name to field identifier, the key policy and the content hash were removed on that rule. The
  mapping travels in the event, so consumers never read the Schema service back and the applied
  mapping is the one that was published.
- `BlockVersionPublished` also carries `field_types` (the declared type of every named field), `open`
  and `loose_blob_index`, which the indexers use to split a stored value into named and loose keys.
- `BlockSettingsUpdated` carries the block, namespace and scope, the new `publish_seq` (raised in the
  same conditional write as the config), the names of the settings that moved and the loose-blob
  switch after the change. A change with no index effect, such as display text or a governance
  policy, sends nothing. The mapping is not in the event: the reconciler reads it from
  `GET /schemas/mappings`, which is derived from the same settings.
- `BlockVersionDeprecated` and `BlockVersionArchived` carry the block, namespace, major and the
  full `version` of the live row they acted on.
  Archiving one major does not signal the removal of a block.
- `BlockDeprecated` marks a block lineage that accepts no new majors. Existing majors keep
  resolving.
- `BlockArchived` is the removal signal of a block. It has no restore counterpart.
- `BlockPresentationUpdated` carries the new and the previous presentation, the status and
  `updated_at`. A consumer compares the display roles inside the event. `updated_at` lets a
  consumer ignore a late older event.
- The lifecycle events carry the write tenant, which is `SYSTEM` when a platform caller edits a
  seeded block, and `performed_by`.

## Consumers

| Consumer | Event | Effect |
|---|---|---|
| Entities `project_schema_types` | `BlockVersionPublished`, `BlockSettingsUpdated`, `BlockPresentationUpdated`, `BlockDeprecated`, `BlockArchived`, `BlockVersionDeprecated`, `BlockVersionArchived` | Projects entity and relationship blocks into the type catalogs. |
| Entities read plane and view drift | `BlockVersionPublished`, `BlockSettingsUpdated`, `BlockPresentationUpdated`, `BlockDeprecated`, `BlockArchived` | Rebuilds display bindings and flags views whose bound field or type is retired. |
| Assets `project_namespace_eligibility` | `BlockVersionPublished`, `BlockSettingsUpdated` | Records whether each segment lane is searchable and, for every asset-scope and per-file (`representation`) block, its named fields, whether it is open and its loose-blob switch, ordered by `publish_seq`. |
| Indexes content-index reconciler | `BlockVersionPublished`, `BlockSettingsUpdated` | Applies the mapping to the tenant content indexes, comparing each block's `publish_seq`, so a minor is seen. A system event fans out over every tenant. |
| Templates lineage | `BlockArchived` | Marks an imported block that a tenant archived as not live. |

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
- [Architecture](architecture.md)
