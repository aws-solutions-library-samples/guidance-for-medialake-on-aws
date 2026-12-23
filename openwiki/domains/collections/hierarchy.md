---
type: Domain Topic
title: Collections hierarchy
description: How collections nest, how a collection is created under a parent, how a move is checked and written, how descendants' paths are rewritten, and how children and ancestors are read.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-crud-routes
  title: backend/src/collections/api/routes/crud.py
  resource: ../../../backend/src/collections/api/routes/crud.py
- id: collections-access
  title: backend/src/collections/domain/access.py
  resource: ../../../backend/src/collections/domain/access.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-path-rewrite
  title: backend/src/collections/infra/path_rewrite.py
  resource: ../../../backend/src/collections/infra/path_rewrite.py
- id: collections-path-rewrite-worker
  title: backend/src/collections/workers/path_rewrite/handler.py
  resource: ../../../backend/src/collections/workers/path_rewrite/handler.py
- id: collections-errors
  title: backend/src/collections/domain/errors.py
  resource: ../../../backend/src/collections/domain/errors.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
---

# Collections hierarchy

## Overview

A collection has at most one parent. A collection with no parent is a root collection. The tree
has no fixed depth limit other than a safety bound of 100 levels. Each collection stores its
`parent_id`, which is the source of truth, and its `path`, the ids of its ancestors from the root
down. The `path` is a derived copy. It lets one query find a whole subtree and lets one batch read
fetch every ancestor, and it is rewritten after a move. [Sharing](sharing.md) explains how a
collection's access depends on its ancestors. [Lifecycle](lifecycle.md) explains deletion.

## Rules and behaviour

### Creating a collection

`POST /collections` creates a collection and makes the caller its owner unless the body names an
owner.

- A root collection needs only the route permission `collections:create`. A collection under a
  parent needs the `contributor` level on the parent. The parent must be active, or the call
  fails with `PARENT_DELETED`.
- A create is refused with `QUOTA_EXCEEDED` (409) when the tenant already holds as many
  collections as the setting `collections.max_per_tenant` allows (100,000 by default). The count
  comes from the collections index, which lags the table by about a second, so a burst can pass the
  quota by a few; the quota is a guard against runaway creation and not a billing limit. A count
  that cannot be read lets the create through. The refusal records `CollectionQuotaExceeded`.
- The new `path` is the parent's `path` followed by the parent's id. A path that would reach 100
  ids fails with `MAX_DEPTH_EXCEEDED`.
- An `owner` in the body names a user, a team or the tenant. Another user needs the tenant admin
  role. A team needs the caller's membership in it (taken from the caller's team claim) or the
  tenant admin role, otherwise the call fails with `NOT_TEAM_MEMBER`. A tenant owner needs the
  tenant admin role.
- `typeId` defaults to `default`. The service validates `metadata` against the Schema block of the
  type. See [types](types.md).
- The row is written with a condition that the id does not exist, so a replayed create fails with
  `COLLECTION_ID_CONFLICT`. Sibling names are not unique.
- A new collection holds no grants. Access reaches it through `inherit`, which starts as true.

### Reading children and ancestors

`GET /collections/{id}/children` lists the direct children of a readable collection by name, from
the `by-parent` index. The index projects every attribute, so the service decides each child with
that child's own grants and `inherit` switch. A child the caller cannot read is left out. When
filtering empties a page the service reads up to four further pages before it returns, so a page
can hold fewer rows than `limit` and still carry a `cursor`. `limit` defaults to 50 and is at most
100. With `includeDeleted` it also lists the deleted children the caller may recover, and answers
for a deleted parent the caller may recover (see [listing](listing.md)).

`GET /collections/{id}/ancestors` returns the ancestors the caller can read, root first. An
ancestor the caller cannot read is left out and never named.

### Moving a collection

`POST /collections/{id}/move` takes `parentId` (null moves the collection to the root) and
`expectedVersion`.

1. The caller needs the `editor` level on the collection. The collection must be active. A stale
   `expectedVersion` fails with `VERSION_CONFLICT`. A move to the current parent returns the
   collection and writes nothing.
2. The destination must exist and be readable by the caller, and it must be active
   (`PARENT_DELETED`). The caller needs the `contributor` level on it.
3. The service walks `parent_id` from the destination to the root. If it meets the moved
   collection, or the moved collection is the destination, the move fails with
   `HIERARCHY_CYCLE`. The walk reads each row from the table and never reads `path`.
4. The depth must stay under 100. The service reads the deepest `path` in the moved subtree from
   the collections index and adds the new prefix. The index lags the table by about a second, so
   a descendant created in that window is not counted. The path rewrite worker checks again, for
   each descendant (see [The path rewrite worker](#rewriting-descendants)).
5. One transaction updates the moved row (`parent_id`, `parentKey`, `path`, `path_version + 1`,
   `version + 1`) on the condition that its version is still the expected one. The same
   transaction checks that the destination and each of its ancestors still hold the version the
   service read. Two moves that would close a cycle between them therefore cannot both commit.
   The loser meets `HIERARCHY_CYCLE` when it reads again.
6. When only a guard row changed, the service re-evaluates the move, up to three attempts, and
   then fails with `VERSION_CONFLICT`.

The moved row is correct at once. The access of its descendants changes with the move, so a
caller can ask `GET /collections/{id}/move-preview` first. See
[sharing](sharing.md#move-preview).

### Rewriting descendants

A change of `parent_id` makes the [relay](events.md) publish `CollectionMoved`. A rule on the
event bus sends it to the path rewrite queue (up to 5 concurrent invocations).

```mermaid
sequenceDiagram
    participant API as API function
    participant Table as collections table
    participant Relay as Relay
    participant Bus as Event bus
    participant Worker as Path rewrite worker
    participant Index as Collections index
    API->>Table: move the row and check the destination chain
    Table-->>Relay: stream record
    Relay->>Bus: CollectionMoved and CollectionAccessChanged
    Bus->>Worker: CollectionMoved through a queue
    Worker->>Table: read the moved collection
    Worker->>Index: ids whose path holds the moved id
    Worker->>Table: rewrite each descendant's path conditionally
    Table-->>Relay: one stream record per changed row
```

The diagram shows a move, from the API write to the rewrite of each descendant.

For each message the worker:

1. reads the moved collection from the table, and takes the new prefix from it, never from the
   event;
2. pages through the collections index for every document whose `path` holds the moved id (500 per
   page, ordered by id) and reads each candidate row from the table. The index only names
   candidates;
3. computes the descendant's path as the moved collection's `path`, its id, and the part of the
   descendant's old path below it. It skips a row whose path does not hold the moved id, and a
   row that already holds the computed path;
4. writes the path in one transaction, on the condition that the row still holds the `path` and
   `path_version` that were read and that the moved collection's `version` is unchanged. A failed
   condition re-reads the row and decides again, up to four attempts per row. If the moved
   collection itself changed, the pass starts again from its new position, up to three passes;
5. runs up to eight writes at once, and stops with a retry when the invocation runs out of time.

Before it writes a descendant, the worker checks that the new path stays under the safety depth
(fewer than 100 ids, the bound a create enforces). The depth check at move time reads the index,
which lags, so a descendant created in the window can make the subtree deeper than it looked.
A descendant whose new path would reach 100 ids is **not rewritten**. It keeps its old `path`,
gets the row attribute `path_rewrite_blocked = true` (`version + 1`), and the worker logs it at
error level and counts it in `DepthLimitExceeded` (alarmed). The message still completes: a
blocked branch is a final state, not a failure a retry can fix. Each row below it is blocked the
same way, since its new path is deeper still. While the flag is set, access to the row and to
every row below it fails closed: they are not found for anyone who is not a tenant admin (a tenant
admin still reads them, to move or repair them). The flag travels as `pathRewriteBlocked` on
`CollectionAccessChanged`, so Auth's projection, the authorizer and the WebSocket check apply the
same rule. A later move that brings the row under the limit rewrites it and clears the flag.

Rows already rewritten stay rewritten and a retry skips them. A duplicate or reordered message,
and two workers on one subtree, converge on the current paths. Each changed row produces a
`CollectionAccessChanged` event through the relay, and the indexer rewrites the `path` of the
row's item documents.

Until the worker reaches a descendant, that descendant's stored `path` still names the old
ancestors, and access is decided against that old path. The service, the item routes, the
authorizer and the WebSocket check read the ancestors the stored `path` names and link each one
to the next, ignoring the `parent_id` the moved collection now holds. A reader of the old
ancestors keeps access to the descendant, and a grant on the new parent gives nothing until the
rewrite reaches the descendant. The moved collection itself is correct at once. A missing
ancestor, or a `path` that does not end at the collection's own `parent_id`, still makes the
collection not found for a caller who is not a tenant admin.

### Updating a collection

`PATCH /collections/{id}` takes `expectedVersion` and any of `name`, `description` and
`metadata`. It needs the `editor` level and an active collection. A rename updates `nameKey`.
Metadata is validated against the newest live major of the type's block.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `POST /collections` | `collections:create` | `contributor` on the parent, if any |
| `PATCH /collections/{id}` | `collections:update` | `editor` |
| `POST /collections/{id}/move` | `collections:update` | `editor`, and `contributor` on the destination |
| `GET /collections/{id}/children` | `collections:read` | `viewer` |
| `GET /collections/{id}/ancestors` | `collections:read` | `viewer` |

The routes are in [API](api.md). The events `CollectionCreated`, `CollectionUpdated`,
`CollectionMoved` and `CollectionAccessChanged` are in [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection or the destination does not exist, or the caller cannot read it. |
| `PARENT_DELETED` | 409 | The parent or the destination is deleted, or an ancestor of it is. |
| `COLLECTION_DELETED` | 409 | The collection to change is deleted. |
| `HIERARCHY_CYCLE` | 409 | The destination is the collection or one of its descendants. |
| `MAX_DEPTH_EXCEEDED` | 400 | The new path, or the deepest descendant's new path, would reach 100 ids. |
| `QUOTA_EXCEEDED` | 409 | The tenant already holds `collections.max_per_tenant` collections (create only). |
| `VERSION_CONFLICT` | 409 | `expectedVersion` is stale, or the destination changed during the move. |
| `COLLECTION_ID_CONFLICT` | 409 | A collection with the generated id exists. |
| `NOT_TEAM_MEMBER` | 403 | The caller names a team owner they do not belong to. |
| `FORBIDDEN` | 403 | The caller can read the collection and lacks the level the call needs. |
| `VALIDATION_ERROR` | 400 | A name, description or `limit` is invalid, or a body names nothing to change. |

## Limits

| Limit | Value |
|---|---|
| Nesting | The path holds at most 99 ids |
| Children per page | 100 |
| Follow-up pages when filtering empties a page | 4 |
| Move attempts when the destination changes | 3 |
| Path rewrite candidates per page | 500 |
| Path rewrite attempts per descendant | 4 |
| Path rewrite passes per message | 3 |
| Path rewrite lag alarm | 300 seconds |
| Path rewrite depth-limit alarm | Any descendant blocked (`DepthLimitExceeded`) |

## Related

- [Overview](overview.md)
- [Sharing and access](sharing.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Data model](data-model.md)
