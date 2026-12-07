---
type: Domain Topic
title: Collections listing and search
description: How the collection list is answered from the OpenSearch projection, how the indexer keeps it current, which filters and sorts exist, and how the list falls back to a table scan.
status: draft
owners:
- media-platform
sources:
- id: collections-search
  title: backend/src/collections/domain/collection_search.py
  resource: ../../../backend/src/collections/domain/collection_search.py
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-dependencies
  title: backend/src/collections/api/dependencies.py
  resource: ../../../backend/src/collections/api/dependencies.py
- id: collections-manage-collections
  title: backend/src/collections/api/routes/manage_collections.py
  resource: ../../../backend/src/collections/api/routes/manage_collections.py
- id: collections-index-worker
  title: backend/src/collections/workers/index_collections/handler.py
  resource: ../../../backend/src/collections/workers/index_collections/handler.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-stack
  title: infra/stacks/collections_service_stack.py
  resource: ../../../infra/stacks/collections_service_stack.py
- id: opensearch-constants
  title: infra/constants/_services/opensearch.py
  resource: ../../../infra/constants/_services/opensearch.py
---

# Collections listing and search

## Overview

`GET` `/collections` returns the collections the caller may read. The service answers it from the
`collections-0001` OpenSearch index, which an indexer worker keeps current from the table's
stream. The index chooses which collections come back and in which order. The service then reads
each one from the table, because the table is the system of record and the only place that
computes what the caller may do with a collection. When the index is not configured or fails, the
service lists from the table instead.

## Rules and behaviour

### Request

| Parameter | Meaning |
|---|---|
| `limit` | 1 to 100, default 50. |
| `cursor` | The `nextCursor` of the previous page. |
| `isShared` | `true` returns collections whose access comes from a share. `false` returns collections the caller owns, directly or through a team. Absent returns both. |
| `search` | Text matched against name and description. |
| `ownerId`, `teamId` | The owning user, or the owning team. |
| `collectionTypeId` | The collection type. |
| `parentCollectionId` | The direct parent. |
| `rootOnly` | `true` returns collections with no parent. In the index query it takes precedence over `parentCollectionId`. In the table fallback both filters apply, so the two together match nothing. |
| `creationSource`, `pipelineId` | The creation context. |
| `sortBy`, `sortOrder` | `name`, `createdAt`, `updatedAt` or `assetCount`, and `asc` or `desc`. The defaults are `updatedAt` and `desc`. The snake_case spellings are accepted. |

Boolean parameters accept `true`, `1` and `yes`.

### Answer from the index

1. The service builds one query. It requires the caller's tenant and `status: active`, applies the
   filters, and applies a visibility rule. A tenant admin has no visibility rule beyond the
   tenant. Any other caller matches a collection when either of these holds:
   - `readable_by` contains the caller's `user:{id}` token or one of their `team:{id}` tokens. This
     covers the owner, the owning team and every share without an expiry.
   - The document has `has_expiring_shares` and a `sharedWith` entry for the caller or one of
     their teams that has not expired.
2. A `search` text is a multi-field match on `name` (weight 3), `name.keyword` (weight 5) and
   `description`.
3. The query sorts by the chosen field and then by `collection_id` ascending, so each page ends at
   a unique sort position. The cursor is the base64 form of the last hit's sort values. A page
   returns a cursor only when it is full. A cursor that cannot be decoded starts the list from the
   beginning.
4. For each hit, the service reads the collection from the table by id. The response is built from
   the table record, with the caller's `my_permission` and `permissions`, and the favorites of the
   whole page resolved together.
5. An unsupported `sortBy` fails with a 400 `BAD_REQUEST`, and the service does not fall back.

A collection that is in the index but gone from the table, or soft-deleted, makes the table read
raise `COLLECTION_NOT_FOUND`, and that error ends the whole list request with a 404. The condition
lasts until the indexer catches up with the stream.

### Fallback to the table

The service lists from the table when `OPENSEARCH_ENDPOINT` is empty, when the search client cannot
be imported, or when the query raises an error. It logs the error, and for a failed query it also
logs `CollectionsListDegraded`.

- It reads up to 10 pages of `max(2 × limit, 50)` active collections through a filtered scan,
  keeps those the caller can read and that match the filters, sorts the matches, and returns up to
  `limit`.
- The scan applies `isShared`, `search` (a case-insensitive substring of name and description),
  `ownerId`, `teamId`, `collectionTypeId`, `parentCollectionId`, `rootOnly`, `creationSource` and
  `pipelineId`.
- The sort covers one page of the scan, not the whole result. An unknown `sortBy` sorts by
  `updatedAt`.
- When a page holds more matches than `limit`, the cursor points to the start of that page, so the
  next request reads it again.

### Related reads

- **Children.** `GET` `/collections/{collectionId}/children` reads the children from the parent
  lookup of the table, filters by read access, sorts by name and pages with an offset cursor.
- **Favorites.** `GET` `/collections/favorites` pages the caller's favorites. See
  [sharing and access](sharing.md).
- **Art credits.** `GET` `/collections/art-credits` is described in [cover art](cover-art.md).

### The indexer

The worker `collections-indexer` reads the table's stream and projects core rows only. The event
source filters on the sort key `META#CORE`, so item, rule, exclusion and lease rows never reach it.

- It starts at the oldest record, reads batches of up to 25 records with a window of 5 seconds,
  retries a failed batch 3 times, splits a failing batch in halves, and reports each failed
  record by sequence number. A record that keeps failing goes to the `collections-indexer`
  dead-letter queue.
- An insert or a modify indexes the new image under the document id `{tenantId}#{collectionId}`.
  Repeated delivery overwrites the document. A remove deletes it, and a delete of a missing
  document is not an error.
- A record without a sequence number that fails raises an error and fails the batch.
- The worker counts `CollectionsIndexed`, `CollectionsDeindexed` and `IndexDocumentFailed`.

The index mapping is closed (`dynamic: false`). Fields outside the mapping are stored in the
document source and are not searchable. The mapping has one shard, one replica and a refresh
interval of one second. The projected document is described in [data model](data-model.md).

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collections` | `collections:list` |
| `GET` `/collections/{collectionId}` | `collections:read` |
| `GET` `/collections/favorites` | `collections:list` |

The routes are in [API](api.md).

## Limits

| Limit | Value |
|---|---|
| Page size | 1 to 100, default 50 |
| Fallback scan | 10 pages of `max(2 × limit, 50)` rows |
| Indexer batch | 25 records, 5 seconds, 3 retries |

## Related

- [Overview](overview.md)
- [Sharing and access](sharing.md)
- [Data model](data-model.md)
- [Search](../search/overview.md)
