---
type: Domain Topic
title: Assets representation versions
description: How representation versions are created, ordered, retained and restored, and how a
  derivative records the source version it was made from.
status: draft
owners:
- media-platform
sources:
- id: assets-versions
  title: backend/src/assets/domain/versions.py
  resource: ../../../backend/src/assets/domain/versions.py
- id: assets-registration
  title: backend/src/assets/domain/registration.py
  resource: ../../../backend/src/assets/domain/registration.py
- id: assets-manage-versions
  title: backend/src/assets/api/routes/manage_versions.py
  resource: ../../../backend/src/assets/api/routes/manage_versions.py
- id: assets-link-service
  title: backend/src/assets/domain/link_service.py
  resource: ../../../backend/src/assets/domain/link_service.py
- id: assets-representation-service
  title: backend/src/assets/domain/representation_service.py
  resource: ../../../backend/src/assets/domain/representation_service.py
- id: assets-editions
  title: backend/src/assets/domain/edition_service.py
  resource: ../../../backend/src/assets/domain/edition_service.py
---

# Assets representation versions

## Overview

A representation's bytes change over time: a new upload to the same key, a re-render by a
pipeline, a restore of an earlier version. Each change is a **representation version**. Versions
follow the storage provider's own object versions, so an S3 object version and a representation
version correspond one to one. An **edition** pins a coherent set of versions across an asset's
representations.

## Rules and behaviour

### Identity and order

- A version is named by an opaque `versionId` and ordered by `orderKey`: the object's
  last-modified time (`objectModifiedAt`) plus a tiebreak. Without `objectModifiedAt`, the
  registration time orders it.
- Versions are labelled `v1`, `v2` and so on in that order. The label is for display only.
- A label is a position, so it changes whenever the set of version rows changes. The
  representation row keeps `versions_rev`, which moves in the same write as every version-row
  insert or delete and every supersede, and a `version_summary` (`rev`, `current_version_id`,
  `current_label`, `version_count`). The summary is recomputed after each of those writes and is
  stored only while the row still has that revision and current version.
- `GET /assets/{assetId}` returns `versionSummary` (`currentLabel`, `versionCount`) per
  representation while the stored summary matches both. Otherwise the read recomputes it from the
  version rows and stores it. Under `asAtEdition` it is `null` for a representation that the
  edition pins to a version other than its current one. Marking a version not restorable
  changes no label, so it does not move the revision.
- Every version, including the current one, is its own row, so one query returns them all in
  storage order. The representation names its `current_version_id`.
- The provider's object version is recorded as `objectVersionId` on locations, snapshots,
  requests and events.
- Each version keeps a snapshot of its component and location tree, so a consumer can resolve
  the exact bytes of an earlier version.

### Creating a version

A registration for a known key creates a version when the bytes changed (see
[ingest](ingest.md)). A registration under an existing representation identity with different
bytes also creates one. The new version:

- merges the request's technical metadata over the stored values, and takes the request's
  `derived_from` lineage, so it describes its own bytes;
- keeps the stored purposes, so a reclassification is not undone by the producer's next run;
- records the request's size on the component when the representation has exactly one component
  and that component reports no size of its own.

An event whose object is older than the current version is recorded as a history version
(`late_version`) and never becomes current. Re-registering identical bytes creates no version
(`touched`, or `RepresentationReaffirmed` for a producer that registers again).

### Retention

After a new version, a source representation keeps at most a set number of versions by
`orderKey`, the current one included. The current version is never pruned, and `0` keeps every
version. Derived representations follow their source version.

The limit comes from the connector's own `versionRetention` when it sets one, and otherwise from
the deployment's `asset_versions` configuration:

| Mode | Versions kept |
|---|---|
| `fixed` (the default) | `default_max_versions`, 10 by default. |
| `match_s3` | Follows the bucket: 1 for an unversioned bucket; N + 1 for a lifecycle rule with `NewerNoncurrentVersions = N`; `match_s3_fallback_max_versions` (10 by default) for a rule that sets only days, and a version is also dropped when S3 expires it. |

Media Lake never deletes a customer's S3 objects or object versions.

Pruning removes catalog rows only, and with them the derivative slots of the pruned versions.
The Derived-bucket objects that only pruned versions referenced are then deleted.
`RepresentationVersionPruned` is published. Removing a noncurrent object version from storage
marks that version not restorable.

### Restore

`POST /assets/{assetId}/representations/{repId}/versions/{versionId}/restore` asks the connector
that owns the storage to copy that object version back over the key. The copy is a new object
version, so it registers through the normal path as the newest version, marked `restoredFrom`.
The route answers `202` once the copy is requested. A failed copy is reported by the connector as
`AssetVersionRestoreFailed`, which the `handle_version_restore_failed` worker records.

S3 cannot copy from an object version in an offline class. A restore of an offline version is
refused with `VERSION_ARCHIVED` and the version's storage class, tier and readability; the
representation must be retrieved first (see [storage tiering](storage.md)). The live Location is
consulted when it still holds that object version, and otherwise the version's snapshot.

One restore may be in flight per representation; a repeat is answered from the request already
made.

### Derivative slots

A derivative registered with `derivedFrom {representationId, versionId}` records a slot for that
source version. A render for an older source version than the live derivative's is kept in its
slot and reported as overtaken, and the live derivative is not changed. Resolving with
`constraints.sourcePin {representationId, versionId}` answers from the slot. The version listing
groups each version's derivatives under it.

### Link as version

`POST /assets/{assetId}/link-as-version` with `{targetAssetId, representationId?}` moves this
asset's single source file into the target's representation as its next version. It supersedes
the target's live location, re-points derivatives, and permanently deletes this asset.
`representationId` defaults to the target's one source representation. Both assets must be
`active`, and this asset must have no holds, because linking deletes it. The route needs
`assets:update`, and the handler also requires `assets:delete`. `RepresentationSuperseded` and
`AssetPermanentlyDeleted` (with `purge_type: merged` and `merged_into`) are published.

### Editions

`POST /assets/{assetId}/editions` with `{label?, representationVersions: {representationId:
versionId}}` cuts a numbered edition: a manifest that pins those versions, with no bytes of its
own. An edition is immutable. `GET /assets/{assetId}?asAtEdition={n}` returns the asset tree with
each representation shown at the version the edition pins.

## Interfaces

| Route | Purpose |
|---|---|
| `GET /assets/{assetId}/representations/{repId}/versions` | List a representation's versions with labels, restorability and derivatives. |
| `GET /assets/{assetId}/representations/{repId}/versions/{versionId}` | Read one version. |
| `POST /assets/{assetId}/representations/{repId}/versions/{versionId}/restore` | Restore a version by copy. |
| `POST /assets/{assetId}/link-as-version` | Make this asset the next version of another. |
| `GET /assets/{assetId}/editions` and `GET /assets/{assetId}/editions/{n}` | List and read editions. |
| `POST /assets/{assetId}/editions` | Cut an edition. |

Events: `RepresentationRegistered`, `RepresentationSuperseded`, `RepresentationReaffirmed`,
`RepresentationVersionPruned`, `AssetEditionCreated` and `AssetVersionRestoreFailed` (consumed).

## Errors

| Code | Condition |
|---|---|
| `CONFLICT` (409) | The version's bytes are not available in storage. |
| `RESTORE_ALREADY_CURRENT` | The version's bytes are the current version's. Nothing to restore. |
| `RESTORE_IN_PROGRESS` | Another restore of this representation is in flight. |
| `VERSION_ARCHIVED` (409) | The version's object version is offline. Retrieve the representation first. |
| `400` | The version is in a managed root, which is not restored by copy. |
| `422` with the connector's code | The connector refused the copy, for example because it is read-only. |
| `INVALID_STATE` | Link as version: an asset is not active, or the source has a hold. |

## Limits

| Limit | Value |
|---|---|
| Default versions kept per source representation | 10 (`asset_versions.default_max_versions`, at most 1,000) |
| Restores in flight per representation | 1 |

## Related

- [Ingest](ingest.md)
- [Data model](data-model.md)
- [Delivery](delivery.md)
- [Storage tiering](storage.md)
