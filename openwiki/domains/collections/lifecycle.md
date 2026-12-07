---
type: Domain Topic
title: Collections hierarchy, deletion and recovery
description: How collections nest, move, are soft-deleted, recovered and purged, and how the purge sweep removes expired collections and releases their cover art.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-validation
  title: backend/src/collections/domain/validation.py
  resource: ../../../backend/src/collections/domain/validation.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-manage-hierarchy
  title: backend/src/collections/api/routes/manage_hierarchy.py
  resource: ../../../backend/src/collections/api/routes/manage_hierarchy.py
- id: collections-manage-collections
  title: backend/src/collections/api/routes/manage_collections.py
  resource: ../../../backend/src/collections/api/routes/manage_collections.py
- id: collections-purge-sweep
  title: backend/src/collections/workers/purge_sweep/handler.py
  resource: ../../../backend/src/collections/workers/purge_sweep/handler.py
- id: collections-sweep
  title: backend/src/collections/infra/sweep.py
  resource: ../../../backend/src/collections/infra/sweep.py
---

# Collections hierarchy, deletion and recovery

## Overview

A collection can have a parent, up to 10 levels deep. Deleting a collection marks it deleted and
keeps it for 30 days, during which it can be recovered. A scheduled sweep then deletes it for good.
Deleting a collection never touches the assets its items refer to.

## Rules and behaviour

### Hierarchy

- **Parent.** `parentCollectionId` is optional at creation. Creating under a parent, or moving
  under one, requires the capability to write contents of the parent.
- **Depth.** A collection has at most 9 ancestors, so the tree holds at most 10 levels counting
  the root. A placement beyond that fails with `MAX_DEPTH_EXCEEDED`. The depth check looks at the
  new parent's ancestors only. It does not count the levels of the collection being moved, so a
  move can place a subtree deeper than 10 levels.
- **Names.** A name is unique among the active children of one parent, or among the root
  collections, compared without case and after trimming. A clash fails with `NAME_CONFLICT`. The
  check reads the parent lookup of the table index.
- **Move.** `PUT` `/collections/{collectionId}/parent` needs the capability to edit the collection
  and to write contents of the new parent. `parentCollectionId: null` moves to the root. A move to
  the current parent returns the collection unchanged. A move under the collection itself or under
  one of its descendants fails with `HIERARCHY_CYCLE`. The call updates the moved collection's
  `parent_collection_id`, `ancestor_ids` and index keys, adjusts `sub_collection_count` of the old
  and new parent, and emits `CollectionMoved`.
- **Descendants of a moved collection.** The service rewrites the `ancestor_ids` of the moved
  collection only. No worker consumes `CollectionMoved`. The descendants keep their previous
  `ancestor_ids`, so their breadcrumbs, depth checks and cycle checks use the old chain.
- **Children.** `GET` `/collections/{collectionId}/children` returns the direct children the caller
  can read, sorted by name, paged with an offset cursor.
- **Ancestors.** `GET` `/collections/{collectionId}/ancestors` returns the chain from the root,
  without paging. An ancestor that does not exist or is deleted is left out.

### Deletion

- **Capability.** Deleting needs the delete capability: the user owner, the owning team's `owner`
  or `admin`, or a tenant admin. A share never grants it.
- **Soft delete.** `DELETE` `/collections/{collectionId}` sets `status` to `deleted`, records
  `deleted_at` and `deleted_by`, sets `scheduled_purge_at` to 30 days later, and lowers the
  parent's `sub_collection_count`. It emits `CollectionDeleted` with `recoverable_until` set to the
  purge date. Items, rules and exclusions stay in place.
- **Children.** A collection with active children is refused with `HAS_CHILDREN` unless the query
  parameter `cascade=true` is set. A cascade deletes the children depth first. It checks the delete
  capability on each child as it goes, so a refusal part way through leaves the children already
  processed deleted.
- **Visibility.** A deleted collection is not found by a read, is not listed, and is not an
  ancestor. The search index keeps its document with `status: deleted`, and no query returns it.

### Recovery

`POST` `/collections/{collectionId}/recover` needs the delete capability. It sets `status` back to
`active`, clears the deletion fields, raises the parent's `sub_collection_count` and emits
`CollectionRecovered`.

- The call does not compare the current time with `scheduled_purge_at`. A collection past its
  purge date can be recovered until the sweep deletes it.
- The call does not check that the parent is still active, that no sibling has the same name,
  or that the collection is deleted. Recovering an active collection raises the parent's
  `sub_collection_count` again.
- Recovery restores the one collection. Children deleted by a cascade stay deleted and are
  recovered one by one.

### Purge sweep

The worker `collections-purge-sweep` runs every 24 hours.

1. A scheduled run carries no tenant, so the worker lists the tenants that own collections through
   `infra/sweep.py`. A run that names `tenant_ids` or a `tenant_id` sweeps those tenants only.
2. For each tenant it finds up to 100 collections that are deleted and whose `scheduled_purge_at`
   has passed. `PURGE_BATCH_LIMIT` sets the 100.
3. For each, it tags the cover art objects `medialake-superseded` in the Display bucket, so the
   bucket's lifecycle rule reclaims them. A tag that fails is logged and does not stop the purge.
4. It deletes every row under the collection's partition key: the core row, items, rules,
   exclusions and any lease.

The sweep emits no event. The core row's removal reaches the search index as a delete through the
table stream. The sweep does not delete favorites. Cover art is released only here, because a
recoverable collection must keep its cover.

The search for expired collections is a table scan that filters on tenant and status. It examines
at most 20 pages of 200 rows and always starts at the beginning of the table. On a table where the
first 4,000 rows hold no expired collection of the tenant, a run purges nothing. The tenant list
for a scheduled run reads at most 500 pages of 200 rows.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> deleted: DELETE
    deleted --> active: recover
    deleted --> [*]: purge sweep after 30 days
```

The diagram shows a collection moving between active and deleted, and leaving the system when the
purge sweep removes it.

| State | Reads and lists | Writes | Leaves by |
|---|---|---|---|
| `active` | Visible. | Allowed per capability. | `DELETE`. |
| `deleted` | Hidden. | Refused as not found, except recovery. | Recovery, or the purge sweep once `scheduled_purge_at` has passed. |

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collections/{collectionId}/children` | `collections:read` |
| `GET` `/collections/{collectionId}/ancestors` | `collections:read` |
| `PUT` `/collections/{collectionId}/parent` | `collections:update` |
| `DELETE` `/collections/{collectionId}` | `collections:delete` |
| `POST` `/collections/{collectionId}/recover` | `collections:delete` |

The routes are in [API](api.md). The events are in [events](events.md).

## Limits

| Limit | Value |
|---|---|
| Nesting depth | 10 levels |
| Soft-deletion retention | 30 days |
| Purge sweep interval | 24 hours |
| Collections purged per tenant per run | 100 |
| Purge scan | 20 pages of 200 rows |

## Related

- [Overview](overview.md)
- [Cover art](cover-art.md)
- [Data model](data-model.md)
- [Sharing and access](sharing.md)
