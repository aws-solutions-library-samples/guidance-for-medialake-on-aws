---
type: Domain Topic
title: Assets lifecycle
description: The four lifecycle states of an asset, the commands that move it between them, holds,
  purge, and which writes each state allows.
status: draft
owners:
- media-platform
sources:
- id: assets-lifecycle
  title: backend/src/assets/domain/lifecycle.py
  resource: ../../../backend/src/assets/domain/lifecycle.py
- id: assets-lifecycle-fence
  title: backend/src/assets/domain/lifecycle_fence.py
  resource: ../../../backend/src/assets/domain/lifecycle_fence.py
- id: assets-manage-lifecycle
  title: backend/src/assets/api/routes/manage_lifecycle.py
  resource: ../../../backend/src/assets/api/routes/manage_lifecycle.py
- id: assets-delete-asset
  title: backend/src/assets/api/routes/delete_asset.py
  resource: ../../../backend/src/assets/api/routes/delete_asset.py
- id: assets-update-asset
  title: backend/src/assets/api/routes/update_asset.py
  resource: ../../../backend/src/assets/api/routes/update_asset.py
- id: assets-trash-purge
  title: backend/src/assets/workers/trash_purge
  resource: ../../../backend/src/assets/workers/trash_purge
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Assets lifecycle

## Overview

An asset is always in exactly one lifecycle state, stored as `status` on the asset core. Commands
move it between states. Each command names the revision (`rev`) it read, so two people acting on
the same asset cannot overwrite each other. Named **holds** keep an asset from being purged. A
**fence** in front of the API refuses writes the current state does not allow.

## Rules and behaviour

- **States.**
  - `active`: editable; pipelines may start and write.
  - `archived`: read-only and hidden from default listing and search; the bytes stay readable.
  - `trashed`: read-only and shown in the trash view; purged after its retention ends unless held.
  - `purging`: terminal; only the purge worker writes.
- **Revision.** Every lifecycle command and core edit takes `expectedRev`, applies the change in
  one transaction conditioned on that revision, and increments it. A stale revision is refused.
- **Repeats.** A command that would not change anything (for example, archiving an archived
  asset) succeeds with `changed: false` and publishes nothing.
- **Restore.** Restoring a trashed asset returns it to the state it was trashed from.
- **Trash causes.** An asset is trashed by a person (`user`), because its source object was
  deleted (`source_deleted`), or because a delete marker was placed on its source object
  (`source_delete_marker`). A delete marker is reversible: it schedules no purge, and the asset is
  restored automatically if the marker is removed. A later trash by a person or a definitive
  source delete replaces it and schedules the purge.
  A trash caused by the system the bytes were copied from (`source_removed`, set by
  `PUT /assets/<asset_id>/source-facts` with `onRemoved: trash`) is reversible in the same way:
  no purge is scheduled, and a restore reported by the source restores the asset only if that is
  still the cause. A person's trash replaces it, and the source's restore then leaves it alone.
- **Holds.** A hold has a kind (`legal`, `compliance`, `investigation` or `retention`) and a
  reason. An asset carries at most 20 active holds. A held asset is never purged. Releasing the
  last hold re-arms the purge no sooner than 24 hours later. Each hold keeps its history.
- **Purge.** Trashing schedules `purge_after` 30 days ahead by default. The table's
  time-to-live (`purge_at`) is set only for a trashed asset with no holds and a scheduled
  `purge_after`, and every command recomputes it. When the time-to-live removes the core, the
  `trash_purge` worker deletes the rest of the asset's rows and publishes
  `AssetPermanentlyDeleted`. It acts only on a removal made by the time-to-live service of a core
  that was trashed with no holds.
- **Rename.** `PATCH /assets/{assetId}` changes only the title, with `expectedRev`. A connector's
  verification stamp (`lastVerifiedAt`) is recorded by a service caller and does not change
  `rev`.
- **Listing.** There is no route that lists assets. Assets are listed through the search
  service's `POST /search`, which hides `archived`, `trashed` and `purging` assets by default.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active : register
    active --> archived : archive
    archived --> active : unarchive
    active --> trashed : trash
    archived --> trashed : trash
    trashed --> active : restore (was active)
    trashed --> archived : restore (was archived)
    trashed --> purging : retention ends, no holds
    purging --> [*]
```

The diagram shows the four states and the command or event that moves an asset between them.

| Command | From | To | Permission |
|---|---|---|---|
| `POST /assets/{assetId}/archive` | `active` | `archived` | `assets:update` |
| `POST /assets/{assetId}/unarchive` | `archived` | `active` | `assets:update` |
| `POST /assets/{assetId}/trash` | `active`, `archived` | `trashed` | `assets:delete` |
| `POST /assets/{assetId}/restore` | `trashed` | previous state | `assets:delete` |
| `POST /assets/bulk/trash` | `active`, `archived` | `trashed` | `assets:delete` |
| `POST /assets/{assetId}/holds` | any except `purging` | unchanged | `assets:hold` |
| `POST /assets/{assetId}/holds/{holdId}/release` | any except `purging` | unchanged | `assets:hold` |

`GET /assets/{assetId}/holds` needs `assets:read`, and returns hold reasons and history only to a
caller who holds `assets:hold`. `GET /assets/{assetId}` returns `lifecycle`, `holds`,
`purgeEligible` and `rev`, and is not cached.

### Writes each state allows

| Writes | Allowed in |
|---|---|
| Edits: metadata, segments, representations, components, versions, editions, relationships, embedding sets, thumbnail crop, share links, base metadata, comments, reclassification, playback links | `active` |
| Storage facts: `PATCH /assets/{assetId}/locations/{locationId}` | `active`, `archived`, `trashed` |
| Erasure: `POST /assets/{assetId}/segments/redact` | `active`, `archived`, `trashed` |
| Storage placement and retrieval: `POST .../tier`, `POST .../representations/{repId}/tier`, `POST .../representations/{repId}/retrieve` | `active`, `archived`, `trashed` |
| Anything | not `purging` |

The fence runs before the route, so a refused write changes nothing. Storage facts and erasure
are allowed on archived and trashed assets because a connector must record that bytes moved or
vanished, and erasure obligations do not wait for a restore. Storage placement and retrieval are
allowed on archived, trashed and held assets because holds and trash govern deletion, not where
the bytes sit; see [storage tiering](storage.md).

### Removing a representation

`POST /assets/{assetId}/representations/{repId}/remove` takes `{expectedRev, reason?}` and needs
`assets.representations:remove`. The `pipeline-node` service ceiling holds it; there is no button in
the interface. Removal is final: it deletes the representation's catalog rows, moves the asset `rev`
and publishes `RepresentationRemoved`. The files are deleted shortly after, not in the same call.
The transaction that commits the remove also writes a removal record,
`REPREMOVED#<representation>#<rev>`, with the final file list: one record per committed remove,
keyed by the `rev` it committed, and never written over another. A rule puts the event on a queue
that the `trash_purge` worker reads. The worker takes the event's `rev` to find that record
(consistent read), deletes only the files it lists that the asset's remaining rows do not name, only
under `tenant/{t}/assets/{a}/`, then deletes the record. Nothing in the message chooses a file. A
message whose `rev` is missing or not a positive whole number goes to the dead-letter queue and
alarms; a well-formed `rev` with no record (a remove that never committed, or one already done)
means nothing to delete and no alarm. A message for a representation that exists again, or a record
prefix at or above the asset's `representations/` folder, goes to the dead-letter queue, which
alarms; its record stays. A refused delete is retried and keeps the record, so the redelivery
finishes it. A record whose message never runs stays, and its files are deleted when the asset is
purged. The record names every file even when the remove committed only on a retry after a revision
conflict: the first try keeps the list on the representation's row (`removal_managed_files`), which
the committing try deletes. The assets API itself cannot delete derived files: the derived bucket
exempts only the purge and erasure roles. Nothing restores it. The answer is `{assetId,
representationId, rev}`.

The route refuses, and changes nothing, when:

| Condition | Answer |
|---|---|
| The representation is `source/original` | `409 REPRESENTATION_NOT_REMOVABLE`, `details.reason: source_original` |
| A file of it sits in a connector's own storage | `409 REPRESENTATION_NOT_REMOVABLE`, `details.reason: connector_storage` |
| The asset is trashed, purging or archived | `409 REPRESENTATION_NOT_REMOVABLE`, `details.reason: asset_state` |
| The asset is under a hold | `409 INVALID_STATE`, `details.state: held` |
| `expectedRev` is stale | `409 REVISION_CONFLICT` (a missing one is `400`) |
| The asset or representation is unknown, belongs to another asset or is already removed | `404` |

### Bulk trash

`POST /assets/bulk/trash` takes `items: [{assetId, expectedRev}]`, at most 500. Items run eight
at a time within a 20-second budget. Items not started within the budget come back as
`notAttempted`, and the caller submits them again. One refused item does not stop the others.

## Interfaces

Events: `AssetStatusChanged`, `AssetMovedToTrash`, `AssetRestoredFromTrash`, `AssetHoldPlaced`,
`AssetHoldReleased` and `AssetUpdated` are recorded with the change and published through the
outbox. `AssetPermanentlyDeleted` is published directly by the purge worker and by link as
version. See [events](events.md).

## Errors

| Code | Condition |
|---|---|
| `REVISION_CONFLICT` (409) | `expectedRev` is not the asset's current revision. |
| `REPRESENTATION_NOT_REMOVABLE` (409) | A remove-representation request for `source/original`, a connector-storage file or an asset that is not active. `details.reason` names which. |
| `INVALID_STATE` (409) | The command or write is not allowed in the asset's state. `details.state` names the state. |
| `FORBIDDEN` (403) | The caller lacks the permission in the table above. |

## Limits

| Limit | Value |
|---|---|
| Active holds per asset | 20 |
| Default trash retention | 30 days |
| Purge delay after the last hold is released | 24 hours |
| Items per bulk trash | 500 |
| Bulk trash time budget | 20 seconds |

## Related

- [Data model](data-model.md)
- [Events](events.md)
