---
type: Domain Topic
title: Per-tenant content indexes
description: How the Indexes service creates, maps, announces and erases each tenant's assets, entities and vectors indexes, and how it lists them beside the registry records.
status: draft
owners:
- media-platform
sources:
- id: indexes-reconcile-worker
  title: backend/src/indexes/workers/content_index_reconcile
  resource: ../../../backend/src/indexes/workers/content_index_reconcile
- id: indexes-content-index-events
  title: backend/src/indexes/domain/content_index_events.py
  resource: ../../../backend/src/indexes/domain/content_index_events.py
- id: indexes-content-index-listing
  title: backend/src/indexes/infra/content_index_listing.py
  resource: ../../../backend/src/indexes/infra/content_index_listing.py
- id: indexes-content-index-paths
  title: backend/src/indexes/infra/content_index_paths.py
  resource: ../../../backend/src/indexes/infra/content_index_paths.py
- id: indexes-content-index-baselines
  title: backend/src/indexes/infra/content_index_baselines.py
  resource: ../../../backend/src/indexes/infra/content_index_baselines.py
- id: shared-tenant-index
  title: layers/shared-utilities/python/shared_utilities/tenant_index.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/tenant_index.py
- id: reconcile-construct
  title: infra/constructs/domain/content_index_reconcile.py
  resource: ../../../infra/constructs/domain/content_index_reconcile.py
- id: content-index-constants
  title: infra/constants/_services/content_index.py
  resource: ../../../infra/constants/_services/content_index.py
---

# Per-tenant content indexes

## Overview

Each tenant has three content indexes, one per family: `assets`, `entities` and `vectors`. The
`assets` family also holds the tenant's segment documents. The physical indexes are named
`assets_{tenant}_r001`, `entities_{tenant}_r001` and `vectors_{tenant}_r001`, and readers and
writers reach them through aliases. The Indexes service creates and maps them at runtime. A
reconciler per family makes the index match its sources and announces each run with
`ContentIndexReconciled`.

## Rules and behaviour

**One reconciler per family.** One worker package serves the three families. The stack deploys it
once per family with the environment variable `CONTENT_INDEX_FAMILY` set. Each family has a router
function, a FIFO queue and a reconciler function. The state of a tenant's index in one family is a
row in the Indexes config table under `CONTENTINDEX#{family}`.

**Triggers.** The router turns every trigger into FIFO messages.

| Trigger | Messages | Effect on the row |
|---|---|---|
| `TenantCreated`, `TenantReactivated` | One, for that tenant. | Creates the row when it is absent. |
| `TenantDeletionRequested` | One, for that tenant. | Tombstones the row. The `vectors` family, which has no owning domain, also erases its indexes now. |
| `TenantDataErased` of the owning domain (`assets` from `media-lake.assets`, `entities` from `media-lake.entities`) | One, for that tenant. | Erases the family's indexes, deletes the row and acknowledges. |
| `BlockSettingsUpdated` (`assets` and `entities` only) | The same messages as a publish, with the same triggers. | None. Reconciles an existing row. |
| `BlockVersionPublished` (`assets` and `entities` only) | One for a tenant block; one per row for a system block. | None. Reconciles an existing row. |
| Sweep, every 15 minutes | One per row of the family. | None. Reconciles an existing row. |

- A `BlockSettingsUpdated` event (an index flag, the loose-blob switch or `applies_to` changed in
  place) is routed like a publish. Its scope picks the family: asset scope the `assets` family,
  entity scope the `entities` family. The new mapping path reaches the tenant index in the next run
  because the block's `publish_seq` rose with the change. No new `trigger` value is needed.
- A `BlockVersionPublished` event concerns a family only when the block's scope maps onto that
  family's document kinds. Entity scope maps onto entity documents. Asset scope maps onto asset
  documents, or onto segment documents when the plane is `segment`. Other scopes map nothing.
- Every message carries a `trigger`, repeated on `ContentIndexReconciled`: `publish` (a tenant's own
  block publish), `platform-publish` (the fan-out of a block published under the reserved platform
  tenant), `lifecycle` (a tenant lifecycle or erasure event), `sweep` and `deploy`. A message that
  names none reads as `lifecycle`. A consumer that must act only after a platform publish, such as
  the entities read plane, filters on it, because the event is also published by every sweep.
- The fan-out reads the tenant list from the family's own rows, so a sweep does not depend on
  another service being available. A message from a fan-out never creates a row.
- The message group is `{family}#{tenant}`, so runs for one tenant and family are serial. The
  deduplication identifier is `{eventId}#{tenant}`.
- The router sends messages ten at a time. If the queue refuses an entry, the router raises and
  the whole trigger is redelivered.
- A lifecycle event without a tenant, or for the `SYSTEM` tenant, produces no message.

**A reconcile run.** The reconciler runs the shared nine-step loop in
`shared_utilities.tenant_index`.

1. A tombstoned row drops the message. A missing row drops it unless the trigger creates rows.
2. The index is created when its write alias is missing. A capacity guard runs first and can
   refuse the creation.
3. The reconciler reads the sources: the block catalog from the Schema service, for `assets` and
   `entities`. The `vectors` family reads no catalog. A failed read is never treated as an empty
   catalog.
4. It derives each mapped path from its type alone, for every path ever published.
5. It applies mapping additions one namespace at a time. A token is held from a bucket that limits
   concurrent `PUT _mapping` calls, and each addition is read back.
6. It starts a scoped backfill for the added paths of each namespace.
7. It polls the open backfills, resubmits any that failed or were lost, and marks paths ready.
   Paths that are mapped and still backfilling are `paths_added`. Paths that finish are
   `paths_ready`.
8. It re-reads the catalog revisions. If a publish landed during the run, it repeats the run, at
   most 5 times. A publish that lands after the cap waits behind the run in the same group.
9. It writes the row conditionally, with the state, the revision counter and the field count, and
   then the worker publishes the event.

The run ends in one of these row states.

| State | Meaning |
|---|---|
| `provisioning` | The row exists and the index is not yet reconciled. |
| `pending-schemas` | The catalog read failed. The index exists with its baseline and accepts writes. |
| `active` | The run completed. |
| `refused-capacity` | The capacity guard refused to create the index. |
| `tombstoned` | Tenant deletion was requested. The row exists only while the erasure runs; the erasure deletes it before it acknowledges. |

**Outcomes of a message.**

- A completed run publishes `ContentIndexReconciled`, even when nothing changed, so a consumer that
  missed one recovers on the next sweep. If the detail exceeds 1,048,576 bytes, the run fails with
  `CONTENT_INDEX_EVENT_TOO_LARGE` and the message is retried. If the publish returns nothing, the
  run fails with `CONTENT_INDEX_EVENT_NOT_PUBLISHED`.
- A failed catalog read raises `CONTENT_INDEX_PENDING_SCHEMAS` (503), so the message is
  redelivered until the Schema service answers.
- A refused creation publishes nothing. The row says `refused-capacity`, the alarm is raised and
  the next sweep tries again.
- A message for another family fails with `CONTENT_INDEX_WRONG_FAMILY`.
- The queue reports partial batch failures, so one tenant's failed run does not redeliver another
  tenant's message.

**Erasure.** On `TenantDeletionRequested` the reconciler tombstones the row and stops there for a
family that has an owning domain. The family's indexes are deleted only when the owner's own
`TenantDataErased` arrives (`ERASURE_OWNERS` in `tenant_index.py`, mirrored by
`ContentIndex.ERASURE_OWNERS` and the `ReconcileErasureAck` rule). The reason is a race: the
indexers recognise an erasing tenant by a signal the owner's erasure worker writes (the assets
`TENANTERASURE#` marker, the entities lifecycle row set to `deleted`), and the worker writes it some
time after the request. An index deleted at the request could be written to in that gap, which
parked the write and ended in an ERROR. The owner acknowledges after the signal exists, so no index
is missing before a signal does, and a write after the deletion finds it (the entities row stays; the
assets marker is gone by then and the asset rows with it, which the indexer also treats as erased). The
reconciler then deletes the family's
indexes, deletes the row itself (the tombstone has stopped every run in flight, and a run queued
behind it drops on a missing row, so nothing outlives the tenant in the table) and publishes `TenantDataErased` with `domain` set to `indexes`, one per family. The
Audit service waits for the `indexes` acknowledgement before it verifies a tenant deletion. A
failed publish raises `CONTENT_INDEX_ACK_NOT_PUBLISHED` and the run is retried. The run is
idempotent.

**Baseline deployment.** A custom resource per family carries a fingerprint of the family's
baseline file, so it runs again when the baseline changes. It creates the `default` tenant's row
and index when they are absent, applies baseline additions to every live tenant index, and
enqueues a reconcile for every row. Deleting the resource does nothing. A failure fails the
deployment.

**Listing.** `GET /indexes/search-indexes` lists the caller's content indexes beside the registry
records, and `GET /indexes/search-indexes/{indexId}` returns one of them.

**Path readiness.** `GET /indexes/content-indexes/{family}/paths?namespace={namespace}` (`search:read`)
answers, from the caller's own row, whether each path a block namespace maps into the `assets` or
`entities` index has been applied. It reads the Indexes table only and never calls the search
cluster. The `vectors` family and an unknown family answer `404`, a missing `namespace` answers
`400`, and a tenant with no row for the family answers `404`.

| Row record | Path `state` |
|---|---|
| Path is `ready` (mapped and backfilled) | `applied` |
| Path is `pending` or `backfilling` | `pending` |
| Path is `backfilling` and its namespace's backfill has failed on 2 consecutive reconcile runs | `failed`, with the recorded reason |
| Path is `pending` and the row's `error` holds `{namespace}: {reason}`, or the index was refused with `capacity: ...` | `failed`, with the reason, cut at 300 characters |

The response also carries `indexState`, `lastRunAt` and `revision`, the ledger revision the last run
read for the namespace. A path the row does not list was either never reconciled or was already in
the mapping. A reader decides by comparing the block's `publish_seq` with `revision`: at or below it
the namespace has been reconciled, above it the run has not happened yet. A catalog outage
(`schemas: ...`) is a retry and leaves paths `pending`.

**A backfill that keeps failing.** Step 7 polls each open backfill. A task that finished with
failures, or that the cluster cannot find, is resubmitted and recorded in the row's
`backfillFailures` for its namespace: the number of consecutive runs that found it failed, the
reason (cut at 300 characters) and when. A run counts one failure per namespace however many times it
loops. A backfill that finishes clean removes the entry, so the count starts again from 1 after a
repair. The rule for the screen: one failed run leaves the paths `pending`, because the next sweep
usually repairs it and the screen must not flip to `failed` and back. The second consecutive failed
run (`BACKFILL_FAILED_AFTER` in `tenant_index.py`) makes the namespace's `backfilling` paths
`failed`. The paths themselves stay `backfilling` in the row and the resubmitted backfill keeps
running, so a later clean finish turns them `ready` and `applied`. `ContentIndexReconciled` does not
carry the failure.

- The first page, without a cursor, carries at most one content index per family, ahead of the
  registry records. A later page carries registry records only, and the registry cursor is
  unaffected.
- The `indexType`, `status` and `storageBackend` filters apply to the content indexes as well.
- A content index record is a system record, so delete is refused for it. It carries `family`
  and `state` in addition to the registry fields, and both are absent on a registry record.
- `status` is the row state mapped onto the registry vocabulary.

| Row state | `status` |
|---|---|
| `provisioning` | `creating` |
| `pending-schemas` | `pending` |
| `active` | `active` |
| `refused-capacity` | `failed` |
| `tombstoned` | `deleting` |

The single-index route looks in the registry first and then in the caller's content indexes.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> provisioning: TenantCreated
    provisioning --> active: run completes
    provisioning --> pending_schemas: catalog read fails
    provisioning --> refused_capacity: capacity guard refuses
    pending_schemas --> active: catalog read succeeds
    refused_capacity --> active: sweep creates the index
    active --> tombstoned: TenantDeletionRequested
    pending_schemas --> tombstoned: TenantDeletionRequested
    refused_capacity --> tombstoned: TenantDeletionRequested
```

The diagram shows the states of a content index row and what moves a row between them.

## Interfaces

| Interface | Detail |
|---|---|
| `GET` `/indexes/search-indexes` and `GET` `/indexes/search-indexes/{indexId}` | Include the caller's content indexes. See [API](api.md). |
| `GET` `/indexes/content-indexes/{family}/paths` | Per-path readiness of one block namespace, from the row. See [API](api.md). |
| `ContentIndexReconciled` | Published with source `media-lake.indexes`. See [events](events.md). |
| `TenantDataErased` | Published with source `media-lake.indexes`. See [events](events.md). |

## Errors

| Code | Status | Condition |
|---|---|---|
| `CONTENT_INDEX_PENDING_SCHEMAS` | 503 | The catalog read failed. The message is retried. |
| `CONTENT_INDEX_EVENT_TOO_LARGE` | 500 | The `ContentIndexReconciled` detail exceeds the entry limit. |
| `CONTENT_INDEX_EVENT_NOT_PUBLISHED` | 500 | The `ContentIndexReconciled` publish returned nothing. |
| `CONTENT_INDEX_ACK_NOT_PUBLISHED` | 500 | The `TenantDataErased` publish returned nothing. |
| `CONTENT_INDEX_WRONG_FAMILY` | 500 | A message for one family reached another family's reconciler. |
| `CONTENT_INDEX_NO_ROW` | 500 | A completed run has no row. |
| `CONTENT_INDEX_INCOMPLETE` | 500 | A run neither completed nor reported a reason. |

## Limits

| Limit | Value |
|---|---|
| Reconcile sweep interval | 15 minutes |
| Reconciler run time | 15 minutes at most; the queue visibility timeout is 16 minutes |
| Reconcile loop cap | 5 repeats per run |
| Concurrency of each reconciler's queue consumer | 5 |
| `index.mapping.total_fields.limit` | 12000 |
| Primary shards per index | 1 |
| Replicas | `0-1`, auto-expanded |
| Backfill rate | 500 requests per second |
| Maximum `ContentIndexReconciled` detail | 1,048,576 bytes |
| Capacity margin | 10 percent of the shard limit, at 100 shards per GiB of data-node heap |

## Related

- [Overview](overview.md)
- [Search indexes](search-indexes.md)
- [Events](events.md)
- [Search retrieval](../search/retrieval.md)
- [Tenant lifecycle](../tenants/lifecycle.md)
