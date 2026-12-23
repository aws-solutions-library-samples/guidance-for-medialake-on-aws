---
type: Domain Topic
title: Assets data model
description: The records the Assets service stores, their keys and relationships, and where each
  record lives.
status: draft
owners:
- media-platform
sources:
- id: assets-keys
  title: backend/src/assets/infra/keys.py
  resource: ../../../backend/src/assets/infra/keys.py
- id: assets-models
  title: backend/src/assets/domain/models.py
  resource: ../../../backend/src/assets/domain/models.py
- id: assets-purposes
  title: backend/src/assets/domain/purposes.py
  resource: ../../../backend/src/assets/domain/purposes.py
- id: assets-storage-roots
  title: backend/src/assets/domain/storage_roots.py
  resource: ../../../backend/src/assets/domain/storage_roots.py
- id: assets-review-repository
  title: backend/src/assets/infra/review_repository.py
  resource: ../../../backend/src/assets/infra/review_repository.py
- id: assets-placement-requests
  title: backend/src/assets/domain/placement_requests.py
  resource: ../../../backend/src/assets/domain/placement_requests.py
- id: assets-stack
  title: infra/stacks/asset_service_stack.py
  resource: ../../../infra/stacks/asset_service_stack.py
---

# Assets data model

## Overview

An **asset** is one piece of content. It owns one or more **representations**: the original
file and every copy derived from it, such as a viewing proxy, a thumbnail or a transcript. A
representation is made of **components** (the files that together form it), and each component
has one or more **locations** (where its bytes are stored). Every change to a representation's
bytes creates a new **representation version**.

Alongside its representations, an asset holds versioned **metadata** per namespace, versioned
**segment lanes**, **editions**, **relationships** to other assets, **holds**, embedded metadata
blocks and **embedding sets**.

```mermaid
erDiagram
    ASSET ||--|{ REPRESENTATION : has
    REPRESENTATION ||--|{ COMPONENT : "is made of"
    COMPONENT ||--|{ LOCATION : "is stored at"
    REPRESENTATION ||--|{ REPRESENTATION_VERSION : "is versioned as"
    REPRESENTATION ||--o{ DERIVATIVE_SLOT : "is rendered from"
    ASSET ||--o{ METADATA_VERSION : "has, per namespace"
    ASSET ||--o{ SEGMENT_VERSION : "has, per lane"
    SEGMENT_VERSION ||--o{ SEGMENT : contains
    ASSET ||--o{ EDITION : "pins versions in"
    ASSET ||--o{ RELATIONSHIP : "points to another asset by"
    ASSET ||--o{ HOLD : "is protected by"
    ASSET ||--o{ EMBEDDING_SET : "is embedded in"
    REPRESENTATION ||--o| PLACEMENT_REQUEST : "is moved or retrieved by"
    STORAGE_ROOT ||--o{ LOCATION : contains
```

The diagram shows an asset and the records it owns, and that every location belongs to a storage
root.

## Records

### Asset

The asset core (`META#CORE`) holds the asset's identity, title, media type, lifecycle state,
holds, revision and a mirror of its production metadata.

| Field | Meaning |
|---|---|
| `asset_id` | The asset's identifier. |
| `title` | The asset's name. Required. |
| `asset_type` | The closed media type: `video`, `audio`, `image`, `timed_text`, `document`, `project`, `model`, `data`, `archive` or `other`. |
| `status` | The lifecycle state: `active`, `archived`, `trashed` or `purging`. See [lifecycle](lifecycle.md). |
| `lifecycle` | The last transition: `from`, `at`, `by`, `cause`, `reason`, `purge_after`. |
| `holds` | The active named holds, at most 20. |
| `rev` | The command revision. Every lifecycle command and core edit names the `rev` it read and increments it. |
| `metadata` | A mirror of each namespace's production metadata value. See [metadata](metadata.md). |
| `purge_at` | The table's time-to-live attribute. Set only for a trashed asset with no holds. |
| `collection_items` | The asset's local copy of the collections that hold it: a map from `{collectionId}\|{refKey}` to `{c, v, p}` (collection id, the item's `itemVersion`, present). One entry per item, so an asset and each of its segments count separately. The `collection_ids` of the search document are the distinct collections with a present entry. Written only by `collection_ids`, last writer wins on `v`. There is no free-string `collections` list. |
| `source_facts` | Where the asset's bytes were copied from in another system, and what that system says about them. Absent for an asset that was not copied. Fields: `system`, `connector_id`, `file_id`, `version_id` (from the copy tags at registration), then `name`, `path`, `owner`, `created_at`, `modified_at`, `description`, `removed_at_source`, `removed_at`, `on_removed`, `follow_name` and `sequence` (from the connector's reports). See [ingest](ingest.md#source-facts). |
| `source_facts_rev` | The revision of `source_facts`. Its writes are conditioned on it, so they never contend with the core's `rev`. |

### Representation, component and location

A representation has a set of **purposes** (`type/subtype`) that say what it is for. Purposes
come from a closed registry; a purpose outside it is refused. The order below is the preference
order used when a caller asks for a whole type, for example `proxy`.

| Type | Subtypes |
|---|---|
| `source` | `original`: the bytes exactly as ingested. Derived copies are made from it. It is not a viewing copy, but it can be resolved or downloaded when asked for. |
| `master` | `preservation`, `mezzanine`, `audio` (a lossless audio master kept as delivered). |
| `proxy` | `viewing`, `editing`, `web`, `audio` (the full-mix listening copy), `reframe` (a copy at another aspect ratio). |
| `stem` | `audio`: one separated track, never the full mix. |
| `still` | `poster`, `thumbnail`, `filmstrip`. |
| `text` | `caption`, `transcript`. |
| `analysis` | `speech` (16 kHz mono PCM), `audio` (48 kHz 16-bit stereo PCM). |

An ingest registers `source/original` when no purpose is given. A representation attached to an
asset that already has one registers `master/mezzanine`. A representation cannot hold
`source/original` and a `master/*` purpose together.

A **location** is named by a storage root and a key: `{rootId, key, versionId?, storageClass?}`.
The service derives the provider, the canonical URI (`s3://{bucket}/{key}`) and the delivery
origin from the root. A location records its storage status (`available`, `receiving`, `delete_marker`,
`deleted`, `restore_initiated`, `restore_completed`, `restore_expired`, `superseded`) and storage
class (`STANDARD` through `DEEP_ARCHIVE`). It may also record the Intelligent-Tiering access tier
(`access_tier`), the tier tag the connector last wrote for a pending colder move (`tier_tag`), and
when a retrieved copy stops being readable (`restore_expiry`). The storage tier is derived from
these fields and never stored; see [storage tiering](storage.md).

### Original location

An asset copied out of another system (a cloud bucket or container, a file-sharing service)
holds a second location on its source component, the **Original**: a record of where the file
lives there. Media Lake never reads it for bytes.

| Field | Value |
|---|---|
| `origin` | `external`. The other values, `managed` and `connector`, choose a delivery plane. |
| `rootId` | The reporting connector's source root, `source:{connectorId}` (see [ingest](ingest.md#storage-roots)). |
| `provider` | The source root's provider. |
| `key` | The object or file name in the source system, 1 to 1,024 bytes. |
| `uri` | Built from the source root: `gcs` gives `gs://{bucket}/{key}`; `azure-blob` gives `https://{account}.blob.core.windows.net/{container}/{key}`; any other provider gives `{provider}://{key}`. |
| `objectVersionId` | The source's version of the object, when reported. |
| `storageStatus` | `available` or `deleted`. |

It is written only by `PUT /assets/{id}/source-facts` (see [ingest](ingest.md#source-facts)),
in the same transaction as the facts that describe it. It is stored under its own sort-key
family (`EXTLOC#…`), outside the `REP#` range that the asset tree, a representation's subtree,
version snapshots, pruning, resolve, downloads and tiering read, and no location pointer is
written for it, so a by-location lookup never finds it. The repository's `list_locations`
leaves it out unless the caller passes `include_external=True`; only the asset read and the
source-facts service do.

`GET /assets/{id}` returns it only when the caller asks with `?include=externalLocations`
(combine with the other `include` values by comma). It then follows the copy in its
component's `locations`. Without the parameter the response is the one an asset without an
Original gets, so a pipeline node that takes a location from the asset response never sees
it. An unknown `include` value is refused with 400, as before.

### Representation version

Every version of a representation, including the current one, is its own row. A version is named
by an opaque `versionId`, ordered by `orderKey` (the object's last-modified time plus a
tiebreak) and labelled `v1`, `v2` and so on by that order. The label is for display only. The
representation row names its `current_version_id`, and carries `versions_rev` and a
`version_summary` (the current label and the version count) for the collapsed file card. Each version keeps a snapshot of its
component and location tree, so an earlier version can still be resolved. See
[versions](versions.md).

A **derivative slot** records which version of a source a derivative was rendered from, so a
consumer can ask for the derivative of a specific source version.

### Metadata and segments

Metadata is stored per namespace as numbered, immutable versions with an alias row naming the
`production`, `candidate` and `latest` versions. Segment lanes use the same pattern: one alias
row per lane, one version row per version and one row per segment in that version, ordered by
start time. See [metadata](metadata.md) and [segments](segments.md).

### Other records

| Record | Purpose |
|---|---|
| Edition | A numbered, immutable pin-set of representation versions. |
| Relationship | A typed edge to another asset: `ATTACHES_TO`, `DERIVED_FROM`, `DUPLICATE_OF`, `MEMBER_OF`, `REFERENCES`, `DEPENDS_ON` or `GROUPED_WITH`, with a claim row that prevents a duplicate edge. |
| Hold | The history of one named hold. |
| Embedded metadata block | Metadata read from a file's own headers, per representation version and standard. |
| Embedding set | A record of the embeddings computed for the asset and their readiness. |
| Location pointer | Maps a provider and URI to the asset that holds it, so an object maps to one asset. |
| Checksum claim | Maps a connector and checksum to an asset, for duplicate detection. |
| Storage root | The assets service's copy of one connector's storage, including its tiering settings. See [ingest](ingest.md). |
| Placement request | The one placement or retrieval in flight for a representation. See [storage tiering](storage.md). |
| Retrieval pointer | Points a user's list of retrievals at a placement request. Expires by time-to-live. |
| Bulk placement | One bulk placement request and one row per item. |

## Keys

The `assets` table is a single table. Every record of one asset shares its partition.

| Record | Partition key | Sort key |
|---|---|---|
| Asset core | `TENANT#{tenant}#ASSET#{assetId}` | `META#CORE` |
| Search sequence | same | `SEQ` |
| Metadata version | same | `META#NS#{namespace}#VERSION#{n}` (zero-padded to 12 digits) |
| Metadata alias | same | `META#NS#{namespace}#ALIAS` |
| Representation | same | `REP#{repId}#META` |
| Component | same | `REP#{repId}#COMP#{componentId}` |
| Location | same | `REP#{repId}#COMP#{componentId}#LOC#{locationId}` |
| Representation version | same | `REP#{repId}#VER#{orderKey}#{versionId}` |
| Derivative slot | same | `REP#{repId}#SRC#{sourceVersionId}` |
| Restore request | same | `REP#{repId}#RESTORE` |
| Placement request | same | `REP#{repId}#TIER` |
| Embedded block | same | `REP#{repId}#EMB#{versionId}#{standard}` |
| Embedding set | same | `EMBSET#{embeddingSetId}` |
| Segment lane alias | same | `SEGALIAS#{namespace}` |
| Segment version | same | `SEGVER#{namespace}#{n}` (zero-padded to 12 digits) |
| Segment | same | `SEGMENT#{namespace}#VER#{n}#{startMs}#{segmentId}` (`n` zero-padded to 12 digits, start to 15) |
| Edition | same | `EDITION#{n}` |
| Relationship | same | `REL#{edgeType}#{relationshipId}` |
| Relationship claim | same | `RELCLAIM#{edgeType}#{targetAssetId}` |
| Hold | same | `HOLD#{holdId}` |
| Location pointer | `TENANT#{tenant}#LOCPTR#{provider}#{uri}` | fixed |
| Checksum claim | `TENANT#{tenant}#HASHCLAIM#{connectorId}#{checksum}` | fixed |
| Original location | `TENANT#{tenant}#ASSET#{assetId}` | `EXTLOC#REP#{repId}#COMP#{componentId}#LOC#{locationId}` |
| Storage root | `TENANT#{tenant}#ROOT#{connectorId}`, and `TENANT#{tenant}#ROOT#source:{connectorId}` for a source root | `ROOT` |
| Retrieval pointer | `TENANT#{tenant}#USER#{userId}#RETRIEVALS` | `REQ#{requestedAt}#{assetId}#{repId}` |
| Bulk placement | `TENANT#{tenant}#TIERBULK#{bulkId}` | `META`, and `ITEM#{index}` (zero-padded to 6 digits) per item |
| Bulk request claim | `TENANT#{tenant}#TIERBULKREQ#{requestId}` | fixed |

One overloaded global secondary index, `GSI1`, serves the lookups by location and by checksum.
It also lists open placement requests (`TIERREQ#OPEN`) and open bulks (`TIERBULK#OPEN`) for the
storage-tier sweep.

## Stores

| Store | Contents | Retention |
|---|---|---|
| `assets` table | Every record above. Streams new and old images. | `purge_at` removes a trashed asset's core when its retention ends. |
| `duplicate-review` table | Registrations held for a person to resolve. A held candidate is not an asset and is not visible anywhere else. | `purge_at` bounds how long a candidate waits. |
| `download-jobs` table | Download jobs and their files. See [downloads](downloads.md). | `expires_at`. |
| `asset-outbox` table | Events recorded with a lifecycle change and not yet published. See [events](events.md). | 14 days, as a backstop only. |
| OpenSearch | The asset and segment search documents, rebuilt from the table. | Follows the table. |
| S3 | Media bytes, in connector buckets and in the platform's managed buckets. | Set by the bucket and the connector. |

All tables use a customer-managed KMS key. Partition keys start with the tenant, so a query
cannot cross tenants.

## Readers

Other services use the Assets API and the events in [events](events.md). Four read the
`assets` table directly, and only the asset core (`META#CORE`), keyed by tenant and asset:

| Reader | Reads |
|---|---|
| API custom authorizer (`backend/src/auth/custom_authorizer/resource_attributes.py`) | The asset core, to authorize a request on that asset. |
| WebSocket comment authorization (`backend/src/websocket_transport/authz/comments.py`) | The asset core, to authorize a subscription to the asset's comments. |
| Search knowledge-base sync (`backend/src/search/workers/provision_search_provider/live_assets.py`) | Whether an asset still exists, before it copies the asset's proxy. |
| Reviews (`backend/src/reviews/api/deps.py`) | Whether the asset exists in the tenant, and its owner facts. |

The asset and segment search documents are written by this service's own indexers.

## Related

- [Overview](overview.md)
- [Versions](versions.md)
- [Lifecycle](lifecycle.md)
- [Metadata](metadata.md)
- [Segments](segments.md)
- [Storage tiering](storage.md)
