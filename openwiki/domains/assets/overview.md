---
type: Domain Overview
id: domain-assets
title: Assets
description: The Assets service records what media exists, every copy of it, its metadata and
  segments, and how to deliver it.
status: draft
owners:
- media-platform
resource_refs:
- stack:AssetServiceStack
- domain-layer:domain-assets
sources:
- id: backend-src-assets
  title: backend/src/assets
  resource: ../../../backend/src/assets
- id: assets-stack
  title: infra/stacks/asset_service_stack.py
  resource: ../../../infra/stacks/asset_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Assets

## Purpose

The Assets service is the system of record for media in Media Lake. It records each piece of
content as an asset, every copy of that content as a representation, where each file is stored,
and the metadata and segments that describe it. Every other part of the platform finds, reads
and delivers media through it.

## Responsibilities

The service owns:

- asset identity, registration, duplicate detection and duplicate review;
- representations, their components, locations and versions, and editions;
- the asset lifecycle: archive, trash, restore, holds and purge;
- versioned metadata per namespace, segment lanes, review holds and comments;
- relationships between assets, embedded metadata blocks and embedding sets;
- resolution of an asset to deliverable bytes, previews, thumbnails, share links and player links;
- storage tiering: which storage tier each file is in, moving files to another storage class,
  and retrieving offline files;
- downloads, including retrieval of offline files;
- the asset and segment search documents;
- its copy of each connector's storage root.

It does not own:

| Concern | Owner |
|---|---|
| Watching storage and reporting new objects | [Connectors](../connectors/overview.md) |
| Producing derived copies and analysis | [Pipelines](../pipelines/overview.md) and their nodes |
| Schemas that metadata and segments follow | [Schema](../schema/overview.md) |
| Searching and ranking | [Search](../search/overview.md) |
| People, places and other entities that assets mention | [Entities](../entities/overview.md) |
| Review workflows | [Reviews](../reviews/overview.md) |
| Serving media bytes through CloudFront | [Media](../media/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Asset | One piece of content, with a stable identifier. |
| Representation | One copy of the content: the original, or a derived copy. |
| Purpose | What a representation is for, as `type/subtype`, from a closed registry: for example `source/original` or `proxy/viewing`. |
| Component | One file of a representation. |
| Location | Where a component's bytes are stored: a storage root and a key. |
| Storage root | A connector's storage, or one of the platform's managed buckets. |
| Representation version | One set of bytes of a representation over time. |
| Edition | A pin-set of representation versions. |
| Namespace | A named area of metadata, versioned independently. |
| Segment lane | A namespace of segments anchored to times, regions or pages of the asset. |
| Hold | A named reason an asset must not be purged. |
| Resolve | Turn an asset into the best matching representation and URLs for it. |
| Storage tier | Where a file's bytes sit: `online`, `nearline` or `offline`, derived from the storage class. |
| Placement request | A request to move a representation's bytes to another storage class. |
| Retrieval | A request to make offline bytes readable for a number of days. |

## Architecture

```mermaid
flowchart LR
    connectors[Connectors] -- register --> api[Assets API]
    pipelines[Pipelines] -- register, write metadata --> api
    users[Users and assistants] --> api
    users --> dl[Downloads API]
    api --> table[(assets table)]
    api --> bus{{Event bus}}
    bus --> workers[Assets workers]
    workers --> table
    workers --> os[(Search index)]
    bus --> others[Pipelines, Search, Entities, Notifications]
    dl --> s3[(S3)]
```

The diagram shows the callers of the two APIs, the table that stores every asset, and the event
bus through which the service's workers and other services react to changes.

Two Lambda functions serve the API: one for `/assets` and one for `/downloads`. Eighteen workers
react to the table's stream, to events from this and other services, and to schedules. See
[architecture](architecture.md).

## Data model

An asset owns its representations, metadata versions, segment lanes, editions, relationships and
holds. All of them are stored in one partition of the `assets` table, keyed by tenant and asset.
Each representation has at most one placement or retrieval request in flight, stored beside it.
Downloads, held duplicates and unpublished events have their own tables. Search documents are
rebuilt from the table. See [data model](data-model.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/assets` | [API](api.md) |
| HTTP API, `/downloads` | [Downloads](downloads.md) |
| HTTP API, storage tiering | [Storage tiering](storage.md) |
| Events | [Events](events.md) |
| `GET` `/assets/{assetId}/link-snapshot` | The asset as an entity relationship shows it: a display record and the values of the predicate fields named in `fields` (at most 100 names). It needs `assets:read`, is called by the Entities service, and is built from the asset's own records rather than its search document, so a link created before the asset is indexed still shows the asset. It answers `404` for an unknown asset. |
| Error codes | The error tables in each topic page, and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The service's permissions are `assets:create` (registration), `assets:read`, `assets:update`,
`assets:edit` (thumbnail crop), `assets:delete` (trash and restore), `assets:hold`,
`assets:download`, `assets:restore` (confirming a download restore, and retrieving offline
files), `assets:tier` (moving files to another storage class), `assets:suppress_triggers`
and `assets:declare_provenance`. Promoting and rolling back metadata and segments need
`assets.metadata:promote` and `assets.metadata:rollback`, segment redaction needs
`assets.segments:redact`, and comments need `assets.comments:read` and
`assets.comments:write`. Metadata writes also need the caller's namespace grant; see
[metadata](metadata.md).

## Configuration

Deploy-time settings in the deployment configuration:

| Block | Settings | Reference |
|---|---|---|
| `asset_versions` | `default_mode`, `default_max_versions`, `match_s3_fallback_max_versions` | [Versions](versions.md) |
| `downloads` | Zip retention and storage class, presigned URL lifetime, restore defaults, job limits | [Downloads](downloads.md) |

Runtime behaviour per namespace (write mode, gate and schema) is configured in the Schema
service.

## Dependencies

| Calls | For |
|---|---|
| Connectors API | Storage roots, restores by copy, and every placement and retrieval command. |
| Reviews table | Review holds on segment lanes. |
| OpenSearch | Asset and segment search documents. |
| S3, MediaConvert | Media bytes, download zips, clips. |
| EventBridge | Publishing and consuming events. |
| Systems Manager, Secrets Manager | The UI address for player links, and the CloudFront signing key for embeds. |

| Called by | For |
|---|---|
| Connectors and uploads | Registration. |
| Pipelines and their nodes | Registration of derived copies, metadata and segment writes, resolution. |
| The web application and assistants | Every user-facing asset operation. |
| The API authorizer, WebSocket comments, the search knowledge-base sync and Reviews | Reading the asset core; see [data model](data-model.md#readers). |

## Security and tenancy

- Every key in the `assets` table starts with the tenant, and every read and write is scoped to
  the caller's tenant.
- A location must be inside a storage root the tenant has, and inside the tenant's part of a
  shared root; see [ingest](ingest.md).
- Tables use a customer-managed KMS key.
- Each route requires the permission listed in `route_permissions.py`. Metadata and segment
  writes also require the caller's grant on the namespace.
- Resolution is authorized at the edge and by the tenant-scoped lookup; there is no
  per-representation policy. See [delivery](delivery.md).
- API Gateway body logging is off for the download routes, because their responses carry
  presigned URLs.
- The service holds no write or restore permission on connector buckets. Every placement and
  retrieval, including a download's, is a command to the connector's Worker, which acts on its
  own role. See [storage tiering](storage.md).

## Limits

| Limit | Value | Reference |
|---|---|---|
| Active holds per asset | 20 | [Lifecycle](lifecycle.md) |
| Items per bulk trash | 500 | [Lifecycle](lifecycle.md) |
| One metadata namespace value | 256 KiB | [Metadata](metadata.md) |
| Asset core | 350 KiB | [Metadata](metadata.md) |
| Segments per write | 1,000 | [Segments](segments.md) |
| Versions kept per source representation | 10 by default | [Versions](versions.md) |
| Files per download job | 10,000 | [Downloads](downloads.md) |
| Items per bulk placement | 10,000 | [Storage tiering](storage.md) |
| Placement or retrieval requests in flight per representation | 1 | [Storage tiering](storage.md) |

## Operations

- The event outbox raises alarms on a stuck row, on a row older than 15 minutes and on sweep
  errors.
- A failed daily storage-root reconciliation raises `{prefix}-{env}-assets-root-reconcile-failed`.
- Every worker queue and stream mapping has a dead-letter queue with a depth alarm.

## Related

- [Data model](data-model.md)
- [Ingest](ingest.md)
- [Versions](versions.md)
- [Lifecycle](lifecycle.md)
- [Metadata](metadata.md)
- [Identifiers and relationship sets](identifiers.md)
- [Segments](segments.md)
- [Delivery](delivery.md)
- [Downloads](downloads.md)
- [Storage tiering](storage.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Metadata versioning](../../concepts/metadata-versioning.md)
- [Provenance](../../concepts/provenance.md)
