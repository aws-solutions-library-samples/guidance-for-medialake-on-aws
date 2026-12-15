---
type: Domain Topic
title: Collections lifecycle
description: How a collection is soft-deleted, recovered and purged after 30 days, how deletions and membership changes elsewhere clean up items, owners and grants, and how a deleted tenant's data is erased.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-purge
  title: backend/src/collections/domain/purge.py
  resource: ../../../backend/src/collections/domain/purge.py
- id: collections-purge-worker
  title: backend/src/collections/workers/purge/handler.py
  resource: ../../../backend/src/collections/workers/purge/handler.py
- id: collections-purge-store
  title: backend/src/collections/infra/purge_store.py
  resource: ../../../backend/src/collections/infra/purge_store.py
- id: collections-purge-scheduler
  title: backend/src/collections/infra/purge_scheduler.py
  resource: ../../../backend/src/collections/infra/purge_scheduler.py
- id: collections-purge-adapters
  title: backend/src/collections/infra/purge_adapters.py
  resource: ../../../backend/src/collections/infra/purge_adapters.py
- id: collections-lifecycle
  title: backend/src/collections/domain/lifecycle.py
  resource: ../../../backend/src/collections/domain/lifecycle.py
- id: collections-lifecycle-service
  title: backend/src/collections/domain/lifecycle_service.py
  resource: ../../../backend/src/collections/domain/lifecycle_service.py
- id: collections-lifecycle-worker
  title: backend/src/collections/workers/lifecycle/handler.py
  resource: ../../../backend/src/collections/workers/lifecycle/handler.py
- id: collections-erasure
  title: backend/src/collections/domain/erasure.py
  resource: ../../../backend/src/collections/domain/erasure.py
- id: collections-erasure-worker
  title: backend/src/collections/workers/erasure_sweeper/handler.py
  resource: ../../../backend/src/collections/workers/erasure_sweeper/handler.py
- id: collections-erasure-store
  title: backend/src/collections/infra/erasure_store.py
  resource: ../../../backend/src/collections/infra/erasure_store.py
- id: collections-admin-routes
  title: backend/src/collections/api/routes/admin.py
  resource: ../../../backend/src/collections/api/routes/admin.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
---

# Collections lifecycle

## Overview

Deleting a collection marks only that collection as deleted. Everything below it is deleted with
it in effect. After 30 days a one-shot schedule starts the purge, which removes the subtree. Until
the purge starts, the collection can be recovered. Separately, a worker reacts to deletions of
assets and entities and to the removal of users, members and teams by cleaning up items, owners
and grants. A deleted tenant's data is erased by its own sweeper.

## Rules and behaviour

### States

```mermaid
stateDiagram-v2
    [*] --> Active: create
    Active --> Deleted: delete
    Deleted --> Active: recover
    Deleted --> Purging: the purge starts after 30 days
    Purging --> [*]: the subtree is removed
```

The diagram shows the states of a collection that is the root of a deletion.

| State | Meaning |
|---|---|
| Active | `status` is `active`. |
| Deleted | `status` is `deleted` with `deleted_at` and `deleted_by`. The row and its descendants are intact. |
| Purging | `purge_started_at` is set on the deleted root. It cannot be recovered. |
| Purged | The rows and index documents are gone. |

### Deleting

`DELETE /collections/{id}` marks this collection deleted and nothing else. A collection is deleted
in effect when it or any ancestor is. A descendant keeps `status: active`.

- The caller must be the owner, the owning team's owner or admin, or a tenant admin. A granted
  `admin` cannot delete.
- The service creates the purge schedule first, then marks the row. A failed schedule leaves
  nothing deleted. A schedule left behind by a delete that then loses a race is harmless, because
  the purge worker exits when the root is not deleted.
- Deleting a collection that is deleted in effect fails with `COLLECTION_ALREADY_DELETED`.
- Rules, grants and items stay as they were. Nothing in the delete stops a rule that is registered
  with Search.
- The relay publishes `CollectionDeleted` with the root id, `deleted_at` and `purge_at`, and
  `CollectionAccessChanged` with status `deleted`, which Auth projects, so the authorizer treats the
  collection as not found for everyone who may not delete it.

A deleted collection is found only by a caller who may delete it, which is how it is recovered. It
is not in any list. The service reads it by id, and it refuses edits, shares and moves with
`COLLECTION_DELETED`.

### Recovering

`POST /collections/{id}/recover` needs the same right as delete.

- The collection must itself be `deleted`, or the call fails with `COLLECTION_NOT_DELETED`.
- No ancestor may be deleted, or the call fails with `PARENT_DELETED`. Recover the ancestor first.
- The write is conditional on the purge not having started. Once the purge worker has claimed the
  root, the call fails with `COLLECTION_PURGING`.
- The service clears the deletion fields and cancels the schedule. A failed cancel is logged and
  ignored.

The relay publishes `CollectionRecovered` and `CollectionAccessChanged`.

### Purging

The schedule lives in the Scheduler group `<resource-prefix>-<environment>-collections-purge`, under
a name derived from a digest of the tenant and collection ids. It fires once at
`deleted_at + 30 days` and deletes itself. It targets the purge queue, so a delivery that fails is
retried and dead-lettered like any other message. The schedule is recorded in the runtime resource
registry, so a teardown removes it.

The purge worker reads one message at a time. A message names a tenant and a root.

1. It re-reads the root. It exits and acknowledges when the root is gone, when it is not
   deleted (it also deletes the leftover schedule), and when it is not yet due. A run counts as due
   five minutes before `deleted_at + 30 days`.
2. It claims the root by writing `purge_started_at`, conditional on `status = deleted`. A recovery
   is conditional on the claim being absent, so exactly one of the two wins.
3. It reclaims covers that an earlier run kept but did not tag.
4. It finds the descendants through the collections index, every document whose `path` holds the
   root id, 100 at a time, and keeps those whose own row still lists the root in its path.
5. It then walks the `by-parent` index from the root and removes whatever is still there, deepest
   first. After step 4 this costs one query.
6. It removes the root last.

For each collection the worker:

- stamps `purge_root_id` on a descendant, so its `CollectionPurged` event names the root;
- deregisters each rule's saved match in Search, with a signed `DELETE /search/saved-matches/{ownerRef}`,
  and then deletes the rule row, so a failure between them repeats an idempotent call and never
  strands a saved match;
- deletes every other row of the partition in batches of 100, which are the items;
- deletes the favorites of every user, found through the `by-ref` index;
- keeps the cover in a progress row, deletes the core row and its grantee rows, and only then tags
  the cover uploads for release.

The table is the checkpoint. Every step removes what it finishes, so a run that stops is repeated
from the top and skips what is gone. A run that runs short of time (it stops 90 seconds before the
function limit) reports its record failed, and the queue redelivers it. At the end the worker
deletes the progress rows and the schedule.

The relay turns the removals into events: `CollectionItemRemoved` for each item that was present,
and for each core row `CollectionPurged` with the root's id and `CollectionAccessChanged` with
status `purged`, which Auth keeps as a tombstone.

### Reacting to deletions elsewhere

The lifecycle worker reads one queue that EventBridge rules fill. Each action is a replay-safe loop
over an index query, with one conditional write per row. It publishes nothing: the relay publishes
the resulting events.

| Event | Source | Effect |
|---|---|---|
| `AssetPermanentlyDeleted`, `ObjectDeleted` | Assets, Connectors | Delete every item of the asset and of its segments, in every collection, through the `by-ref` index. Reset any cover slot that names the asset to automatic. |
| `EntityDeleted` | Entities | Delete every item of the entity. |
| `EntityMerged` | Entities | Move the merged entity's items to the surviving entity. The survivor's row takes the union of both rows' inclusions, keeps its own order key, and is excluded only when both rows were. |
| `MemberRemoved` | Users | Give the user's collections to `transfer_to`, or else to the remover. With no usable new owner, or when it is the removed user, the tenant becomes the owner. Remove the user's grants and favorites. |
| `UserDeleted` | Users | Give the user's collections to the tenant. Remove the user's grants and favorites. Grants that other people hold stay. |
| `TeamDeleted` | Teams | Give the team's collections to the tenant. Remove the team's grants. |

Trash, archive and restore events change nothing. A trashed asset stays in its collections, and the
interface shows its state.

An owner change is guarded by the owner that the row held when it was read, so a replayed event
cannot overwrite a later transfer. A row that does not match any more is skipped. If any row fails, the
worker raises after trying the rest of its page, and the event is retried for the rows that are
still wrong. The worker stops starting work when less than 30 seconds remain, and the event is
retried. The relay emits `CollectionOwnerChanged` with the reason `member_removed`, `user_deleted`
or `team_deleted`, and `CollectionGrantRevoked` for each grant removed. The update that removes a
grant stores the same reason on the core row (`last_grant_revoked_reason`), which the relay reads.

### Orphaned collections

A collection owned by the tenant is an [orphaned collection](../../GLOSSARY.md). A tenant admin sees
the list and hands each one to a user or a team.

- `GET /collections/orphaned` pages through the `by-owner` index for the tenant owner, `limit` 1 to
  100 (50 by default), and returns each collection the caller can still resolve. The service reads
  the index on until the page is full, at most 40 reads or 6 seconds, so a page can still be
  shorter than `limit` with a cursor: clients page until `nextCursor` is empty. The list is for tenant admins only, by the route permission and again by the
  service.
- `POST /collections/{id}/reassign` takes `owner` with a `kind` of `user` or `team` and an `id`. It
  fails with `COLLECTION_NOT_ORPHANED` when the collection is owned by someone, and two admins
  reassigning at once cannot both win. The service does not check that the target exists. The event
  carries the reason `reassign`.

### Erasing a tenant

`TenantDeletionRequested` reaches the erasure sweeper through its own queue, at most two requests at
a time. The sweeper works in phases and saves the phase and its counts in one checkpoint row under
the tenant's erasure key. A resumed run skips the finished phases.

1. `collections`: from the root level, children first, for each collection delete the item and rule
   rows and the grantee rows its grants name, and delete the core row last. It checkpoints every 25
   collections.
2. `types`: the type rows.
3. `favorites`: every favorite of the tenant.
4. `index`: collections that the index lists and the walk did not reach, then every document of the
   tenant in both indexes.
5. `display`: delete every object under `tenant/<tenant_id>/` in the Display bucket at once, every
   version and delete marker, a page of 1000 keys at a time. Nothing is tagged for the lifecycle
   rule, and this covers art of other domains under the same folder. A key S3 refuses to delete
   fails the request, so the ack is never sent while an object remains. The role may list only
   keys starting `tenant/` and delete only under `tenant/*`.
6. `ack`: it publishes `TenantDataErased` with `domain: collections` and the request's
   `erasure_contract_version` (`1` when the request names none), and deletes the checkpoint.

A request that runs short of time (60 seconds remain) fails its record and the queue redelivers it.
A finished request is harmless to repeat. The sweeper does not touch the Auth projection table,
which Auth erases itself.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `DELETE /collections/{id}` | `collections:delete` | Owner, owning team's owner or admin, or tenant admin |
| `POST /collections/{id}/recover` | `collections:delete` | The same |
| `GET /collections/orphaned` | `collections:admin` | Tenant admin |
| `POST /collections/{id}/reassign` | `collections:admin` | Tenant admin |

The routes are in [API](api.md). The events the workers consume and publish are in
[events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist, or the caller cannot see it. |
| `FORBIDDEN` | 403 | The caller can see the collection and lacks the right to delete it, or is not a tenant admin on an admin route. |
| `COLLECTION_ALREADY_DELETED` | 409 | The collection is deleted in effect. |
| `COLLECTION_NOT_DELETED` | 409 | A recover for a collection that is not itself deleted. |
| `PARENT_DELETED` | 409 | A recover while an ancestor is deleted. |
| `COLLECTION_PURGING` | 409 | A recover after the purge started. |
| `COLLECTION_NOT_ORPHANED` | 409 | A reassign of a collection that a user or team owns. |
| `VALIDATION_ERROR` | 400 | An owner for a reassign is not a user or team with an id of at most 128 characters, or `limit` is out of range. |

## Limits

| Limit | Value |
|---|---|
| Retention before purge | 30 days |
| Due margin of the purge | 5 minutes |
| Rows per purge batch | 100 |
| Purge time margin | 90 seconds |
| Lifecycle time margin | 30 seconds |
| Erasure time margin | 60 seconds |
| Purge messages per invocation | 1 |
| Erasure checkpoint | every 25 collections |

## Related

- [Overview](overview.md)
- [Hierarchy](hierarchy.md)
- [Sharing and access](sharing.md)
- [Cover art](cover-art.md)
- [Events](events.md)
