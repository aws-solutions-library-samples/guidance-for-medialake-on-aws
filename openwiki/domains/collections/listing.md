---
type: Domain Topic
title: Collections listing and favorites
description: How the collection list is answered from the collections index and filtered by access on table rows, which filters and sorts exist, how favorites work, and how the indexer keeps the index current.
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
- id: collections-favorites-service
  title: backend/src/collections/domain/favorites_service.py
  resource: ../../../backend/src/collections/domain/favorites_service.py
- id: collections-favorites-routes
  title: backend/src/collections/api/routes/favorites.py
  resource: ../../../backend/src/collections/api/routes/favorites.py
- id: collections-search-adapters
  title: backend/src/collections/infra/search_adapters.py
  resource: ../../../backend/src/collections/infra/search_adapters.py
- id: collections-counts
  title: backend/src/collections/infra/counts.py
  resource: ../../../backend/src/collections/infra/counts.py
- id: collections-container
  title: backend/src/collections/api/container.py
  resource: ../../../backend/src/collections/api/container.py
- id: collections-presenters
  title: backend/src/collections/api/presenters.py
  resource: ../../../backend/src/collections/api/presenters.py
- id: collections-indexer
  title: backend/src/collections/workers/indexer/handler.py
  resource: ../../../backend/src/collections/workers/indexer/handler.py
- id: collections-stream-indexer
  title: backend/src/collections/infra/stream_indexer.py
  resource: ../../../backend/src/collections/infra/stream_indexer.py
- id: collections-index-writer
  title: backend/src/collections/infra/index_writer.py
  resource: ../../../backend/src/collections/infra/index_writer.py
- id: collections-reindex
  title: scripts/reindex-collections.py
  resource: ../../../scripts/reindex-collections.py
---

# Collections listing and favorites

## Overview

`GET /collections` is answered from the collections index, which one indexer fills from the table
stream. The index only chooses candidates. The service re-reads each candidate from the table,
decides access on those rows, and returns the rows the caller can read. A stale or forged index
document can therefore be dropped and never be trusted, and a list never depends on index data for
authorization. Favorites are one row per user and collection in the table.

## Rules and behaviour

### The list

```mermaid
sequenceDiagram
    participant Client
    participant API as API function
    participant Index as Collections index
    participant Table as collections table
    Client->>API: GET /collections with filters, sort and cursor
    API->>Index: candidate ids and sort values
    Index-->>API: one page of candidates
    API->>Table: batch read of the rows and their ancestors
    API->>API: keep the rows the caller can read
    API-->>Client: items and a cursor
```

The diagram shows a list request: the index names candidates, the table decides.

The filters, all optional:

| Parameter | Effect |
|---|---|
| `parentId` | Direct children of that collection. |
| `rootOnly` | Collections with no parent. It cannot be combined with `parentId`. |
| `ownerId` | Collections whose owner has this id. |
| `typeId` | Collections of that type. |
| `search` | Words that must all appear in the name or description. A hit in the name weighs twice a hit in the description. |
| `favorite` | Only the caller's favorites, up to 1,000 of them. |
| `includeDeleted` | Also the deleted collections the caller may recover, and what is under them. |
| `sort` | `name`, `createdAt` or `updatedAt`, each with a leading `-` for descending. The default is `-updatedAt`. Names sort as stored, in byte order, so capital letters come before lower-case ones. Equal values sort by id. |
| `limit` | 1 to 100, default 50. |
| `cursor` | The `cursor` of the previous page. |

The index query holds only active collections, and leaves out every descendant of a deleted root.
It finds the deleted roots with one filtered query, up to 1,000 of them, which stays small because
roots are purged after 30 days. A deleted collection is in a list only when the request sets
`includeDeleted`, and only for a caller who may recover it: its owner, an owner or admin of the
owning team, or a tenant admin. The index query then holds active and deleted collections and
leaves no subtree out, and the access rule drops every deleted candidate the caller may not
recover. A collection under a deleted one reads `status: deleted` as well; only the one that was
itself deleted carries `deletedAt`, and that is the one to recover. `GET
/collections/{id}/children` takes the same parameter: it then lists the deleted children the
caller may recover, and answers for a deleted parent instead of `COLLECTION_NOT_FOUND`. The tree
on the collections page sets it while **Show deleted** is on. A person who may recover a
collection also reaches it by its id.

Filtering by access can leave a page short. The service then reads up to four further pages of
candidates, each of at most 100, and stops when the page is full or the index is exhausted. There is
no scan fallback: a page that stays short still returns a `cursor`, and a client keeps asking until
no cursor comes back. The cursor is the position in the index, encoded as text, and it only decides
where the next page starts. A malformed one fails with `INVALID_PAGE_TOKEN`.

The index lags the table by about a second. A collection that was just created or changed can be
missing from a list, or show its earlier values, until the indexer catches up. Create, update and
move answers carry the new row, so a client does not need to list to see its own write.

### Counts

A collection response carries `counts`: `itemCount`, `subCollectionCount`, `subtreeItemCount`,
`subtreeCollectionCount` and `asOf`. No counter is stored on any row. `infra/counts.py` computes
them from aggregates on the two indexes: items of the collection that are not excluded, children
that are not deleted, and the same two counts for the whole subtree by `path`. The API function
builds the service with that provider, and a listing, a page of children, the ancestors, one
collection and the favorites carry counts. The counts are advisory: when the index cannot answer,
the four counts and `asOf` are `null` and the request still succeeds.

### Favorites

A favorite is the row `FAVORITE#COLLECTION#{collectionId}` under the user's partition. There is no
cap and a favorite is private to its user.

- `PUT /collections/{id}/favorite` needs read access to the collection and repeating it changes
  nothing. A deleted collection fails with `COLLECTION_DELETED`. The answer is `{id, favorite: true}`.
- `DELETE /collections/{id}/favorite` needs no access, so a person can always clean up after a
  collection became unreadable. A favorite that does not exist is not an error.
- `GET /collections/favorites` lists the caller's favorites in collection id order, with
  `favorite: true` on each. It reads the rows from the table, decides access on each collection, and
  leaves out any the caller cannot read. It reads up to four pages to fill `limit`, which
  defaults to 50 and is at most 100.

A purge, a deleted user and a removed member delete favorites. See [lifecycle](lifecycle.md).

### Keeping the index current

One indexer reads the table stream for core rows and item rows, in batches of 25 or after 5
seconds, and writes both indexes in one bulk request. It retries a failing batch 3 times,
bisecting it, and reports only the failed records. A record that still fails goes to the
dead-letter queue. The write rules, the external versions and the rewrite of item paths are in
[data model](data-model.md#search-indexes).

An item document needs its collection's `path`. The indexer takes it from a core row earlier in the
same batch, then from the indexed collection document. When the collection is not indexed yet, the
item record fails and is retried, which lets the core write land first.

The indexer reports `DocumentsIndexed`, `DocumentsDeindexed`, `StaleWritesDropped`, `IndexFailures`
and `IndexLagSeconds`. A write that loses to a newer version counts as dropped, not as a failure.
`scripts/reindex-collections.py` rebuilds both indexes from the table for a list of tenants, with a
checkpoint file, and writes with the same external versions as the indexer.

### Health

The health route, `/collections/health`, runs a dependency check of the collections table.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `GET /collections` | `collections:list` | Rows the caller can read |
| `GET /collections/favorites` | `collections:list` | Rows the caller can read |
| `PUT /collections/{id}/favorite` | `collections:read` | `viewer` |
| `DELETE /collections/{id}/favorite` | `collections:read` | None |
| `/collections/health` | `platform.observability:read` | None |

The routes are in [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | `sort` is not one of the six values, `limit` is not a positive integer, or `parentId` and `rootOnly` are both given. |
| `INVALID_PAGE_TOKEN` | 400 | The `cursor` is malformed. |
| `COLLECTION_NOT_FOUND` | 404 | A favorite is added for a collection the caller cannot read. |
| `COLLECTION_DELETED` | 409 | A favorite is added for a deleted collection. |

## Limits

| Limit | Value |
|---|---|
| List page | 100 |
| Candidates asked of the index per page | 20 to 100 |
| Follow-up candidate pages | 4 |
| Deleted roots excluded from a list | 1,000 |
| Favorites used by `favorite=true` | 1,000 |
| Indexer batch | 25 records or 5 seconds |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)
- [Sharing and access](sharing.md)
- [Lifecycle](lifecycle.md)
