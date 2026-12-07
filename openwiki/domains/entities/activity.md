---
type: Domain Topic
title: Entities Activity, event outbox and relay
description: How every entity write records an Activity row and its domain events in one transaction, how the relay delivers them, and how the Activity read route filters and pages.
status: draft
owners:
- media-platform
sources:
- id: entity-activity-domain
  title: backend/src/entities/domain/activity.py
  resource: ../../../backend/src/entities/domain/activity.py
- id: entity-writes
  title: backend/src/entities/infra/entity_writes.py
  resource: ../../../backend/src/entities/infra/entity_writes.py
- id: activity-index
  title: backend/src/entities/infra/activity_index.py
  resource: ../../../backend/src/entities/infra/activity_index.py
- id: cursors
  title: backend/src/entities/infra/cursors.py
  resource: ../../../backend/src/entities/infra/cursors.py
- id: entity-activity-route
  title: backend/src/entities/api/routes/entity_activity.py
  resource: ../../../backend/src/entities/api/routes/entity_activity.py
- id: relay-logic
  title: backend/src/entities/workers/activity_relay/logic.py
  resource: ../../../backend/src/entities/workers/activity_relay/logic.py
- id: relay-handler
  title: backend/src/entities/workers/activity_relay/handler.py
  resource: ../../../backend/src/entities/workers/activity_relay/handler.py
- id: relay-sweeper
  title: backend/src/entities/workers/activity_relay/sweeper.py
  resource: ../../../backend/src/entities/workers/activity_relay/sweeper.py
- id: relay-purge
  title: backend/src/entities/workers/activity_relay/purge.py
  resource: ../../../backend/src/entities/workers/activity_relay/purge.py
- id: cursor-key-rotation
  title: backend/src/entities/workers/cursor_key_rotation/handler.py
  resource: ../../../backend/src/entities/workers/cursor_key_rotation/handler.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
---

# Entities Activity, event outbox and relay

## Overview

Every committed entity write records an Activity row in the same DynamoDB transaction as the
change. The row is both the audit history of the entity and the transactional outbox of the
change's domain events. A relay delivers each row to two sinks, EventBridge and the Activity
search index, and tracks each sink separately. Routes never call `publish_event` for entity writes.

## Rules and behaviour

### Recording

- Each write is one transaction (see [writes](writes.md)). It holds the change, a `CORE#V#`
  snapshot when `CORE` changes, and an Activity row for each affected entity. A write that
  affects two entities, such as a link or a merge, records a primary row on the entity it acts on
  and a mirror row on the other.
- The sort key is `ACT#{occurredAt}#{operationId}#{entityId}`. Operation ids are `op-` followed by 32
  hexadecimal characters. Timestamps are made strictly increasing within a process.
- The primary row stores the write's domain events. Event ids are the operation id, then
  `{operationId}.e{n}`, so a redelivered event carries the same id.
- Details larger than 64 KB inline are replaced by their hash. Raw prompt text is never stored in
  an Activity row; only a stamp of the run is.
- An Activity row has one sparse index key per sink: `RELAY_EVENT_PK`/`RELAY_EVENT_SK` (primary rows with
  events, `GSI_RELAY_EVENT`) and `RELAY_INDEX_PK`/`RELAY_INDEX_SK` (every row, `GSI_RELAY_INDEX`). A
  key is cleared only after its sink accepts the row.

Activity kinds: `entity.created`, `entity.updated`, `entity.primary_asset_changed`, `entity.trashed`,
`entity.restored`, `entity.merged`, `entity.absorbed`, `metadata.written`, `metadata.promoted`,
`metadata.rolled_back`, `relationship.added`, `relationship.removed`, `evidence.attached`,
`evidence.removed`, `face.attached`, `face.removed`, `match_exclusion.added`,
`match_exclusion.removed`, `art.set` and `art.removed`.

Actor types, taken from the provenance stamp's origin, are `user`, `api_key`, `service`, `system`,
`pipeline`, `agent` and `connector`.

### Delivery

```mermaid
flowchart LR
    write[Entity write] --> txn[(entities-data transaction)]
    txn --> stream[Table stream]
    stream --> fast[Relay: stream handler]
    sweep[Relay: sweeper, every 5 minutes] --> txn
    fast --> bus{{Event bus}}
    fast --> idx[(Activity index)]
    sweep --> bus
    sweep --> idx
    bus --> consumers[Projection workers]
    bus --> purge[Activity purge]
    purge --> idx
```

The diagram shows the two delivery paths of the relay, the stream handler and the sweeper, and the
two sinks they feed.

- **Fast path.** `handler.handler` reads the `entities-data` stream, filtered to inserts whose
  sort key begins with `ACT#`. The mapping uses batches of up to 100, a one-second window, partial
  batch failures, bisect-on-error, 5 retries and a maximum record age of 6 hours. Exhausted
  batches go to a KMS-encrypted dead-letter queue as coordinates, never payloads.
- **Durable path.** `sweeper.handler` runs every 5 minutes. For each sink it queries the sparse
  index in each of the 16 shards for rows older than `ACTIVITY_RELAY_GRACE_SECONDS` (120 by
  default) and delivers them. It does not depend on the 24-hour stream.
- **At-least-once.** A crash between a sink and the key clear repeats the sink. Index writes use a
  stable document id, and event ids are stable, so a repeat is harmless.
- **Event sink.** Events go through `shared_utilities.events.put_outbox_entries`, which selects the
  EventsV2 bus where `EVENT_BUS_ARN` is set and the classic bus otherwise. On EventsV2 the
  `DeduplicationId` is the stored event id, so a row relayed twice is reported deduplicated and
  counts as delivered. An entry whose stored detail does not parse, or has no `event_id`, is
  reported failed and never sent under a made-up id. It stays pending and the age alarm reports it.
- **Independent sinks.** An OpenSearch outage delays history and does not hold back event consumers.
- **Purge.** `workers/activity_relay/purge.py` consumes `EntityPurged` and deletes the entity's
  Activity documents. The purge saga runs outside the VPC and has no OpenSearch access, so this
  function, which shares the relay's role, does the deletion.

### Reading Activity

`GET /entities/{id}/activity` reads the `entity-activity-0001` index through the
`entity-activity-read` alias. The index is outside the `entities-*` search category, so only the
Entities service reads it. It needs `entities.activity:read`, answers newest first, and has no
table-scan fallback: an unavailable index answers `503 ACTIVITY_UNAVAILABLE`.

| Parameter | Meaning |
|---|---|
| `pageSize` | Default 50, at most 100. |
| `cursor` | A signed cursor. |
| `kind` | Comma-separated activity kinds. An unknown kind is a 400. |
| `actorType` | One actor type. |
| `runId`, `batchId` | Rows of one pipeline run or batch. |
| `from`, `to` | ISO-8601 bounds on `occurredAt`. An unparsable bound, or `from` after `to`, is a 400. |

Permissions are applied inside the query, before paging and counting, so neither rows nor the
group summaries include what the caller may not see:

| Rows of kind | Needs |
|---|---|
| `face.*` | `entities.faces:read` |
| `evidence.*` | `entities.evidence:read` |
| `match_exclusion.*` | `entities.match-exclusions:read` |
| `metadata.*` | A `write`, `promote` or `rollback` metadata grant on the row's namespace |
| `prompt.*` | `prompts:read` |

Related entities the caller cannot read, or that do not exist, come back as placeholders. A
related asset is a placeholder unless the caller holds `assets:read`. Related objects are
authorized in one batched check per object type, memoized for the request.

The response also carries group summaries by kind.

### Cursors

Activity, Trash and browse cursors are HMAC-signed with the secret named by
`ENTITY_CURSOR_SECRET_ARN` (`entities-cursor-key`). The signature covers the position and a binding
that the reader supplies again on each request: the caller, the entity and the filters. The binding
is not carried in the cursor, so a cursor presented with different filters or by another caller is
refused. The secret rotates every 30 days through `workers/cursor_key_rotation`, which stages a new
random value and promotes it. The previous version stays valid, so a cursor survives one rotation.
The rotation function's invoke permission for Secrets Manager carries `SourceAccount` and
`SourceArn`.

### Link counts

Entity detail and list responses read `relationshipCount` and `assetCount` live from the
relationship and asset-link documents of the search projection (`link_totals_many`, one `msearch`
per page). No counter is stored, so a new link shows on the next read of the projection. The daily
`count_drift` worker samples entities per tenant, counts their links from the authoritative `REL#`
rows with a strongly consistent query, compares them with the projection, rechecks mismatches after
a short wait, and publishes the number that still disagree as the metric `CountDrift`.

## Interfaces

| Route | Permission |
|---|---|
| `GET /entities/{id}/activity` | `entities.activity:read` |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `ACTIVITY_UNAVAILABLE` | 503 | The Activity index cannot answer. |

## Limits

| Limit | Value |
|---|---|
| Activity page size | Default 50, at most 100 |
| Inline Activity details | 64 KB |
| Relay grace period | `ACTIVITY_RELAY_GRACE_SECONDS`, 120 seconds |
| Pending-age alarm | `entities.alarms.relay_pending_age_minutes`, 15 minutes by default |
| Stream iterator-age alarm | `entities.alarms.relay_iterator_age_minutes`, 5 minutes by default |
| Cursor key rotation | 30 days |
| Count-drift sample | `entities.alarms.count_drift_sample_per_tenant`, 50 entities per tenant by default |

The relay emits the metrics `ActivityPendingOldestAge_event` and `ActivityPendingOldestAge_index`
in the namespace `MediaLake/EntityActivity`, plus `ActivityRelayed` and `ActivityRelayFailed`. The
operational procedures are in `openwiki/runbooks/runbook-entity-activity-relay.md` and
`openwiki/runbooks/runbook-entity-count-drift.md`.

## Related

- [Overview](overview.md)
- [Writes](writes.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
