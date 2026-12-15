---
type: Domain Topic
title: Collections items and ordering
description: How assets, asset segments and entities become items of a collection, how inclusions and exclusions decide presence, how play order is kept, and how items are listed and looked up.
status: draft
owners:
- media-platform
sources:
- id: collections-items-service
  title: backend/src/collections/domain/items_service.py
  resource: ../../../backend/src/collections/domain/items_service.py
- id: collections-item-transitions
  title: backend/src/collections/domain/item_transitions.py
  resource: ../../../backend/src/collections/domain/item_transitions.py
- id: collections-order-keys
  title: backend/src/collections/domain/order_keys.py
  resource: ../../../backend/src/collections/domain/order_keys.py
- id: collections-type-rules
  title: backend/src/collections/domain/type_rules.py
  resource: ../../../backend/src/collections/domain/type_rules.py
- id: collections-item-repository
  title: backend/src/collections/infra/item_repository.py
  resource: ../../../backend/src/collections/infra/item_repository.py
- id: collections-items-search
  title: backend/src/collections/infra/items_search.py
  resource: ../../../backend/src/collections/infra/items_search.py
- id: collections-manage-items
  title: backend/src/collections/api/routes/manage_items.py
  resource: ../../../backend/src/collections/api/routes/manage_items.py
- id: collections-by-item
  title: backend/src/collections/api/routes/by_item.py
  resource: ../../../backend/src/collections/api/routes/by_item.py
- id: shared-refs
  title: layers/shared-utilities/python/shared_utilities/refs.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/refs.py
---

# Collections items and ordering

## Overview

An item is a reference to an asset, to a segment of an asset, or to an entity. A collection holds
at most one item per reference. The item row records why the item is there, as a set of
inclusions, and whether a person hid it, as an exclusion. The collection's play order is a string
on each row. Every change to an item is one conditional write of one row, so no counter exists
that a partial failure could leave wrong.

## Rules and behaviour

### Inclusions and exclusion

An item has inclusions and an `excluded` flag. A `manual` inclusion means a person added it. A
`rule:{ruleId}` inclusion means a [rule](rules.md) matched it, and records the rule version and
the sequence number of the document that matched. An item is present when it has at least one
inclusion and is not excluded. Only a change of presence leaves the service as an event.

| Action | Effect on the item row |
|---|---|
| Add by hand | No row: create it with `manual`. A row: add `manual`, and clear `excluded` if it was set. |
| Remove by hand | Drop `manual`. If a rule inclusion remains, set `excluded` and keep the row. If nothing remains, delete the row. |
| Rule hit | Set `rule:{ruleId}` unless a newer one is stored. Create the row if absent. A hit never clears `excluded`. |
| Rule miss | Drop `rule:{ruleId}` unless the stored one is newer than the miss. Delete the row when no inclusion remains. |
| Restore | Clear `excluded`. Delete the row if no inclusion remains. |
| Rule delete with `keep` | Replace `rule:{ruleId}` with `manual`, unless the item is excluded. |
| Rule delete with `remove` | Drop `rule:{ruleId}`. Delete the row when no inclusion remains. |
| Asset or entity deleted | Delete the row, whatever it holds. |
| Entity merged | Fold the row into the surviving entity's row: the union of inclusions, the newer record of each, excluded only if both rows were. |

```mermaid
stateDiagram-v2
    [*] --> Absent
    Absent --> Present: add by hand or rule hit
    Present --> Absent: remove by hand with no rule inclusion, or last rule miss
    Present --> Excluded: remove by hand while a rule includes the item
    Excluded --> Present: restore or add by hand
    Excluded --> Absent: restore or rule miss with no inclusion left
```

The diagram shows the three states of an item and the actions that move it between them.

An exclusion lasts only while a rule includes the item. A person who removes a rule-fed item hides
it. A later hit for the same document changes nothing the person sees. Only Restore shows it again.
When the last rule inclusion goes, the row goes with its exclusion.

### Adding items

`POST /collections/{id}/items` takes `items`, a list of at most 250 references. A reference is
`{"kind": "asset", "assetId": ...}`, `{"kind": "entity", "entityId": ...}`, or
`{"kind": "asset_segment", "assetId": ..., "extent": ...}`, where the extent is a time range, a time
point, a page range or a region. The caller needs the `contributor` level.

The call answers for every entry and one bad entry never fails the call:

- `added`: the item is present through `manual`.
- `skipped`: the item was already a member (`ALREADY_A_MEMBER`), or the same reference appears
  earlier in the request (`DUPLICATE_IN_REQUEST`).
- `failed`: the reference is not valid (`INVALID_REF`), the collection's type refuses it, or the row
  kept changing for 10 attempts (`ITEM_WRITE_CONFLICT`). A failed entry is safe to send again.

The response holds `results`, the rows the call changed in `items`, and a `summary` of the counts
of `added`, `removed`, `skipped` and `failed`. A client can update its list from `items` without
waiting for the index. Writes run with up to 10 rows in flight.

The collection's [type](types.md) can refuse an entry: `ITEM_KIND_NOT_ALLOWED` when the type lists
allowed kinds and the entry's kind is not among them, `MEDIA_TYPE_NOT_ALLOWED` when the type lists
media types and the asset's type is not among them, `ASSET_NOT_RESOLVED` when Assets cannot give
the media type, and `DUPLICATE_ASSET` when the type allows each asset once and the request names two
references to the same asset, or another reference to the asset is already present. The saved-match consumer does not
apply these rules to items that a rule adds.

### Removing and restoring

`POST /collections/{id}/items/remove` takes up to 250 `refKeys` and needs `contributor`. Each entry
is `removed` or `skipped` (`NOT_A_MEMBER`: the item is absent, or already hidden). The remove call
puts a rule-fed item into the excluded state and deletes any other row.

`GET /collections/{id}/items/excluded` lists the hidden items. `POST
/collections/{id}/items/{refKey}/restore` restores one. The ref key contains `#`, so a client sends
it percent-encoded. Restoring an item that is not excluded answers `skipped`, and restoring an item
that has no row fails with `NOT_FOUND`.

### Order

Every item has an `orderKey`, a string compared byte by byte. Keys are base-62 over
`0-9A-Za-z`, an alphabet already in byte order, so a plain string comparison agrees in DynamoDB,
OpenSearch and Python. A key never ends in `0`.

- An item added by hand takes a key after the last one. The service reads the highest key from the
  items index and adds a four-character random suffix, so two concurrent adds rarely collide. A
  bulk call gives its entries ascending keys in request order. The index lags the table by about a
  second, so two calls inside that window can start from the same maximum.
- An item added by a rule takes a time-ordered key: the prefix `g`, the milliseconds since the epoch
  in seven base-62 digits, and a random suffix. Rule items therefore list in the order they were
  added, after the items that people placed first. The saved-match consumer cannot read the index
  and so cannot append after the maximum.
- `PATCH /collections/{id}/items/{refKey}` with `after` and `before` (ref keys of the neighbours,
  at least one) writes one new key between them. Giving only `after` moves the item to the end and
  only `before` to the start. Nothing else is renumbered, so two people reordering at once cannot
  collide. The neighbours must be present (`NEIGHBOUR_NOT_FOUND`) and must still be in that order
  (`ORDER_CONFLICT`).
- The same route with `ref` replaces a segment's range. The new reference must be a segment of the
  same asset. The service adds the new row with the old row's key and then removes the old one by
  hand. If the second step fails both rows exist and the caller retries, so the segment is never
  lost. A body cannot carry a position and a `ref` together.

A key grows only when items are repeatedly inserted between the same two neighbours. When a
reorder would write a key of more than 128 characters, the service first rebalances the
collection: it reads every row of the collection, removed and excluded rows included, sorts them
by key and writes consecutive short keys, each write bumping `itemVersion`. It then places the
item between its neighbours' new keys. The pass is synchronous and covers at most 5,000 rows. A
larger collection keeps the long key, which still sorts correctly. A write that fails raises, and
the next reorder that finds a long key rebalances again.

### Listing items

`GET /collections/{id}/items` needs `viewer` and reads the items index, ordered by `orderKey` and
then by `refKey`, with `search_after` paging. `limit` defaults to 50 and is at most 200. `cursor`
is opaque and tied to the tenant, the collection and the excluded flag, so a token from another
list fails with `INVALID_PAGE_TOKEN`. Each entry holds `collectionId`, `kind`, `refKey`, `refId`,
`ref`, `orderKey`, `excluded`, `itemVersion`, and `inclusions` as `{manual, ruleIds}`. The `ref` of a
segment comes from the item row, because the index does not store the range.

Nothing reads the table in a scan. A row that exists in the table and is not yet in the index
appears within the indexer lag of about a second.

### Finding the collections of an item

`GET /collections/by-item?kind=asset&id={assetId}` (or `kind=entity`) lists the collections that
hold an item. The `by-ref` index names the candidates, up to 1,000 index rows. The service keeps
the collections the caller can read in which the item is present, ordered by name, at most 100.
For an asset it counts the asset itself and every segment of it, and each entry lists the matching
`refKeys`. The response carries `truncated` when more collections qualify or the scan stopped
early. Each entry holds `collectionId`, `name`, `parentId`, `typeId` and `myPermission` with the
level.

### Events and the cover

A change of presence is published as `CollectionItemAdded` or `CollectionItemRemoved` by the
[relay](events.md). An exclusion publishes `CollectionItemRemoved` and a restore publishes
`CollectionItemAdded`. A write that does not change presence publishes nothing. A trashed asset
changes nothing here: only a permanent deletion removes its items, as [lifecycle](lifecycle.md)
describes. After a write the service refreshes the [automatic cover](cover-art.md) when the first
four items may have changed.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `GET /collections/{id}/items` | `collections.items:list` | `viewer` |
| `GET /collections/{id}/items/excluded` | `collections.items:list` | `viewer` |
| `POST /collections/{id}/items` | `collections.items:add` | `contributor` |
| `POST /collections/{id}/items/remove` | `collections.items:remove` | `contributor` |
| `PATCH /collections/{id}/items/{refKey}` | `collections.items:add` | `contributor` |
| `POST /collections/{id}/items/{refKey}/restore` | `collections.items:add` | `contributor` |
| `GET /collections/by-item` | `collections:list` | Readable collections only |

The routes are in [API](api.md) and the events in [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist, is deleted, or the caller cannot read it. |
| `FORBIDDEN` | 403 | The caller can read the collection and holds less than `contributor`. |
| `BATCH_SIZE_EXCEEDED` | 400 | More than 250 entries. |
| `VALIDATION_ERROR` | 400 | No entries, a malformed key, a body with neither position nor `ref`, or a `kind` other than `asset` or `entity` in a lookup. |
| `NOT_FOUND` | 404 | The item has no row, or is not present when a move or replace needs it. |
| `NEIGHBOUR_NOT_FOUND` | 400 | A neighbour of a move is not a present item. |
| `ORDER_CONFLICT` | 409 | The two neighbours are not in the order the move needs. |
| `INVALID_PAGE_TOKEN` | 400 | The cursor is malformed or belongs to another list. |

A failed entry of a bulk call carries one of `INVALID_REF`, `INVALID_REF_KEY`,
`REF_NOT_FOUND`, `REF_CHECK_UNAVAILABLE`,
`ITEM_KIND_NOT_ALLOWED`, `MEDIA_TYPE_NOT_ALLOWED`, `ASSET_NOT_RESOLVED`, `DUPLICATE_ASSET` or
`ITEM_WRITE_CONFLICT` in its `error` object, and the call still answers 200. An asset or entity id
is 1 to 128 letters, digits, `:`, `_`, `.` or `-`; a ref key is at most 512 characters. A reference
that breaks this, or any other rule of the reference, fails alone with `INVALID_REF` and a one-line
message that names the field and carries no validator text.

A manual add confirms that each asset or entity exists in the caller's tenant before it writes
anything. Assets (a segment through its asset) go to `POST /assets/resolve`, 100 per call, and
entities to `POST /entities/batch-get`, 100 per call; the calls run at the same time, so 250 items
take 3 asset calls. The media types read on the way serve the type's media-type rule, so one
resolve covers both checks. A reference that is `not_found` is not stored and fails alone with
`REF_NOT_FOUND`; an id of another tenant gets the same answer as one that never existed. When the
owning service cannot answer, only the references it owns fail, with the retryable
`REF_CHECK_UNAVAILABLE`, and nothing is stored unverified. A reference that is already a row of the
collection is not asked about again, so a repeat is still a skip. Rule-driven adds do not make the
check: Search matched a real document.

## Limits

| Limit | Value |
|---|---|
| Entries per add or remove call | 250 |
| Rows written at once by one call | 10 |
| Attempts per row on a conflict | 10 |
| Items per list page | 50 by default, 200 at most |
| Collections returned by a lookup by item | 100 |
| Index rows a lookup by item reads | 1,000 |

## Related

- [Overview](overview.md)
- [Rules](rules.md)
- [Types](types.md)
- [Lifecycle](lifecycle.md)
- [Cover art](cover-art.md)
- [Events](events.md)
