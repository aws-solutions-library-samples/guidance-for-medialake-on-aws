---
type: Domain Topic
title: Collections data model
description: The rows the Collections service stores, their keys and indexes, the fields of each row, how versions guard writes, and the two search indexes projected from the table.
status: draft
owners:
- media-platform
sources:
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-keys
  title: backend/src/collections/domain/keys.py
  resource: ../../../backend/src/collections/domain/keys.py
- id: collections-table
  title: backend/src/collections/infra/table.py
  resource: ../../../backend/src/collections/infra/table.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-item-repository
  title: backend/src/collections/infra/item_repository.py
  resource: ../../../backend/src/collections/infra/item_repository.py
- id: collections-aux-repositories
  title: backend/src/collections/infra/aux_repositories.py
  resource: ../../../backend/src/collections/infra/aux_repositories.py
- id: collections-index-documents
  title: backend/src/collections/domain/index_documents.py
  resource: ../../../backend/src/collections/domain/index_documents.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: opensearch-constants
  title: infra/constants/_services/opensearch.py
  resource: ../../../infra/constants/_services/opensearch.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
---

# Collections data model

## Overview

The Collections service stores every record in one DynamoDB table named `collections-v2`
(`<resource-prefix>-<environment>-collections-v2`). The table is encrypted with the platform's
customer-managed key and streams new and old images of every change. Two OpenSearch indexes are
projections of the table: they answer lists and counts, and they are never the source of a
decision. The service reads every authorization input from table rows.

Every partition key starts with `TENANT#{tenantId}`, so a row of one tenant never shares a
partition with a row of another. Every query is also bounded by the tenant of the request.

## Rules and behaviour

### Rows

| Row | `PK` | `SK` | Written by |
|---|---|---|---|
| Collection core | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `META#CORE` | The API, the path rewrite worker, the lifecycle worker and the purge worker. |
| Item | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `ITEM#{refKey}` | The API, the saved-match consumer and the lifecycle worker. |
| Rule | `TENANT#{tenantId}#COLLECTION#{collectionId}` | `RULE#{ruleId}` | The API and the saved-match consumer. |
| Cover waiting to be released | `TENANT#{tenantId}#COLLECTION#{rootId}` | `PURGE#COVER#{collectionId}` | The purge worker. |
| Grantee | `TENANT#{tenantId}#GRANTEE#{granteeId}` | `GRANT#{collectionId}` | The API, for each user or team grant. |
| Favorite | `TENANT#{tenantId}#USER#{userId}` | `FAVORITE#COLLECTION#{collectionId}` | The API. |
| Collection type | `TENANT#{tenantId}#COLLECTION_TYPE#{typeId}` | `META#CORE` | The API. |
| Erasure checkpoint | `TENANT#{tenantId}#ERASURE` | `CHECKPOINT` | The erasure sweeper. |

The partition of a collection holds its core row, its item rows, its rule rows and, during a
purge, the cover rows of its subtree. A query of one partition therefore reads one collection.
The `ref key` of an item is `ASSET#{assetId}` for an asset, `ENTITY#{entityId}` for an entity and
`ASEG#{assetId}#...` for a segment. A segment key encodes the extent: `#T#` followed by the start
and end in microseconds for a time range, `#P#` for a time point, `#G#` for a page range and `#R#`
for a region.

### Indexes

The table has four global secondary indexes. A row appears in an index only when it carries both
key attributes of that index.

| Index | Partition key | Sort key | Projection | Rows | Reader |
|---|---|---|---|---|---|
| `by-parent` | `parentKey` | `nameKey` | All attributes | Core, type and favorite rows. | The children list, the type list, and the erasure sweeper and the purge walk. |
| `by-owner` | `ownerKey` | `collectionKey` | Keys only | Core rows. | Owner rehoming, and the orphaned collection list. |
| `by-grantee` | `granteeKey` | `collectionKey` | Keys only | Grantee rows. | Removal of the grants of a deleted user or team. |
| `by-ref` | `refLookupKey` | `collectionKey` | Keys only | Item and favorite rows. | Item cleanup when an asset or entity is deleted, the reverse lookup by item, and favorite cleanup when a collection is purged. |

The key attributes are built by `backend/src/collections/domain/keys.py`:

- `parentKey` is `TENANT#{tenantId}#PARENT#{parentId}`, or `...#PARENT#ROOT` for a root collection.
  Type rows use `...#PARENT#COLLECTION_TYPES` and favorite rows use `...#PARENT#FAVORITES`, so the
  type list and the erasure of favorites need no scan and no extra index. `nameKey` is the
  case-folded name, `#`, and the id, so equal names page in a stable order.
- `ownerKey` is `TENANT#{tenantId}#OWNER#{kind}#{ownerId}`. `collectionKey` is the collection id.
- `granteeKey` is `TENANT#{tenantId}#GRANTEE#{granteeId}`. A tenant-wide grant has no grantee row.
- `refLookupKey` of an item is `TENANT#{tenantId}#REF#{owningRef}`, where `owningRef` is
  `ASSET#{assetId}` for an asset and for every segment of it, or `ENTITY#{entityId}`. One partition
  therefore holds every item that an asset owns. `collectionKey` is `{collectionId}#{refKey}`.
- `refLookupKey` of a favorite is `TENANT#{tenantId}#FAVORITE#COLLECTION#{collectionId}` and its
  `collectionKey` is the user id, so a purge finds every user's favorite of a collection.

### Core row

The core row holds one collection.

| Field | Meaning |
|---|---|
| `name`, `description` | Text of at most 255 and 2,000 characters. Sibling names are not unique. |
| `owner` | `{kind, id}` where `kind` is `user`, `team` or `tenant`. A `tenant` owner marks an [orphaned collection](lifecycle.md#orphaned-collections). |
| `parent_id`, `path`, `path_version` | The parent and the ancestor ids, root first. `parent_id` is the truth. `path` is a derived copy for subtree reads. [Hierarchy](hierarchy.md) explains both. |
| `type_id` | The [type](types.md). Its block's newest live major validates the metadata. |
| `metadata` | An object of at most 64 KiB, validated against the block. |
| `block_version` | The full `MAJOR.MINOR.PATCH` of the block artifact `metadata` was last checked against. Absent for a type with no block. |
| `cover`, `auto_cover` | The three [cover](cover-art.md) slots, and the first four item ref keys that the automatic cover shows. |
| `grants` | Three maps, `users`, `teams` and `tenant`, each keyed by grantee id. Each entry holds the level, the optional expiry, the granter and the grant time. See [sharing](sharing.md). |
| `inherit` | Whether grants of ancestors count. Default true. |
| `status`, `deleted_at`, `deleted_by`, `purge_started_at` | The [deletion state](lifecycle.md). |
| `rule_count` | The number of rule rows. The rule repository changes it in the transaction that writes the rule row. |
| `version` | The optimistic-lock counter. Every write bumps it, except the counters named below. |
| `created_at`, `created_by`, `updated_at`, `updated_by` | Audit fields. |

A grants map is updated one key at a time (`SET grants.users.<id>`), so two concurrent shares
cannot undo each other. A rule count change and an automatic cover change do not bump `version`.
The core row also keeps `owner_change_reason`, which the relay reads for `CollectionOwnerChanged`,
`last_grant_revoked_reason`, which the update that removes a grant sets (`member_removed`,
`user_deleted` or `team_deleted`) or clears and which the relay reads for `CollectionGrantRevoked`,
and a descendant of a deleted root keeps `purge_root_id` once its purge starts.

### Item row

| Field | Meaning |
|---|---|
| `kind`, `ref_key`, `ref` | `asset`, `asset_segment` or `entity`, the key and the full reference. |
| `inclusions` | A map from an inclusion id to its record. `manual` is a hand-made inclusion. `rule:{ruleId}` is a rule inclusion and carries `rule_version` and `seq`. Each record also has `added_at` and, for a person, `added_by`. |
| `excluded` | True after a person removed a rule-fed item. |
| `order_key` | The fractional position, compared as a string. |
| `item_version` | A counter bumped on every state change of the row. |
| `annotations` | An object stored and returned unchanged. |

An item is present when it has at least one inclusion and `excluded` is false. [Items](membership.md)
describes the transitions.

### Rule row

| Field | Meaning |
|---|---|
| `name`, `document` | The label and the rule document. The document belongs to Search and is stored unchanged. |
| `rule_version` | Counts changes of the document. |
| `state` | `pending`, `backfilling`, `ready`, `failed` or `deleting`. |
| `saved_match_id`, `backfill_id`, `error` | The saved match and the backfill that Search reported, and the last failure. |
| `last_backfill` | `backfill_id`, `hit_count`, `completed_at`, `inclusion_count` and `drift` of the last completed backfill. |
| `delete_items`, `checkpoint` | The delete mode and the progress of the job that runs on the row. |

### Versions

A write that changes a core row is conditional on the row's `version` when the caller supplied
one. Item writes are conditional on `item_version` and retry up to 10 times when the row changes
under them. Rule writes are conditional on `rule_version`. `path_version` rises with each move of
the collection itself, and a path rewrite sets a descendant's `path_version` to the larger of its own
and the move's.

### Search indexes

| Index | Document id | One document per | Fields |
|---|---|---|---|
| `collections-v2-0001` | `{tenantId}#{collectionId}` | Collection | `tenantId`, `collectionId`, `name` (text, with a `keyword` subfield), `description`, `owner.kind`, `owner.id`, `parentId`, `path`, `pathVersion`, `typeId`, `status`, `createdAt`, `createdBy`, `updatedAt`, `updatedBy`, `deletedAt`, `version`, and a reserved `tags`. |
| `collection-items-0001` | `{tenantId}#{collectionId}#{refKey}` | Item row | `tenantId`, `collectionId`, `path` (copied from the collection), `refKey`, `kind`, `refId`, `orderKey`, `inclusions` (stored, not searchable), `excluded`, `itemVersion`. |

Both mappings are strict: a field the mapping does not list fails the bulk item. Neither document
holds sharing data. The index templates match `collections-v2-*` and `collection-items-*`, which
do not overlap. A breaking mapping change creates a new index name and a reindex with
`scripts/reindex-collections.py`.

One indexer writes both indexes from the table stream. Every write uses `version_type=external`
with the row's `version` (core) or `item_version` (item), so an older write loses. A deleted row
deletes its document with the removed row's version plus one, so no later stale write brings the
document back. Every write and every query uses the tenant id as the routing value. An item
document copies the `path` of its collection. A core write that changes `path` or `path_version`
makes the indexer rewrite the `path` of that collection's item documents with an update by query
bounded by tenant and collection.

### Retention and deletion

A soft-deleted collection keeps its rows for 30 days. The [purge](lifecycle.md) then deletes the
rows. A deleted tenant's rows are removed by the erasure sweeper. No row has a time-to-live.

## Interfaces

Other services read this data through events, not through the table. The relay publishes the
facts that Auth projects into its own table (see [events](events.md)). The Search service reads
no Collections store.

## Limits

| Limit | Value |
|---|---|
| Collection name | 255 characters |
| Description | 2,000 characters |
| Metadata | 64 KiB serialized |
| Nesting | A path of at most 99 ancestors, so 100 levels |
| Grants per collection | 100, counting users, teams and tenant-wide |
| Rules per collection | 20 |
| Items per bulk call | 250 |
| Page size of a DynamoDB query | 500 |
| Keys per batch read | 100 |
| Actions per transaction | 100 |

A core row of 100 grants, a path of 100 ids and 64 KiB of metadata stays well under the 400 KB
DynamoDB item limit.

## Related

- [Overview](overview.md)
- [Items and ordering](membership.md)
- [Sharing and access](sharing.md)
- [Listing and search](listing.md)
- [Events](events.md)
