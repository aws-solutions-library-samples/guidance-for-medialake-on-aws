---
type: Domain Topic
title: Assets storage tiering
description: How the Assets service classifies where a file's bytes sit, moves them to another
  storage class, retrieves offline bytes, and reports completion.
status: draft
owners:
- media-platform
sources:
- id: assets-storage-tier
  title: backend/src/assets/domain/storage_tier.py
  resource: ../../../backend/src/assets/domain/storage_tier.py
- id: assets-tiering-service
  title: backend/src/assets/domain/tiering_service.py
  resource: ../../../backend/src/assets/domain/tiering_service.py
- id: assets-placement-requests
  title: backend/src/assets/domain/placement_requests.py
  resource: ../../../backend/src/assets/domain/placement_requests.py
- id: assets-tiering-followups
  title: backend/src/assets/domain/tiering_followups.py
  resource: ../../../backend/src/assets/domain/tiering_followups.py
- id: assets-tier-bulk
  title: backend/src/assets/domain/tier_bulk.py
  resource: ../../../backend/src/assets/domain/tier_bulk.py
- id: assets-tier-sweep
  title: backend/src/assets/domain/tier_sweep.py
  resource: ../../../backend/src/assets/domain/tier_sweep.py
- id: assets-storage-tiering-routes
  title: backend/src/assets/api/routes/storage_tiering.py
  resource: ../../../backend/src/assets/api/routes/storage_tiering.py
- id: assets-tiering-executor
  title: backend/src/assets/infra/tiering_executor.py
  resource: ../../../backend/src/assets/infra/tiering_executor.py
- id: assets-tier-commands
  title: backend/src/assets/infra/tier_commands.py
  resource: ../../../backend/src/assets/infra/tier_commands.py
- id: assets-storage-tier-sweep
  title: backend/src/assets/workers/storage_tier_sweep/handler.py
  resource: ../../../backend/src/assets/workers/storage_tier_sweep/handler.py
- id: assets-tier-bulk-worker
  title: backend/src/assets/workers/tier_bulk/handler.py
  resource: ../../../backend/src/assets/workers/tier_bulk/handler.py
- id: assets-update-location
  title: backend/src/assets/api/routes/update_location.py
  resource: ../../../backend/src/assets/api/routes/update_location.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Assets storage tiering

## Overview

Every file an asset references sits in an S3 storage class. The Assets service reads that class
as a **storage tier** (`online`, `nearline` or `offline`) and as a **readability**: whether the
bytes can be read now. One classification, in `domain/storage_tier.py`, answers both questions
for every reader: resolve, downloads, the storage read model and the search document. A file
that is offline is therefore offline everywhere.

A user, an assistant or a pipeline step can ask for a representation's bytes to move to another
class (a **placement request**) or for offline bytes to be readable for a number of days (a
**retrieval**). The Assets service decides each request and records it, but it holds no write
permission on connector buckets. Every change to bytes is a command to the owning connector's
Worker, sent through `POST /connectors/{connectorId}/tier-object`. Completion is derived from
the representation's Locations. The Worker's Location updates are the normal signal, and the
storage-tier sweep records the same facts from the object's head when an event never arrives.

## Rules and behaviour

### Storage tier and readability

| Storage class | Storage tier |
|---|---|
| `STANDARD`, `INTELLIGENT_TIERING` | `online` |
| `STANDARD_IA`, `ONEZONE_IA`, `GLACIER_IR` | `nearline` |
| `GLACIER`, `DEEP_ARCHIVE` | `offline` |

- An `INTELLIGENT_TIERING` object whose access tier is `ARCHIVE_ACCESS` or
  `DEEP_ARCHIVE_ACCESS` is `offline`. A class the module does not know is `online`.
- `GLACIER_IR` bytes are readable with a plain read. S3 refuses a retrieval of them.
- Readability is `readable`, `offline`, `retrieving` or `retrieved`. It is derived from the
  Location's class, storage status, access tier and restore expiry.
- A restore status on an online class is believed over the class, because the class may be
  stale. A `restore_completed` Location past its expiry is offline again.
- When a Location moves to a new object version, a `restore_*` status recorded for the previous
  version is reset to `available`. S3 keeps a retrieved copy per object version.
- The storage tier is never stored on the asset. The asset search document carries
  `storage_tier`, the coldest tier of any current Location, which the seeded search profile
  exposes as the `asset.storageTier` facet.

### Connector settings

Each storage root carries the connector's tiering settings: whether Media Lake may move bytes
colder, and the class each tier names. The defaults are `STANDARD` for `online`, `GLACIER_IR`
for `nearline` and `DEEP_ARCHIVE` for `offline`. Moving colder is refused until the connector
opts in. The connector's settings and its lifecycle rules are described in
[Connectors](../connectors/overview.md).

### Storage read model

`GET /assets/{assetId}/storage` returns, per representation: the purposes, storage class,
access tier, storage tier, readability, restore expiry, the request in flight, the retrieval
options with the waits AWS documents, and each Location with its class, status and tier tag.
For the asset it returns the coldest storage tier, and the connector, tier mapping and write
permission of the root that holds the asset's first Location. That root can be a managed root
for derived copies. Placement resolves a tier name against the source representation's root.

| Class | Retrieval speeds | Documented wait |
|---|---|---|
| `GLACIER` and Intelligent-Tiering `ARCHIVE_ACCESS` | `Expedited`, `Standard`, `Bulk` | 1–5 minutes, 3–5 hours, 5–12 hours |
| `DEEP_ARCHIVE` and Intelligent-Tiering `DEEP_ARCHIVE_ACCESS` | `Standard`, `Bulk` | 1–12 hours, 1–48 hours |

### Requests

A representation has at most one placement request or retrieval in flight. It is one row,
`REP#{repId}#TIER`, claimed with a conditional write.

- The stored status is `requested`, `failed` or `expired`.
- `completed` is derived when the row is read. A placement is complete when every current
  Location reports the target class. A retrieval is complete when a Location reads as retrieved
  and unexpired. Once a completion is recorded on the row it stays `completed`, even if the bytes
  move again later.
- `stalled` is derived for a `requested` row older than 72 hours. A stalled row does not hold the
  representation, so a new request can be made.
- `superseded` is derived for a placement whose bytes moved to a class that is neither its source
  nor its target, for example by another tool. A superseded row does not hold the representation
  either.
- A retrieval that repeats the one in flight is answered from that row with `duplicate: true`. A
  placement to the same target as the one in flight is reported as `queued` with the existing
  request, and nothing is sent again. A different request is refused with `TIER_CHANGE_CONFLICT`.
- When the connector refuses a command, the row is marked `failed` with the connector's code, so
  no request is left in progress.
- Open rows are listed on the `GSI1` partition `TIERREQ#OPEN`, which the sweep reads.

### Placement

`POST /assets/{assetId}/tier` moves the asset's source representations, or every representation
with `includeDerived`. `POST /assets/{assetId}/representations/{repId}/tier` moves one. The body
names exactly one of `tier` (resolved through the connector's tier mapping) or `storageClass`.

Each representation is decided on its own storage root, in this order:

1. Every current Location is already in the target class: `already_in_class`.
2. A refusal, which becomes the item's `reason`: a managed root (`MANAGED_ROOT_NOT_TIERABLE`), an
   unknown root (`ROOT_NOT_FOUND`), a `read_only` connector (`CONNECTOR_READ_ONLY`), a colder
   move on a connector that has not opted in (`TIERING_NOT_ENABLED`), or a retrieval, a download
   restore, a version restore or a different placement in progress (`TIER_CHANGE_CONFLICT`).
3. Otherwise `queued`, with cost warnings that never refuse: `MINIMUM_STORAGE_DURATION` (30 days
   for the IA classes, 90 for `GLACIER_IR` and `GLACIER`, 180 for `DEEP_ARCHIVE`) and
   `SMALL_OBJECT` (a file under 128 KiB in a class that bills it as 128 KiB).

With `dryRun` the decisions are returned with `200` and nothing is sent. Otherwise each `queued`
item claims its row and sends the connector `set_tier` for a colder class or `copy_class` for a
warmer one, and the route answers `202`. A colder move tags the object for the connector's
lifecycle rule, so it lands when S3 applies the rule. A warmer move from an offline class needs
no separate retrieval: the connector Worker starts a `Standard` one-day restore itself, and the
Assets API sends `copy_class` again when that restore completes.

### Retrieval

`POST /assets/{assetId}/representations/{repId}/retrieve` makes offline bytes readable.

- `retrievalTier` defaults to `Standard` and must be a speed S3 offers for the class.
- `days` defaults to 7 and may be 1 to 30. A value from 31 to 365 is refused with
  `INVALID_RETRIEVAL_DAYS`, and a value outside 1 to 365 fails request validation. `days` is
  refused for an Intelligent-Tiering archive tier, where S3 returns the object to the frequent
  tier for good.
- Readable bytes answer `200` with `already_readable`. Otherwise the row is claimed, the
  connector is sent `restore_archived`, `ArchiveRetrievalStarted` is published and the route
  answers `202`.
- A retrieval writes no bytes, so it is allowed on a `read_only` connector.
- For a user (not a service caller), the route also writes a pointer under
  `TENANT#{tenant}#USER#{userId}#RETRIEVALS`, sort key `REQ#{requestedAt}#{assetId}#{repId}`.
  The pointer expires by time-to-live after the 72-hour stall window, the retrieval's days and
  one more day.
- `GET /assets/retrievals` pages the caller's pointers, newest first. Each item is re-derived from
  the representation's request row and Locations, with the asset's title and
  `estimated_ready_by` (the request time plus the longest documented wait). A pointer is left
  out when the representation's request row names another request, or when its asset does not
  exist.

### Bulk placement

`POST /assets/bulk/tier` moves up to 10,000 assets or representations to one tier or class.

- The request is idempotent on `requestId`: the same id answers the bulk already made.
- The bulk is stored as `TENANT#{tenant}#TIERBULK#{bulkId}` with a `META` row and one
  `ITEM#{index}` row per item. Items are sent to the `assets-tier-bulk` queue in chunks of 25.
- The `tier_bulk` worker decides each item with the same function as the single routes, so the
  guards and outcomes are identical.
- An item is `pending`, then `queued`, `already_in_class` or `refused`. A `queued` item becomes
  `completed`, `failed` or `stalled` with its placement request. The bulk completes when every
  item is terminal.
- With `dryRun`, at most 500 items are decided in the request and nothing is queued.
- `GET /assets/bulk/tier/{bulkId}` returns the counts and one page of item outcomes.

### Completion

```mermaid
sequenceDiagram
    participant C as Caller
    participant A as Assets API
    participant W as Connector Worker
    participant S as S3
    C->>A: tier or retrieve
    A->>A: claim REP#{repId}#TIER
    A->>W: POST /connectors/{id}/tier-object
    A-->>C: 202 with the request
    W->>S: tag, copy or RestoreObject
    S-->>W: storage event
    W->>A: PATCH location
    A->>A: derive completion, publish event
```

The diagram shows a request from the caller to S3 and back. In the normal case, the Worker's
Location update completes it.

- After a Location update, the Assets API publishes `StorageTierChanged` when a placement reaches
  its class, `ArchiveRetrievalCompleted` with the expiry when a retrieval lands, and
  `ArchiveRetrievalExpired` when a retrieved copy expires. It closes the row, and sends
  `copy_class` again for a warmer placement whose retrieval landed. A failure in this step never
  fails the Worker's update.
- The `storage_tier_sweep` worker runs every 15 minutes over the open rows. It closes settled,
  failed, stalled and superseded rows and announces any completion that was not announced. For a
  retrieval past its longest documented wait it reads the object's head: a retrieved copy is
  recorded with its expiry, an object that was never archived is recorded `available`, and an
  object that is not being retrieved fails the request with `RESTORE_NOT_IN_PROGRESS`. It also
  settles open bulks and publishes `StorageTierBulkCompleted` once per bulk.
- The `handle_version_restore_failed` worker consumes the Worker's `StorageTierRequestFailed`,
  marks the row `failed` and publishes the failure on `media-lake.assets`. A failure for a
  download's retrieval (request id `dl-{jobId}-{index}`) is instead handed to the download
  worker, which fails that job; see [downloads](downloads.md). The worker also records
  `StorageTierRetrievalDowngraded`, sent when S3 refuses `Expedited` and the retrieval continues
  as `Standard`.

### Effects on other operations

- Resolve answers `409 ASSET_RESOLVE_ARCHIVED` for offline bytes, with the `retrievePath` of the
  retrieval route. See [delivery](delivery.md).
- Restoring a version whose object version is offline is refused with `409 VERSION_ARCHIVED`.
  See [versions](versions.md).
- A download retrieves offline files through the same connector command. See
  [downloads](downloads.md).
- Placement and retrieval are refused on a `purging` asset. Archived, trashed and held assets
  allow them, because holds and trash govern deletion and not where bytes sit. See
  [lifecycle](lifecycle.md).

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /assets/{assetId}/storage` | `assets:read` | The storage read model. |
| `POST /assets/{assetId}/tier` | `assets:tier` | Move the asset's representations. |
| `POST /assets/{assetId}/representations/{repId}/tier` | `assets:tier` | Move one representation. |
| `POST /assets/{assetId}/representations/{repId}/retrieve` | `assets:restore` | Retrieve offline bytes. |
| `GET /assets/retrievals` | `assets:read` | The caller's retrievals (`cursor`, `limit` up to 100). |
| `POST /assets/bulk/tier` | `assets:tier` | Start a bulk placement. |
| `GET /assets/bulk/tier/{bulkId}` | `assets:read` | A bulk's counts and item outcomes. |

`assets:tier` is a permission of its own, because a colder move carries a minimum-duration cost
and a slower read. The `pipeline-node` service ceiling holds `assets:tier` and `assets:restore`,
so the `set-storage-tier` and `retrieve-offline-media` nodes act as the service. The Assets
service calls the connectors API as `asset-service`, which holds `connectors:tier_object`.

Events are listed in [events](events.md#storage-tiering).

## Errors

The tier routes, single, asset-level and bulk, return a refused item's code as that item's
`reason` in a `200` or `202` response. On those routes `REPRESENTATION_UNAVAILABLE`, the root and
connector codes, `TIER_CHANGE_CONFLICT` and the connector's refusal are item outcomes, not HTTP
errors. They are HTTP errors, with the status below, on the retrieve route. `TIERING_NOT_ENABLED`
is only an item outcome, because a retrieval does not need the opt-in.

| Code | Condition |
|---|---|
| `INVALID_TIER_REQUEST` (400) | The body names both or neither of `tier` and `storageClass`. |
| `INVALID_STORAGE_CLASS`, `INVALID_STORAGE_TIER` (400) | The class or tier is not one a request may name. |
| `INVALID_RETRIEVAL_TIER` (400) | The speed is unknown or not offered for the class. |
| `INVALID_RETRIEVAL_DAYS` (400) | `days` is from 31 to 365, or set for an Intelligent-Tiering archive tier. |
| `INVALID_BULK_REQUEST` (400) | A malformed bulk, or a dry run of more than 500 items. |
| `REPRESENTATION_UNAVAILABLE` (404) | The representation has no current bytes. |
| `INVALID_STATE` (409) | The asset is being purged. |
| `TIER_CHANGE_CONFLICT` (409) | Another request, a download restore or a version restore is in progress on the representation. |
| `MANAGED_ROOT_NOT_TIERABLE` (422) | The file is in a platform-managed bucket, whose lifecycle the deployment defines. |
| `ROOT_NOT_FOUND` (422) | The file's storage root is unknown. |
| `CONNECTOR_READ_ONLY` (422) | The connector cannot write to its bucket. Retrieval is allowed. |
| `TIERING_NOT_ENABLED` (item outcome) | A colder move on a connector that has not opted in. |
| `TIER_REFUSED` (422) or the connector's code | The connector refused the command. A 5xx from the connector answers `502`. |

## Limits

| Limit | Value |
|---|---|
| Requests in flight per representation | 1 |
| Time before a request reads as stalled | 72 hours |
| Retrieval days | 1 to 30, default 7 |
| Items per bulk | 10,000 |
| Items per bulk dry run | 500 |
| Retrievals per page | 100 |
| Sweep interval | 15 minutes |

## Related

- [Data model](data-model.md)
- [Delivery](delivery.md)
- [Downloads](downloads.md)
- [Events](events.md)
- [Connectors](../connectors/overview.md)
