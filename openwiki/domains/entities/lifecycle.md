---
type: Domain Topic
title: Entities identity states, merge, Trash, purge and erasure
description: The identity state machines of an entity, merge and its redirects, the Trash and restore flow, and the purge saga that erases an entity and its projections.
status: draft
owners:
- media-platform
sources:
- id: identity-domain
  title: backend/src/entities/domain/identity.py
  resource: ../../../backend/src/entities/domain/identity.py
- id: identity-transitions
  title: backend/src/entities/api/routes/identity_transitions.py
  resource: ../../../backend/src/entities/api/routes/identity_transitions.py
- id: trash-route
  title: backend/src/entities/api/routes/trash.py
  resource: ../../../backend/src/entities/api/routes/trash.py
- id: delete-entity
  title: backend/src/entities/api/routes/delete_entity.py
  resource: ../../../backend/src/entities/api/routes/delete_entity.py
- id: entities-repositories
  title: backend/src/entities/infra/repositories.py
  resource: ../../../backend/src/entities/infra/repositories.py
- id: erasure-handler
  title: backend/src/entities/workers/erasure/handler.py
  resource: ../../../backend/src/entities/workers/erasure/handler.py
- id: erasure-steps
  title: backend/src/entities/workers/erasure/steps.py
  resource: ../../../backend/src/entities/workers/erasure/steps.py
- id: erasure-purge-jobs
  title: backend/src/entities/workers/erasure/purge_jobs.py
  resource: ../../../backend/src/entities/workers/erasure/purge_jobs.py
- id: erasure-sweeper
  title: backend/src/entities/workers/erasure/sweeper.py
  resource: ../../../backend/src/entities/workers/erasure/sweeper.py
- id: projection-verifier
  title: backend/src/entities/workers/projection_verifier/handler.py
  resource: ../../../backend/src/entities/workers/projection_verifier/handler.py
- id: write-errors
  title: backend/src/entities/domain/write_errors.py
  resource: ../../../backend/src/entities/domain/write_errors.py
- id: yaml-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
---

# Entities identity states, merge, Trash, purge and erasure

## Overview

An entity moves through three independent state sets: its identity fields (`lifecycleState`,
`verificationState`, `identityKind`), its storage status (`active`, `deleted`, `purging`), and its
merge pointer. Deleting an entity moves it to Trash for a retention period. Purging removes it
for good through a checkpointed saga that also removes every projection of it. Erasure is a purge
that bypasses Trash.

## Rules and behaviour

### Identity states

`identityKind`, `lifecycleState` and `verificationState` are system-defined fields. No generic
write reaches them: `POST /entities` and `PATCH /entities/{id}` refuse them by name, and three
routes write them. Each records the actor and the evidence that authorized the change: exactly one
of a `reviewId` (a human decision) or a `policyRef` with a run id (an unattended decision).

| Field | Values | Written by |
|---|---|---|
| `identityKind` | `unknown_recurring_identity`, `human_person`, `fictional_character`, `animated_character` | Create (as a description), then `POST /entities/{id}/promote` |
| `lifecycleState` | `draft`, `active`, `merged`, `archived` | Derived at create, then `promote` and `merge` |
| `verificationState` | `unverified`, `machine_named`, `human_confirmed`, `disputed` | Always `unverified` at create, then `POST /entities/{id}/verify` |

- A new entity is `active` when it has a name and `draft` otherwise. An
  `unknown_recurring_identity` is always `draft`, whatever its label.
- `draft` and `merged` entities are hidden from default browse, search and facets. An explicit
  `lifecycleState` filter shows them.
- `human_confirmed` is reachable only with a `reviewId`. A `policyRef` can set `machine_named` at
  most. The domain enforces this in `validate_verification_transition`, whatever the caller's
  permissions.
- Re-entering the current state succeeds and writes nothing new, so a retried unattended step
  converges.
- An unattended transition is refused unless the deployment allows unattended identities
  (`faces.unattended_identities`).
- The transition routes need `entities:transition`.

```mermaid
stateDiagram-v2
    [*] --> draft: unnamed
    [*] --> active: named
    draft --> active
    draft --> merged
    draft --> archived
    active --> merged
    active --> archived
    archived --> active
    merged --> [*]: only erasure removes it
```

The diagram shows the allowed `lifecycleState` moves. Nothing leaves `merged`, because the row
exists to keep handed-out ids resolvable.

Verification moves from `unverified` to `machine_named`, `human_confirmed` or `disputed`; from
`machine_named` to `human_confirmed` or `disputed`; from `human_confirmed` to `disputed`; and from
`disputed` to `human_confirmed` or `machine_named`.

### Merge

`POST /entities/{id}/merge` marks the path entity (the loser) as merged into `mergedInto` (the
survivor). It is the only writer of `EntityMerged`. The `identity_resolution` worker proposes
merges and never performs one.

- Callers: a user, or the Review Service when the request carries the `reviewId` it applies. Other
  service principals, such as pipelines, are refused with 403.
- The survivor must exist and not be in Trash (404), not be purging (`ENTITY_PURGING`), and not be
  merged itself (422, naming the entity to merge into). An entity cannot merge into itself.
- Both entities must be enrolled in the same face index, or in none. Otherwise the route answers 422
  `FACE_INDEX_MISMATCH`.
- One transaction sets `lifecycle_state: merged` and `merged_into` on the loser, writes a
  `MERGED#{loserId}` redirect row in the survivor's partition, removes any match exclusion between
  the two, and records Activity on both. Nothing is relocated.
- The survivor adopts the loser's key art when it is newer, and the person-resolution name and
  observation rows move to the survivor. A failure in either step does not fail the merge, and a
  retry of a finished merge repeats the row move.
- A merged loser keeps its row. `GET /entities/{id}?resolve=true` follows `mergedInto` to the
  survivor, at most 8 hops. A survivor's relationship, face and evidence lists include the
  entities merged into it.
- Search, graph and embedding workers react to `EntityMerged`: the loser's document stays
  queryable with `lifecycleState: merged`, its vector is removed, and the graph edges move to the
  survivor.

### Trash

`DELETE /entities/{id}` and `POST /entities/bulk/delete` move entities to Trash. Both run the same
serial operation in one transaction: `status` becomes `deleted`, with `deleted_at`, `deleted_by`, a
fixed `purge_at` (the delete time plus `entities.trash.retention_days`) and the `GSI_TRASH` keys. The
transaction also commits the `EntityDeleted` and `EntityTrashed` events with the change, and a
snapshot and an Activity row. Deleting an entity that is already in Trash succeeds without writing.

- `EntityDeleted` removes the graph vertex and the embedding, and shrinks the search document to
  a minimal one (name, type, `status`, `deleted_at`, `purge_at`, `created_by`) so Trash can be
  searched by name. `EntityTrashed` is the audit record. Default browse and search exclude
  documents in `deleted` and `purging` status.
- Links stay. The entity's key art is released after the transaction: its rows are dropped and
  its objects are tagged for reclamation, which the display bucket's lifecycle rule applies after
  30 days. A failure to release is logged and does not fail the delete. Restore does not recreate
  the art rows.
- The first Trash entry of a tenant writes one row in the control partition `SYSTEM#TRASH-TENANTS`.
  The purge sweeper reads it instead of discovering tenants.
- `POST /entities/bulk/delete` takes 1 to 100 identifiers, trimmed and de-duplicated in order, each
  at most 128 characters. It starts no new delete after 20 seconds. The response lists each
  identifier once as `deleted`, `notFound`, `rejected` (with a code) or `notAttempted`. Mixed
  results are an HTTP 200. A client resubmits only the `notAttempted` remainder.

`GET /entities/trash` lists Trash from `GSI_TRASH`, soonest purge first, one bounded query per
shard. `pageSize` defaults to 50 and is at most 100. `q` (at most 200 characters) searches the
minimal documents instead; an unavailable index answers 503 `SEARCH_UNAVAILABLE`, and entries
restored or claimed since the index was read are dropped after a re-read of `CORE`.

`POST /entities/{id}/restore` brings an entity back. It refuses with `NOT_IN_TRASH`,
`ENTITY_PURGING` or `ENTITY_TYPE_UNAVAILABLE` (the entity type is withdrawn from the catalog).
It commits `EntityUpdated` and `EntityRestored`, then re-sends the create events of the retained
links so the graph regains its edges.

### Purge

A purge permanently deletes an entity from Trash. Every purge is claimed the same way: one
transaction moves `CORE` to `purging` (and clears its `GSI_TRASH` keys) and creates the job row
`ERASED#{entityId}` in the control table. The job is a PII-free tombstone with a `reason`:
`trash_expired`, `permanent_delete`, `empty_trash` or `erasure`. The identity erasure worker runs
it.

| Entry point | Route or schedule | Permission |
|---|---|---|
| Permanent delete of one Trash entry | `POST /entities/{id}/purge`; `GET /entities/{id}/purge` reads its job | `entities:purge` |
| Empty trash | `POST /entities/trash/empty/preview` returns the count and a signed token valid for 300 seconds; `POST /entities/trash/empty` takes the token and answers 202, or 409 `TRASH_CHANGED` when the count moved | `entities:purge` |
| Expiry | Schedule `purge-sweep` claims entries whose `purge_at` has passed. It exists only when `entities.trash.auto_purge_enabled` is true. | |
| Resume | Schedule `purge-resume`, every 5 minutes, always on, runs due and stalled jobs | |
| Erasure | `POST /entities/{id}/erase` with `{"confirmName"}` repeating the entity's name exactly; works from any state except `purging` | `entities:purge` |

The API starts the worker asynchronously. If that start is lost, the resumer starts the job,
because a claimed job is due immediately.

The saga is a step list that the worker walks in order and checkpoints after each step. A resumed
job re-derives its plan, so a stale plan is never trusted.

| Step | Effect |
|---|---|
| `enumerate` | Read the ledger and the face rows to plan the rest. Reads only. |
| `faces` | Delete the stored face vectors. |
| `crops` | Delete face crops and review crops in object storage. |
| `art` | Delete curated key art by prefix, including superseded objects still in their retention window. |
| `evidence` | Delete evidence bindings and their reverse pointers. |
| `lanes` | Clear `personId` from every identity lane on each asset the ledger names. The appearance stays; the binding to a person goes. |
| `reviews` | Redact review evidence per asset. |
| `artifacts` | Delete run artifacts of every run that contributed. |
| `constraints` | Delete keep-distinct decisions that name the entity. |
| `rollups` | Delete aggregates, the ledger and the reverse views. They run after every step that reads the ledger. |
| `relationships` | Delete the entity's link copies in both endpoint partitions and publish `RelationshipDeleted` for each link to a surviving endpoint. |
| `merged` | Delete the redirect row this entity left on its survivor. |
| `partition` | Delete every remaining row of the entity's partition except `CORE`, in pages of at most 90 keys. |
| `projections` | Publish `EntityDeleted` and `EntityPurged` (`EntityPurging` is published when the job starts). `EntityPurged` also deletes the Activity documents. |
| `verify` | Ask the projection verifier whether the search document, the embedding, any Activity document or the graph vertex remains. If any does, publish the removal events again and fail the step so the resumer retries it. A verifier that cannot be reached also fails the step. |
| `core` | Delete `CORE`. A reader sees `purging` until nothing else is left. |
| `complete` | Write the completion record. |

Purging a survivor retires the redirects of the entities merged into it (`redirect_purged_at`). Merge
refuses a purging survivor or loser.

`erase` reuses the same saga with reason `erasure`. The `faces` step also deletes orphan vectors
the entity left, which are recorded under `ORPHANFACE#`.

### Retention sweeper

The `sweeper.handler` function of the erasure code runs daily (`IdentityRetentionSweepSchedule`).
It is a cost and reconciliation backstop, never a substitute for erasure on request.

1. Deletes run-artifact prefixes older than `faces.run_artifact_ttl_days` (30 by default).
2. Reaps transient per-run Rekognition collections more than 24 hours old whose run has ended.
3. Reconciles the collection registry. A registry row with no collection becomes re-provisionable.
   A collection with no row is flagged for an operator and never adopted.
4. Reconciles face rows. A vector in an active collection that no face row owns is recorded as an
   orphan on first sight and deleted once it is still unowned after 24 hours. A run deletes at most
   1000 orphans, and the remainder waits for the next run.

### Tenant and index erasure

The erasure function also handles two tenant-level requests. `FaceIndexErasureRequested` erases one
custom face index. `TenantDeletionRequested` erases every face index of the tenant, marks the
tenant `deleted` in the lifecycle projection, and then publishes `TenantDataErased` with
`domain: entities` and the vector and identity counts. A partial run raises, so no acknowledgement
is sent for work not done. The `default` tenant is never erased this way.

## Interfaces

| Route | Permission | Result |
|---|---|---|
| `POST /entities/{id}/promote` | `entities:transition` | Sets `identityKind`. |
| `POST /entities/{id}/verify` | `entities:transition` | Sets `verificationState`. |
| `POST /entities/{id}/merge` | `entities:transition` | Merges the entity into `mergedInto`. |
| `DELETE /entities/{id}` | `entities:delete` | Moves to Trash. |
| `POST /entities/bulk/delete` | `entities:delete` | Moves up to 100 entities to Trash. |
| `GET /entities/trash` | `entities:restore` | Lists Trash. |
| `POST /entities/{id}/restore` | `entities:restore` | Restores an entity. |
| `POST /entities/{id}/purge`, `GET /entities/{id}/purge` | `entities:purge` | Purges, or reads the purge job. |
| `POST /entities/trash/empty/preview`, `POST /entities/trash/empty` | `entities:purge` | Empties Trash. |
| `POST /entities/{id}/erase` | `entities:purge` | Erases from any state. |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `NOT_IN_TRASH` | 409 | The entity is not in Trash. |
| `ENTITY_TRASHED` | 409 | The entity is in Trash and the operation needs a live entity. |
| `ENTITY_PURGING` | 409 | A purge has claimed the entity. |
| `ENTITY_MERGED` | 409 | The entity is merged and the operation needs a live one. |
| `ENTITY_TYPE_UNAVAILABLE` | 409 | Restore found the entity type withdrawn. |
| `TRASH_CHANGED` | 409 | The Trash count differs from the preview. |
| `ENT_INVALID_TRANSITION`, `ENT_INVALID_IDENTITY_KIND`, `ENT_INVALID_LIFECYCLE_STATE`, `ENT_INVALID_VERIFICATION_STATE` | 422 | A transition or vocabulary value is not allowed. |
| `ENT_HUMAN_DECISION_REQUIRED` | 422 | `human_confirmed` was requested without a `reviewId`. |
| `FACE_INDEX_MISMATCH` | 422 | Merge across two face indexes. |
| Forbidden | 403 | A `policyRef` authorizes a transition while `faces.unattended_identities` is false, or a pipeline principal calls merge. |
| `SEARCH_UNAVAILABLE` | 503 | The Trash search index cannot answer. |

## Limits

| Limit | Value |
|---|---|
| Trash retention | `entities.trash.retention_days`, 30 by default (1 to 3650). `purgeAt` is fixed when an entity is trashed, so a change affects new entries only. |
| Sweep interval | `entities.trash.sweep_interval_minutes`, 60 by default (5 to 1440). |
| Overdue alarm | `entities.trash.overdue_alarm_minutes`, 120 by default. It must exceed the sweep interval. |
| Stuck purge alarm | `entities.trash.stuck_alarm_minutes`, 60 by default. |
| Empty trash token | 300 seconds. |
| Bulk delete | 100 identifiers, 20-second start budget. |
| Redirect hops | 8 |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)
- [Activity](activity.md)
- [Identity evidence](identity.md)
- [Graph and vector projections](graph.md)
- `openwiki/runbooks/runbook-entity-purge.md`
- `openwiki/runbooks/runbook-entity-restore-cutover.md`
