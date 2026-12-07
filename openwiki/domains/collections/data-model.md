---
type: Domain Topic
title: Collections data model
description: The records the Collections service stores, their keys and fields, the single index that serves two lookups, and the search document projected from each collection.
status: draft
owners:
- media-platform
sources:
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-indexer
  title: backend/src/collections/workers/index_collections/handler.py
  resource: ../../../backend/src/collections/workers/index_collections/handler.py
- id: collections-constants
  title: infra/constants/_services/collections.py
  resource: ../../../infra/constants/_services/collections.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
---

# Collections data model

## Overview

The service stores every record in one DynamoDB table and projects each collection core row into
one OpenSearch index. The table is the system of record. The index serves listing only. Field
names are snake_case in storage and camelCase on the wire.

## Rules and behaviour

- **One partition per collection.** The core row, items, rules, exclusions and the evaluation
  lease of one collection share the partition key `TENANT#{tenantId}#COLLECTION#{collectionId}`.
  Deleting a collection permanently deletes every row under that key.
- **Ownership is exclusive.** A core row has `owner_id` or `owner_team_id`, never both and never
  neither.
- **Sharing lives on the core row.** The maps `shared_with_users` and `shared_with_teams` are the
  access list. The custom authorizer reads them from the row.
- **Counts are a cache.** `asset_count` and `sub_collection_count` are adjusted with atomic
  increments after the write they describe. A failed adjustment is logged and does not fail the
  request, so a count can drift from the number of rows. The collections index document carries the
  same cached values.
- **Writes use a version.** Every core row update increments `version`. The repository accepts an
  expected version, and then raises `VERSION_CONFLICT` on a mismatch. The service's own update paths
  do not pass one.
- **Cursors are opaque.** A table cursor is the base64 form of the DynamoDB last key. A malformed
  cursor is ignored and the read starts from the beginning.

### Collection core

Key: `META#CORE`.

| Field | Meaning |
|---|---|
| `tenant_id`, `collection_id` | Identity. `collection_id` is a UUID. |
| `name`, `description` | Display text. Name is unique among siblings, compared without case. |
| `collection_type_id` | The type. Set at creation and immutable. Default `default`. |
| `owner_id`, `owner_team_id` | The owner. |
| `shared_with_users`, `shared_with_teams` | Maps from principal id to `{permission, shared_by, shared_at, expires_at?}`. |
| `parent_collection_id`, `ancestor_ids` | The parent, and the chain of ancestors from the root. |
| `membership_type` | `manual`, `dynamic` or `hybrid`. |
| `asset_count`, `sub_collection_count` | Cached counts. |
| `schema_id`, `metadata`, `tags`, `color` | Typed metadata and presentation. |
| `cover_art` | Map from slot to the stored cover art record. See [cover art](cover-art.md). |
| `creation_context` | Immutable provenance: `source` (`manual`, `pipeline`, `agent`, `template`), `created_by`, and for a pipeline `pipeline_id`, `execution_id`, `node_id`, `pipeline_name`, `node_name`. |
| `status` | `active` or `deleted`. |
| `created_at`, `created_by`, `updated_at`, `updated_by`, `version` | Audit fields. |
| `deleted_at`, `deleted_by`, `scheduled_purge_at` | Present while the collection is soft-deleted. |
| `GSI4PK`, `GSI4SK` | The parent lookup keys. See [the index](#the-overloaded-index). |

### Item

Key: `ITEM#{ref_key}`.

| Field | Meaning |
|---|---|
| `ref` | The platform reference: `{kind: asset, assetId}` or `{kind: asset_segment, assetId, extent}`. |
| `ref_key` | The canonical key of the reference. |
| `provenance` | Which lane rows a segment was lifted from. It is never part of the identity. |
| `added_at`, `added_by`, `added_via` | When, by whom and how the item entered. `added_via` is `manual`, `rule`, `pipeline` or `portal_auto_assign`. |
| `rule_id` | The rule that added the item, when a rule did. |
| `position` | The play order. |
| `GSI4PK`, `GSI4SK` | The owning-asset lookup keys. |

### Rule

Key: `RULE#{ruleId}`. Fields: `name`, `rule_type` (`metadata`, `tag`, `type`, `date`,
`composite` or `semantic`), `is_active`, `conditions` (a list of `{field, operator, value}`),
`logical_operator` (`AND` or `OR`), `semantic_query`, `semantic_threshold`, `last_evaluated_at`,
`match_count`, `created_at`, `created_by` and `updated_at`.

### Exclusion

Key: `EXCLUSION#{ref_key}`. Fields: `ref_key`, `excluded_at`, `excluded_by`.

### Evaluation lease

Key: `LEASE#RULE_EVALUATION`. Fields: `holder`, `acquired_at`, `expires_at_epoch` and `ttl`. A
lease is free when it does not exist or `expires_at_epoch` is in the past. The table has no
time-to-live setting, so the `ttl` attribute is written but nothing reaps an abandoned lease. The next
evaluation overwrites it.

### Favorite

Partition key `TENANT#{tenantId}#USER#{userId}`, sort key `FAVORITE#COLLECTION#{collectionId}`.
Fields: `user_id`, `collection_id`, `favorited_at`. Purging a collection does not delete its
favorites. A favorites listing skips a favorite whose collection is gone or soft-deleted.

### Collection type

Partition key `TENANT#{tenantId}#COLLECTION_TYPE#{typeId}`, sort key `META#CORE`. Fields:
`type_id`, `name`, `description`, `icon`, `color`, `schema_id`, `allowed_asset_types`,
`default_metadata`, `is_system`, `created_at`, `created_by`, `updated_at`.

## The overloaded index

The table has one global secondary index, `GSI4`, with partition key `GSI4PK` and sort key
`GSI4SK`. It serves two lookups that cannot collide, because each row type carries only one pair
of keys and the partition values carry different segments.

| Lookup | `GSI4PK` | `GSI4SK` | Written on | Used by |
|---|---|---|---|---|
| Owning asset to items | `TENANT#{tenantId}#ASSET#{assetId}` | `COLLECTION#{collectionId}#ITEM#{ref_key}` | Item rows | The cleanup worker. |
| Parent to children | `TENANT#{tenantId}#PARENT#{parentId}` | `COLLECTION#{collectionId}` | Core rows | Sibling name checks and cascade delete. |

A collection with no parent uses the sentinel `ROOT` in place of the parent id. A move rewrites
the core row's `GSI4PK` and `GSI4SK`.

The index projects `collection_id`, `name`, `status`, `membership_type`, `owner_id` and
`owner_team_id`. It does not project the sharing maps. A child read from the index is therefore a
partial record, and a caller that needs the whole record reads it again by id. A global secondary
index cannot be read with a consistent read.

## The search document

The indexer projects each core row into the `collections-0001` index under the document id
`{tenantId}#{collectionId}`. The document holds every core field except the table keys, with these
changes:

| Field | Content |
|---|---|
| `sharedWith` | A list of `{principalId, principalType, permission, expiresAt}`, one per entry of the two sharing maps. The maps themselves are not indexed. |
| `readable_by` | A sorted list of `user:{id}` and `team:{id}` tokens: the owner, the owning team, and every share without an expiry. |
| `has_expiring_shares` | True when any share carries an expiry. |

A time-limited share stays out of `readable_by`, because a lapse cannot re-index the document.
The query instead matches such shares in `sharedWith` against the current time.

## Retention and deletion

| Record | Deleted when |
|---|---|
| Collection and its rows | Soft-deleted first. The purge sweep deletes them permanently once `scheduled_purge_at` has passed. See [lifecycle](lifecycle.md). |
| Item | Removed by a caller, by rule reconciliation, or by the cleanup worker when its asset is purged. |
| Rule | Detached by a caller, or with the collection. |
| Exclusion | Cleared by a re-include, or with the collection. |
| Collection type | Deleted by a caller when no collection uses it. |
| Search document | Deleted when the table row is removed. A soft-deleted collection stays indexed with `status: deleted` and no query returns it. |

## Related

- [Overview](overview.md)
- [Items and ordering](membership.md)
- [Listing and search](listing.md)
- [Sharing and access](sharing.md)
