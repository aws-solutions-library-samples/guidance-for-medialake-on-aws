---
type: Domain Topic
title: Assets ingest and registration
description: How an object becomes an asset, how a repeat or a duplicate is decided, and how
  storage roots bound what a registration may name.
status: draft
owners:
- media-platform
sources:
- id: assets-create-route
  title: backend/src/assets/api/routes/create_asset.py
  resource: ../../../backend/src/assets/api/routes/create_asset.py
- id: assets-registration
  title: backend/src/assets/domain/registration.py
  resource: ../../../backend/src/assets/domain/registration.py
- id: assets-register-request
  title: backend/src/assets/domain/register_request.py
  resource: ../../../backend/src/assets/domain/register_request.py
- id: assets-storage-roots
  title: backend/src/assets/domain/storage_roots.py
  resource: ../../../backend/src/assets/domain/storage_roots.py
- id: assets-root-directory
  title: backend/src/assets/infra/root_directory.py
  resource: ../../../backend/src/assets/infra/root_directory.py
- id: assets-duplicate-resolution
  title: backend/src/assets/domain/duplicate_resolution.py
  resource: ../../../backend/src/assets/domain/duplicate_resolution.py
- id: assets-project-storage-roots
  title: backend/src/assets/workers/project_storage_roots
  resource: ../../../backend/src/assets/workers/project_storage_roots
- id: assets-reconcile-storage-roots
  title: backend/src/assets/workers/reconcile_storage_roots
  resource: ../../../backend/src/assets/workers/reconcile_storage_roots
---

# Assets ingest and registration

## Overview

Every intake path (connectors, uploads, imports and pipelines) registers an object through one
route, `POST /assets`. The service decides what the registration means from the object's
location, checksum, size, object version and annotations: a new asset, a new version of an
existing representation, a repeat of something already known, or a duplicate of another asset's
content. Locations are always named relative to a **storage root**, so a registration cannot
name storage its tenant or connector does not own.

## Rules and behaviour

### Storage roots

A storage root is the assets service's copy of one connector's storage: the provider, bucket,
Region, prefix and the bucket's owning account, the connector's configuration revision, its
ingest state (`enabled`, `paused` or `deleted`) and its read state.

- **Projection.** The `project_storage_roots` worker applies the connector lifecycle events
  (`ConnectorCreated`, `ConnectorUpdated`, `ConnectorEnabled`, `ConnectorDisabled`,
  `ConnectorDeleted`). An event changes a root only when its configuration revision is newer
  than the stored one, and the write is conditioned on that revision, so a redelivered or
  reordered event cannot move a root backwards.
- **The locator is fixed.** An event that names different storage for an existing root is
  logged and ignored; the original locator stays.
- **Deletion.** A deleted connector leaves a readable root marked deleted. It is never revived.
- **No stored bytes, no root.** A connector that stores no bytes of its own has no root.
- **Repair.** When a route names a connector root that the projection does not have, the
  service asks the connectors service for that connector's root, stores it and answers with it.
  An unknown identifier is not asked about again for 60 seconds, and an unreachable connectors
  service fails the request. The `reconcile_storage_roots` worker also applies every tenant's
  roots from the connectors service once a day.
- **Managed roots.** Three roots belong to platform buckets that have no connector:
  `managed:derived`, `managed:uploads` and `managed:pipeline-data` (the runtime-data bucket). They are built from the
  deployment's bucket names, not stored, and each tenant may only use its own part of them.
  `managed:uploads` is for catalogue-only records such as onboarding sample data; a file that
  lands in the uploads bucket is registered once by the connector that watches it, under that
  connector's own root.
- **Source roots.** A lifecycle event that carries `source_storage` (`{provider, bucket?,
  account?}`: the system, bucket or container and account a copying connector reads from)
  also makes a second root, `source:{connectorId}`, with the provider from the event. It
  follows the connector's tenant, name and deleted state, but its ingest state is never
  `enabled`, so nothing registers through it, and no location in it resolves for bytes: a
  request naming it is refused with `422 ROOT_NOT_READABLE`, and no storage adapter serves it.
  It exists so the asset's [Original location](data-model.md#original-location) names a root.
  An event may carry `source_storage` without `storage`; it then makes only the source root.
  A connector id that starts with `source:` is refused, like the `managed:` ids. A repair for
  `source:{connectorId}` reads that connector's snapshot.

### Naming a location

A location in a request is `{rootId, key, versionId?, storageClass?}`. `uri`, `provider` and
`origin` are not accepted. The key is the full provider key, kept byte for byte, at most 1,024
bytes.

Before it reads or writes anything, the route resolves every location against the tenant's
roots:

| Condition | Response |
|---|---|
| The tenant has no root with that identifier. | `422 ROOT_NOT_FOUND` |
| The root's read access was revoked. | `422 ROOT_NOT_READABLE` |
| The key is outside the root's prefix, or outside the tenant's part of a shared root. | `422 LOCATION_OUTSIDE_ROOT` |

The service then derives the provider, the canonical URI and the delivery origin from the root.
`GET /assets/by-location` takes `rootId` and `key` and applies the same checks, so a lookup
cannot probe another tenant's or connector's objects.

### Connector intake

A registration that names a `connectorId` must name that connector's root and a key under its
prefix. A *new* location also needs the root to accept intake:

| Root state | Response to a new location |
|---|---|
| `enabled` | Accepted. |
| `paused`, or not projected yet | `409 ROOT_NOT_ACCEPTING` with `Retry-After: 30`. |
| `deleted` | `410 ROOT_DELETED`. |

Registering an existing location again (for example, to attach a checksum computed later) is not
intake, and is accepted in any root state.

### Source facts

A connector can copy a file out of another system (a file-sharing service, a drive) into a bucket
that an S3 connector watches. The S3 connector registers the asset, so the copying connector does
not own it. The two are tied together by the **source copy tags**
(`contracts/source-copy-tags`, `shared_utilities.source_copy_tags`).

- **Registration.** When a connector worker registers an object whose `objectTags` carry the four
  required copy tags (`medialake-copy-source-system`, `-connector-id`, `-file-id`, `-version-id`),
  the asset records `source_facts.system`, `connector_id`, `file_id` and `version_id`. Tags sent
  by anyone but a connector worker are ignored. Tags count only when the connector they name is
  the registering worker's own connector (its `callerConnectorId` from the authorizer, which the
  caller cannot set): a connector that copies into its landing bucket registers its own copies.
  Tags naming any other connector are ignored and the asset is registered without source facts;
  nothing else is looked up. A later `new_version` of the same file moves
  `version_id`; it never changes the connector or file.
- **`PUT /assets/<asset_id>/source-facts`.** The connector recorded as the asset's source reports
  the file's name, display path, owner, created and modified times, description, and whether the
  source removed or restored it. The caller needs the `assets.source-facts:write` capability
  (held by the connector-worker identity) and its connector must equal the recorded one;
  otherwise the route answers 403 and writes nothing. Fields that are not sent stay as stored.
- **Effects, applied by the Assets service.** `followName: true` makes the source name the
  asset's title through the rename command. `removedAtSource: true` marks the asset removed, and
  with `onRemoved: trash` (default `keep`) trashes it with the cause `source_removed`.
  `removedAtSource: false` clears the mark and restores the asset only if it is trashed with that
  cause.
- **Where the file is.** `location: {key, versionId?, state}` (`key` 1 to 1,024 bytes, kept byte
  for byte; `state` `available` or `deleted`) writes or updates the asset's
  [Original location](data-model.md#original-location) on its `source/original` component, under
  the caller's source root `source:{callerConnectorId}`, in the same transaction as the facts.
  The same connector rule gates it: another connector's worker gets 403 and nothing is written.
  `removedAtSource: true` makes the Original `deleted`, and a restore at the source makes it
  `available` again; a new `versionId` moves its `objectVersionId`. The copy's own location never
  changes. A report whose source root is not projected yet answers `409 SOURCE_ROOT_NOT_FOUND`,
  and one for an asset without a source component `409 SOURCE_COMPONENT_NOT_FOUND`; both change
  nothing and can be sent again.
- **Idempotent and ordered.** A repeat changes nothing. A report whose `sequence` (or, when
  neither side has one, the source's modified time) is older than the stored one is refused with
  `409 SOURCE_FACTS_STALE`; an equal one is accepted. A `fileId` that differs from the recorded
  one is refused with `409 SOURCE_FACTS_IDENTITY_MISMATCH`. The lifecycle effects run before the
  facts are written, so a report that fails half way is sent again and completes.
- **Reads and search.** The asset read returns `sourceFacts`. The search document carries `source`
  (for display, without the connector id), the keyword `source_system` and the boolean
  `removed_at_source`.
- **Events.** None are new. The effects publish `AssetMovedToTrash`, `AssetRestoredFromTrash` and
  `AssetUpdated`; a change to the facts publishes `AssetUpdated` with `updatedFields:
  ["source_facts"]`, which reindexes the asset.

### Registration decisions

| Decision | When | Effect |
|---|---|---|
| `new_asset` | The location and content are unknown. | Creates the asset, its `source/original` representation, a location pointer and a checksum claim. |
| `no_op` | The same object version is already registered. | Nothing is written. |
| `touched` | A known key with identical bytes, as a new object version or an overwrite in an unversioned bucket. | The location points at the newest object version and its last-seen time moves. No version, no event, no pipeline. |
| `new_version` | A known key with new bytes. | A new representation version. See [versions](versions.md). |
| `late_version` | A known key whose object is older than the current version. | Recorded as history behind the current version. Never current, no pipeline. |
| `version_of` | A new location whose annotation names another asset's representation. | Becomes that representation's next version. |
| `link_as_version` | A known location, already its own asset, whose annotation names another asset. | The asset is moved into the other as its next version and then deleted. See [versions](versions.md). |
| `reconcile` | A new location whose object tags name a representation that was registered before its bytes landed (`medialake-representation-id`), or name only an asset (`medialake-asset-id`). | Attaches the location to that representation, or adds a new representation to that asset. |
| `derivative` | A new location whose object tags name the representation it was derived from (`medialake-derived-from`). | Registers a derived representation on that asset. |
| `upload_finalized` | A completion registration of a location that is still `receiving` (see [uploads in progress](#uploads-in-progress)). | Writes the size, checksum, storage class and object version, and makes the location `available`. |
| `hash_pending` | A new object version without a CRC64NVME checksum, the same size as the bytes it replaces, and nothing else that shows whether the bytes changed. | Nothing is written. The intake adapter computes the checksum and registers again. |

Without a CRC64NVME checksum, a known key is decided by size, then by the ETag and the other
checksums S3 holds for the object. When the adapter cannot compute a checksum at all
(`checksumUnavailable`), a versioned overwrite is treated as a new version and an unversioned one
as a no-op.

A registration that carries `history[]` (older versions of the object, oldest first) imports
them as history versions when it creates the asset.

When a registration adds a new representation to an existing asset (through
`POST /assets/{assetId}/representations`, or the `reconcile` and `derivative` decisions) and then
fails, it deletes the rows it wrote for that representation before it returns the error, so a
retry starts clean. The delete is best effort: if it fails, the original error is still returned.
A `new_asset` registration, and a failure while re-registering an existing representation,
delete nothing.

### Uploads in progress

A connector that ingests from the first part of a multipart upload registers the asset before its
object exists, with `uploadId` and `uploadStatus: "in_progress"`. The S3 connector does this for
a connector created with `partIngest`.

- The location is written with storage status `receiving` and records the upload id. The asset's
  effective storage status is `receiving` too. A `receiving` location cannot be fetched.
- The registration starts no pipelines, whatever `suppressTriggers` says, because the object
  cannot be read yet. No `assets:suppress_triggers` permission is needed for it.
- An in-progress registration of a location that is already known is a `no_op`: it is the same
  upload announced again, or a new upload over an object whose current bytes stay authoritative.
- The registration that arrives when the upload completes is decided `upload_finalized`. One
  transaction writes the component's size and checksum, the representation's size, and the
  location's checksum, storage class and object version, and moves the location from `receiving`
  to `available`. A completion that loses a race with another is a `no_op`. Duplicate detection
  does not run at this point, because the asset already exists. A completion without a checksum
  finalizes on size, and the checksum attaches later.

### Duplicates

When a new object's checksum matches content another asset already holds, the service picks a
**canonical** asset and a **scope**. A match on the same connector is preferred; the canonical is
the oldest matching asset. The registration's dedup strategy then applies:

| Strategy | Effect | Response decision |
|---|---|---|
| `prevent` | Nothing is registered. | `duplicate_prevented` |
| `merge` | The object becomes another location of the canonical asset's component. | `duplicate_merged` |
| `link_auto_accept` | A new asset is created with a `DUPLICATE_OF` relationship to the canonical. | `duplicate_linked` |
| `link_and_review` | The registration is held for a person to resolve. No asset is created. | `no_op` with `pendingReview: true` |
| `independent_copy` | A new, unrelated asset is created. | `independent` |

`dedupConfig {sameConnector, crossConnector}` sets one strategy per scope; `dedupStrategy`
sets one for both. An absent or unknown strategy is `link_and_review`. A `merge` across connectors
is always replaced by `link_and_review`.

A held registration is stored in the `duplicate-review` table with a frozen copy of the request
and its dedup context, and `DuplicateReviewRequired` is published. It is not an asset and is not
visible anywhere else. A person resolves it with
`POST /assets/duplicate-review/{candidateId}/resolve` and one of four actions:

| Action | Effect |
|---|---|
| `confirm_link` | Creates the asset with a `DUPLICATE_OF` relationship to the canonical. |
| `keep_independent` | Creates the asset with no relationship. |
| `within_connector_merge` | Adds the object as another location of the canonical. Not available across connectors. |
| `discard` | Creates nothing and releases the location and checksum claims, so a later ingest is not suppressed. |

### Pipeline triggers

A registration with `suppressTriggers: true` marks every event it publishes, and the pipelines
trigger starts no execution for them. Setting it requires the `assets:suppress_triggers`
permission.

### Provenance declarations

`PUT /assets/provenance-declarations` lets an allow-listed service declare the provenance of an
object before it is registered, so the registration records it. It needs
`assets:declare_provenance`, and only `models-api` may declare, for origin `model`.

Registration (`POST /assets`) needs `assets:create`.

### Storage facts

A connector records what happened to a location's bytes with
`PATCH /assets/{assetId}/locations/{locationId}` (`assets:update`). The `change` field selects
the update:

| `change` | Records |
|---|---|
| `storage-class` | `storageClass`, with optional `accessTier` (Intelligent-Tiering) and `tierTag` (the tier tag the connector wrote for a pending colder move). Leaving Intelligent-Tiering clears the access tier. A class change that sends neither `tierTag` nor `accessTier` clears the tag. |
| `storage-status` | `status`, with optional `objectVersionId`, `canRestore` and `restoreExpiry` (on `restore_completed`). |
| `mark-deleted` | The bytes are gone. |
| `version-removed` | One object version was removed from storage. |

An optional `sequencer` lets the service drop an event that arrives out of order. After every
update except `version-removed` and a dropped event, the representation's and the asset's
effective storage class and status are recomputed and `EffectiveStorageClassChanged` is
published, whether or not the values changed. The update also completes or
continues a placement or retrieval request; see [storage tiering](storage.md). The route is
allowed on archived and trashed assets; see [lifecycle](lifecycle.md).

## Interfaces

| Route | Purpose |
|---|---|
| `POST /assets` | Register an object. |
| `GET /assets/by-location` | Find the asset that holds a root and key. |
| `GET /assets/by-checksum` | Find the assets that hold given content. |
| `GET /assets/duplicate-review` | List held registrations. |
| `GET /assets/duplicate-review/{candidateId}` | Read one held registration. |
| `POST /assets/duplicate-review/{candidateId}/resolve` | Resolve a held registration. |
| `PUT /assets/provenance-declarations` | Declare an object's provenance before it is registered. |
| `PATCH /assets/{assetId}/locations/{locationId}` | Record a location's storage facts. |

Events: `AssetCreated`, `RepresentationRegistered`, `ComponentLocationAdded`, `ObjectIngested`,
`DuplicateReviewRequired` and `DuplicateReviewResolved`. See [events](events.md) and
[API](api.md).

## Errors

| Code | Condition |
|---|---|
| `ROOT_NOT_FOUND` | The location names a root the tenant does not have. |
| `ROOT_NOT_READABLE` | The root's read access was revoked. |
| `LOCATION_OUTSIDE_ROOT` | The key is outside the root's prefix or the tenant's part of it, or a connector registration names another connector's root. |
| `ROOT_NOT_ACCEPTING` | The root is paused or not projected yet. Retry after 30 seconds. |
| `ROOT_DELETED` | The connector was deleted. |
| `LINK_OUTSIDE_ROOT` | An object annotation names an asset whose files are in another storage root. |

## Limits

| Limit | Value |
|---|---|
| Location key | 1,024 bytes |
| `history[]` per registration | 1,000 versions |
| Other checksums per registration (`nativeChecksums`) | 16 |
| Object versions a location remembers | 100 |

## Related

- [Data model](data-model.md)
- [Versions](versions.md)
- [Storage tiering](storage.md)
- [Events](events.md)
- [Connectors](../connectors/overview.md)
