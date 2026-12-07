---
type: Domain Topic
title: Collections items and ordering
description: How assets and asset segments become items of a collection, how their play order is kept, how removal by hand differs from removal by a rule, and how a purged asset leaves every collection.
status: draft
owners:
- media-platform
sources:
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-manage-items
  title: backend/src/collections/api/routes/manage_items.py
  resource: ../../../backend/src/collections/api/routes/manage_items.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: collections-asset-cleanup
  title: backend/src/collections/workers/asset_cleanup/handler.py
  resource: ../../../backend/src/collections/workers/asset_cleanup/handler.py
- id: collections-models
  title: backend/src/collections/domain/models.py
  resource: ../../../backend/src/collections/domain/models.py
---

# Collections items and ordering

## Overview

An item is a reference to an asset or to one segment of an asset. A collection stores the
reference, not the media. Items are added and removed one at a time or in batches of up to 100, are
ordered by an integer position, and leave the collection when their asset is permanently deleted.

## Rules and behaviour

- **Item identity.** An item is a platform reference, validated by the shared reference parser.
  Its key is the canonical key of the reference: `ASSET#{assetId}` for a whole asset, and a key
  that includes the extent for a segment. A reference to an entity is refused with
  `VALIDATION_ERROR`. A reference that does not parse is refused with the parser's message. The
  service does not check that the asset exists.
- **Adding is idempotent.** Adding a key that is already present adds nothing and is reported as
  skipped. A write that fails is reported as failed and does not stop the rest of the batch. The
  response lists `added`, `skipped` and `failed`, each with a count and the items.
- **Add status.** A single add returns 201 when it added the item, and 200 when it skipped it. A
  bulk add returns 200.
- **Capability.** Adding, removing, replacing and reordering require the capability to write
  contents. See [sharing and access](sharing.md).
- **Position.** A new item takes the highest position in the collection plus 1,024. Items of one
  batch take consecutive steps in request order. A listing in play order sorts by position and
  then by key.
- **Reorder.** `POST` `/collections/{collectionId}/items/{refKey}/position` names the item to move
  and its new neighbours with `after` and `before`. The item takes the midpoint between them. When
  no whole number fits between them, the service renumbers every other item at multiples of 1,024,
  starting at 2,048, and then places the item. When both neighbours are given they must be next to
  each other once the moving item is lifted out; otherwise the call fails with `VALIDATION_ERROR`.
  The response lists the whole collection in play order.
- **Replace.** `PUT` `/collections/{collectionId}/items/{refKey}` swaps an item for another one of
  the same owning asset, at the same position, in one transaction. This is how the extent of a
  segment changes. The call fails when the old item is absent, when the new key is already present,
  or when the new item belongs to another asset. It emits `CollectionItemsRemoved` and then
  `CollectionItemAdded`, and does not change the count.
- **Listing.** The default listing pages in key order. With `ordered=true` it returns every item in
  play order in one response, with no cursor.
- **Item keys in paths.** An item key contains `#`, so a path carries it URL-encoded. The service
  decodes it before use.
- **Counts and events.** After an add, the service increases `asset_count` by the number added and
  emits one `CollectionItemAdded` per item. After a removal, it decreases the count by the number
  removed and emits one `CollectionItemsRemoved` for the whole call. Each call that changes
  membership also pushes one `collections.membership_changed` message; a reorder pushes
  `collections.order_changed`.
- **Item count in events.** The `new_item_count` of an event is the count read before the call,
  plus or minus the change. It is not read again after the write.

### Removal and exclusions

A removal names the keys to delete. It reports `removed`, `not_found`, `excluded_from_rules` and
`failed_exclusions`.

When a caller removes an item that a rule added (`added_via` is `rule`), the service writes an
exclusion for the key. The rule evaluator then never adds that key again. A removal made by the
system, such as the cleanup worker, writes no exclusion.

- The service checks the exclusion cap before it deletes anything. A call that would take the
  collection past 1,000 exclusions fails with `VALIDATION_ERROR` and removes nothing.
- When an exclusion write fails after the item is removed, the removal stands and the key appears
  in `failed_exclusions`. A rule may add the item again on its next evaluation.
- `POST` `/collections/{collectionId}/items/{refKey}/reinclude` deletes the exclusion so that rules
  may add the item again. It returns `excluded: false` whether or not an exclusion existed.

### Removal when an asset is purged

The cleanup worker keeps collections free of dangling items.

1. It receives `AssetPermanentlyDeleted` from `media-lake.assets` or `ObjectDeleted` from
   `media-lake.connectors`. It reads the tenant and the asset from `tenant_id` or `tenantId` and
   from `asset_id`, `assetId`, `inventory_id` or `inventoryId`.
2. It queries the owning-asset lookup for every `(collection, item key)` pair of that asset.
3. For each collection it deletes the items, lowers the count by the number actually deleted, and
   emits one `CollectionItemsRemoved` with `removed_by` set to `system` and `removed_via` set to
   `asset_deleted`.

Trashing an asset is reversible, so no event rule routes trash events to the worker. If
`AssetSoftDeletedToTrash` or `AssetRestoredFromTrash` arrives anyway, the worker skips it and
membership stays. An event without a tenant or an asset is logged and dropped. The worker does not
remove exclusions.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/collections/{collectionId}/items` | `collections.items:list` |
| `POST` `/collections/{collectionId}/items` | `collections.items:add` |
| `POST` `/collections/{collectionId}/items/bulk` | `collections.items:add` |
| `DELETE` `/collections/{collectionId}/items/bulk` | `collections.items:remove` |
| `PUT` `/collections/{collectionId}/items/{refKey}` | `collections.items:add` |
| `DELETE` `/collections/{collectionId}/items/{refKey}` | `collections.items:remove` |
| `POST` `/collections/{collectionId}/items/{refKey}/position` | `collections.items:add` |
| `POST` `/collections/{collectionId}/items/{refKey}/reinclude` | `collections.items:add` |

The routes are documented in [API](api.md). The events are in [events](events.md).

## Limits

| Limit | Value |
|---|---|
| Items per bulk add or bulk remove | 100 |
| Exclusions per collection | 1,000 |
| Position step | 1,024 |
| Page size | 1 to 100, default 50 |

## Related

- [Overview](overview.md)
- [Dynamic rules](rules.md)
- [Data model](data-model.md)
- [Assets](../assets/overview.md)
