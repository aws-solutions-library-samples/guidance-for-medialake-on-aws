---
type: Domain Topic
title: Entities data model
description: The records the Entities service stores in its three DynamoDB tables, their keys, the sparse indexes, and the stores that project them.
status: draft
owners:
- media-platform
sources:
- id: entity-keys
  title: layers/shared-utilities/python/shared_utilities/entity_keys.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/entity_keys.py
- id: identity-keys
  title: backend/src/entities/infra/identity_keys.py
  resource: ../../../backend/src/entities/infra/identity_keys.py
- id: entities-repositories
  title: backend/src/entities/infra/repositories.py
  resource: ../../../backend/src/entities/infra/repositories.py
- id: entities-identity-repository
  title: backend/src/entities/infra/identity_repository.py
  resource: ../../../backend/src/entities/infra/identity_repository.py
- id: entities-person-resolution-repository
  title: backend/src/entities/infra/person_resolution_repository.py
  resource: ../../../backend/src/entities/infra/person_resolution_repository.py
- id: entities-views-repository
  title: backend/src/entities/infra/views_repository.py
  resource: ../../../backend/src/entities/infra/views_repository.py
- id: neptune-constants
  title: infra/constants/_services/neptune.py
  resource: ../../../infra/constants/_services/neptune.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
---

# Entities data model

## Overview

The Entities service keeps its records in three DynamoDB tables: `entities-data` (everything that
belongs to one entity), `entities-control` (tenant-wide catalogs, leases and jobs) and
`entity-views` (view definitions). DynamoDB is the system of record. The OpenSearch documents,
the Neptune graph and the embedding index are projections that workers rebuild from it. Key
builders live in `layers/shared-utilities/python/shared_utilities/entity_keys.py`, and the
service never lists a tenant's entities with a scan: browse and counts read the search
projection, and maintenance walks a sparse index.

## Rules and behaviour

### Entity partition

`entities-data` holds one partition per entity, `PK = TENANT#{tenantId}#ENTITY#{entityId}`. An
asset's side of an asset-to-entity link lives in the asset partition `TENANT#{tenantId}#ASSET#{assetId}`.

| Sort key | Record |
|---|---|
| `CORE` | The entity: type, name, aliases, external ids, status, identity fields, version, trash fields. |
| `SEQ` | The search sequence: one counter, `doc_seq`, that `index_entities` increments atomically before each reindex. It is the external version of the entity's OpenSearch document, so an older rebuild cannot overwrite a newer one. It is not on `CORE`, so a reindex never rewrites `CORE`. |
| `COLLECTIONS` | The entity's local copy of the collections that hold it: `collection_items`, a map from `{collectionId}\|ENTITY#{entityId}` to `{c, v, p}` (collection id, the item's `itemVersion`, present). Written by `collection_ids`, last writer wins on `v`. The `collection_ids` of the search document are the distinct collections with a present entry. It is not on `CORE`, so a membership change writes no core version and no Activity row. |
| `CORE#V#{version}` | An immutable snapshot of `CORE`, written in the same transaction as every change to it. The version is zero-padded to 12 digits. |
| `META#V#{namespace}#{version}` | One immutable version of a metadata namespace. |
| `META#A#{namespace}` | The alias row that names the production, latest and candidate versions of a namespace. |
| `REL#{relationshipId}` | This entity's copy of a link. Each link also writes a copy in the other endpoint's partition. |
| `FACE#PROFILE`, `FACE#{faceId}` | The face profile and each stored face vector reference. |
| `EVIDENCE#{modality}#{key}` | An evidence binding. |
| `MATCH-EXCLUSION#{otherEntityId}` | A keep-distinct decision, stored in both entities' partitions. |
| `ROLLUP#{dimension}#{id}`, `LEDGER#{dimension}#{id}#{runId}`, `AROLLUP#{entityId}` | Appearance aggregates, the per-run contribution ledger that feeds them, and the reverse per-asset view. |
| `ART#{slot}` | A curated key-art slot. |
| `ACT#{occurredAt}#{activityId}` | An Activity row (see [activity](activity.md)). |
| `MERGED#{loserEntityId}` | A redirect left on a survivor for an entity merged into it. |
| `RUN#{batchId}` | A copy of the provenance of the first write a batch made to the entity. |
| `OBSOF#`, `RPROFILE#`, `DUPCAND#` | Person-resolution records: observations of this person, the resolution profile and duplicate candidates. |

The asset partition holds `REL#` copies, `AROLLUP#` rows and `OBS#` rows (observations on the asset).

Key segments reject `#` (`shared_utilities.entity_keys` raises `ValueError`), so an identifier
cannot forge another key.

### Core record

`CORE` carries `entity_id`, `tenant_id`, `entity_type_id`, `name`, `aliases`, `external_ids`,
`status`, `identity_kind`, `lifecycle_state`, `verification_state`, `merged_into`,
`primary_asset_id`, `core_version`, `created_by`, `created_at`, `updated_by`, `updated_at`,
`provenance`, and the trash fields `deleted_at`, `deleted_by` and `purge_at`. Metadata is not
stored on `CORE`: each namespace is a series of version rows. Link counts are not stored
either; readers count links in the search projection.

`status` is `active`, `deleted` (in Trash) or `purging`. A merged entity keeps its status and
has `lifecycle_state` `merged` and `merged_into` set.

### Sparse indexes

Each index is sparse: only rows that carry its key attributes appear in it. Sixteen shards
(`SHARDS`) spread each index across partitions.

| Index | Table | Rows | Used by |
|---|---|---|---|
| `GSI_ENTITY_ENUM` | `entities-data` | Every `CORE` row. | Maintenance enumeration: rebuilds, the count-drift check, tenant sweeps. |
| `GSI_TRASH` | `entities-data` | `CORE` rows of entities in Trash, in partitions `TENANT#{tenantId}#TRASH#{shard}`, sorted by `purge_at`. | The Trash list and the purge sweep. |
| `GSI_RELAY_EVENT` | `entities-data` | Activity rows whose domain events are not yet published. | The Activity relay. |
| `GSI_RELAY_INDEX` | `entities-data` | Activity rows not yet indexed. | The Activity relay. |
| `GSI_JOB` | `entities-control` | Purge jobs that are not complete, sorted by next attempt. | The purge job resumer. |

`entities-data` has a DynamoDB stream with new images, consumed by the Activity relay. All
indexes project keys only.

### Control table

`entities-control` rows live under `PK = TENANT#{tenantId}` unless noted.

| Sort key prefix | Record |
|---|---|
| `ENTITYTYPE#{schemaId}` | The entity-type catalog row, projected from Schema events. It records the published majors and the resolvable major. |
| `RELTYPE#{id}` | The relationship-type catalog row with its endpoint, cardinality and circularity contract. |
| `TYPEDISPLAY#` | The read-plane display watermark of a type. |
| `IDEM#{hash}` (partition `TENANT#{tenantId}#IDEM#{shard}`) | A batch idempotency record. It expires through the table's `ttl` attribute. |
| `FACECOLLECTION#{collectionId}` | The tenant's face-collection registry: the authoritative mapping to a Rekognition collection. |
| `FACEINDEXROUTE#{entityType}` | Which face index an entity type enrolls into. |
| `FACEPTR#{collection}#{faceId}`, `FACEMEMBER#{collection}#{entityId}` | One row per registered vector and one per identity homed in an index. |
| `ORPHANFACE#{collection}#{faceId}` | A vector with no face row, awaiting reconciliation. |
| `EVPTR#{modality}#{key}` | The reverse pointer of an evidence binding. It enforces one identity per pointer. |
| `FACEMINTLEASE#mint` | The tenant's face-mint lease. |
| `ERASED#{entityId}` | The purge job and its erasure record: a PII-free tombstone with the reason, the requester, the completed steps and the step counts. It carries `GSI_JOB` keys while the job is pending. |
| `FACEINDEXERASED#{collectionId}` | The checkpoint and completion record of a face-index erasure. |
| `PERSONNAME#`, `RESOLVELEASE#` | The name index and the leases of person resolution. |
| `TENANTLIFECYCLE#{tenantId}` (partition `SYSTEM#TENANTS`) | The tenant lifecycle projection that the face-index sweep enumerates. |
| `SYSTEM#TRASH-TENANTS` | One row per tenant that has used Trash, read by the purge sweeper. |

The `SYSTEM` tenant partition holds the catalog rows of platform-owned types, such as `person`.
A type lookup consults the tenant partition first and `SYSTEM` second, so a tenant type shadows
a platform type of the same slug.

### Entity-views table

`entity-views` holds view definitions. `PK` is `TENANT#{tenantId}` for a tenant view and
`SYSTEM` for a platform view. The sort key is `VIEW#{entityTypeId}#` followed by `DRAFT`,
`VERSION#{n}`, `ACTIVE`, `FLAGS`, `WIZARD` or `REBUILD`. See [views](views.md).

### Data model diagram

```mermaid
erDiagram
    ENTITY ||--o{ CORE_VERSION : snapshots
    ENTITY ||--o{ METADATA_VERSION : versions
    ENTITY ||--o{ METADATA_ALIAS : names
    ENTITY ||--o{ RELATIONSHIP : "linked by"
    ENTITY ||--o{ ACTIVITY : records
    ENTITY ||--o{ FACE : stores
    ENTITY ||--o{ EVIDENCE : binds
    ENTITY ||--o{ ROLLUP : aggregates
    ENTITY ||--o{ KEY_ART : displays
    ENTITY ||--o{ REDIRECT : "merged into"
    ENTITY {
        string partition_key PK "TENANT#id#ENTITY#id"
        string sort_key "CORE"
        string entity_type_id
        string status
        string lifecycle_state
        string verification_state
        string merged_into
        string primary_asset_id
        number core_version
        string purge_at
    }
    CORE_VERSION {
        string sort_key "CORE#V#version"
    }
    METADATA_VERSION {
        string sort_key "META#V#namespace#version"
        string origin
        json production_value
    }
    METADATA_ALIAS {
        string sort_key "META#A#namespace"
        number production
        number latest
    }
    RELATIONSHIP {
        string sort_key "REL#relationshipId"
        string relationship_type
        string source_id
        string target_id
    }
    ACTIVITY {
        string sort_key "ACT#occurredAt#activityId"
        string relay_event_key
        string relay_index_key
    }
    EVIDENCE {
        string sort_key "EVIDENCE#modality#key"
        string status
    }
    FACE {
        string sort_key "FACE#faceId"
    }
    ROLLUP {
        string sort_key "ROLLUP#dimension#id"
    }
    KEY_ART {
        string sort_key "ART#slot"
    }
    REDIRECT {
        string sort_key "MERGED#loserId"
    }
```

The diagram shows the records stored in one entity partition. Each box is a sort-key family under
the entity's partition key.

### Projections

| Store | Content | Written by |
|---|---|---|
| Tenant `entities` content index (`entities_{tenantId}`) | Entity documents and relationship documents, with display sub-documents. | `index_entities` and `project_read_plane` |
| OpenSearch `entity-activity-0001` (aliases `entity-activity-read` and `entity-activity-write`) | Activity documents. Only the Entities service reads this index. | The Activity relay |
| OpenSearch `entities-vectors-0001` | One embedding per live entity. | `update_entity_embedding` |
| Neptune | `Entity`, `Asset` and lineage vertices and their edges. | `graph_sync`, `lineage_projector` |

The projection a worker keeps for an entity follows `domain.events.projection_state`, which reads the
authoritative `CORE` row: a live entity has full documents, an entity in Trash has a minimal
search document only, and a purging or absent entity has none. A late or reordered event
therefore cannot recreate a removed projection.

## Limits

| Limit | Value |
|---|---|
| Metadata version size | 256 KB. A larger write fails with `ENTITY_TOO_LARGE` (HTTP 413). |
| Metadata namespaces per entity | 32 |
| Items per DynamoDB transaction | 100, and 4 MB in total |
| Merge redirect hops followed | 8 |
| Index shards | 16 |
| Idempotency record lifetime | 24 hours |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Activity](activity.md)
- [Writes](writes.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
- [Metadata versioning](../../concepts/metadata-versioning.md)
