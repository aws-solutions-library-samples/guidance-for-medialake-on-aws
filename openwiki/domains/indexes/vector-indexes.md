---
type: Domain Topic
title: Vector indexes
description: How the Indexes service declares, names, revises and retires vector indexes, the vocabularies that classify them, and the system declarations seeded at deploy time.
status: draft
owners:
- media-platform
sources:
- id: indexes-vector-index-domain
  title: backend/src/indexes/domain/vector_index.py
  resource: ../../../backend/src/indexes/domain/vector_index.py
- id: indexes-taxonomy
  title: backend/src/indexes/domain/taxonomy.py
  resource: ../../../backend/src/indexes/domain/taxonomy.py
- id: indexes-vector-indexes-route
  title: backend/src/indexes/api/routes/vector_indexes.py
  resource: ../../../backend/src/indexes/api/routes/vector_indexes.py
- id: indexes-vector-models
  title: backend/src/indexes/api/vector_models.py
  resource: ../../../backend/src/indexes/api/vector_models.py
- id: indexes-vector-index-repository
  title: backend/src/indexes/infra/vector_index_repository.py
  resource: ../../../backend/src/indexes/infra/vector_index_repository.py
- id: indexes-vector-keys
  title: backend/src/indexes/infra/vector_keys.py
  resource: ../../../backend/src/indexes/infra/vector_keys.py
- id: indexes-vector-mappings
  title: backend/src/indexes/infra/vector_mappings.py
  resource: ../../../backend/src/indexes/infra/vector_mappings.py
- id: indexes-bootstrap-worker
  title: backend/src/indexes/workers/bootstrap_indexes/handler.py
  resource: ../../../backend/src/indexes/workers/bootstrap_indexes/handler.py
- id: indexes-vectors-constants
  title: infra/constants/_services/vectors.py
  resource: ../../../infra/constants/_services/vectors.py
- id: indexes-service-construct
  title: infra/constructs/domain/index_service.py
  resource: ../../../infra/constructs/domain/index_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Vector indexes

## Overview

A vector index record describes one physical vector index: what it is for (modality,
representation and granularity), the vector space it was created with (geometry), where it lives
(placement) and its lifecycle status. The record owns the two things a route does not: geometry
and lifecycle. Callers do not address an index directly. They address a route, and the route
points at one or more indexes. See [vector routes](vector-routes.md).

Every geometry setting is fixed when an OpenSearch index is created. A geometry change therefore
creates a new revision with a new concrete index. It never changes an existing index in place.

## Rules and behaviour

### Classification

An index is classified by closed vocabularies. A lookup outside a vocabulary raises an error and
never falls back to a default, so an unknown value cannot place vectors in a wrong index.

| Vocabulary | Values |
|---|---|
| Modality | `video`, `image`, `audio`, `text`, `multimodal` |
| Representation | `visual`, `audio`, `speech`, `speaker`, `text`, `multimodal` |
| Granularity | `asset`, `segment`, `frame`, `region` |
| Segmentation method | `none`, `fixed_interval`, `shot`, `scene`, `silence`, `speaker_turn`, `sentence`, `paragraph`, `keyframe`, `manual` |
| Similarity metric | `cosine`, `l2`, `inner_product` |

The modality is what the source media is. The representation is which aspect was embedded, and it
decides which index a vector belongs to, because a speech encoder, an audio encoder and a speaker
encoder produce spaces that are not comparable. A shot-level vector has granularity `segment` and
segmentation method `shot`. The vocabulary has no `shot` granularity.

The metric names are the registry's own. The storage spellings come from two translation tables:

| Registry metric | OpenSearch `space_type` | S3 Vectors `distanceMetric` |
|---|---|---|
| `cosine` | `cosinesimil` | `cosine` |
| `l2` | `l2` | `euclidean` |
| `inner_product` | `innerproduct` | Not supported. |

The taxonomy module also maps the Marengo `embeddingOption` values `visual`, `audio`,
`transcription` and `fused` to the representations `visual`, `audio`, `text` and `multimodal`, and
the `embeddingScope` values `clip` and `asset` to the granularities `segment` and `asset`. A
missing or unknown value raises an error.

### Identity and naming

- An index has an `index_id` (`vidx-{id}` when declared through the API), a `slug`, and an
  `ordinal`. The ordinal is global within the tenant, is never reused after retirement, and
  drives every physical name.
- Ordinals up to 100 are reserved for system declarations. The service allocates the ordinal of
  an API-declared index with an atomic counter on the sequence record and adds 100 to the counter
  value, so the first API-declared index has ordinal 101.
- Physical names carry the backend and the ordinal, and never the taxonomy or geometry:

| Backend | Name | Example shape |
|---|---|---|
| OpenSearch concrete index | `vec-osm-{ordinal:04d}-r{revision:03d}` | `vec-osm-0001-r001` |
| OpenSearch read alias | `vec-osm-{ordinal:04d}-read` | `vec-osm-0001-read` |
| OpenSearch write alias | `vec-osm-{ordinal:04d}-write` | `vec-osm-0001-write` |
| S3 Vectors index | `vec-s3-{ordinal:04d}` | `vec-s3-0002` |

- A slug must equal the selector tuple joined by `-` (modality, representation, granularity; a
  duplicate leading segment collapses), optionally followed by `-{discriminator}`. A slug for a
  text asset index is `text-asset` or `text-asset-{discriminator}`.

### Declaration

`POST /indexes/vector-indexes` requires `platform.indexes:manage`. The body carries `slug` (3 to
120 characters of lowercase letters, digits and hyphens), `name` (3 to 200 characters), an optional
`description` (at most 2,000 characters), the three classification fields, `geometry`, and optional
`backend` (`opensearch` by default), `embeddingSpace`, `shards` (1 to 64, default 1) and
`replicas` (0 to 8, default 1). The geometry carries `dimension` (1 to 4096), `similarityMetric`
(`cosine` by default), `engine` (`faiss`), `method` (`hnsw`) and `parameters`.

Before writing, the route checks that the slug matches its taxonomy and that the backend supports
the metric. A declaration that no backend could provision fails at the request. An unknown `backend`
value passes the metric check, consumes an ordinal and then fails with 400. The route then
allocates the ordinal, derives the placement and stores the record with status `declared`,
`is_system` false and provisioning mode `admin`. It answers 201.

The service contains no worker and no route that provisions the physical index of a declared
record or moves the record out of `declared`. Writes require the status `active`, so a declared
index accepts no writes until another process advances its status.

### Stored fields

Besides the request fields, a vector index record stores `embedding_space`, `expected_models`
(entries with `model_id`, `model_version` and `provider_id`), `provisioned_at`, `error_message`,
and the advisory counts `document_count` and `counts_observed_at`.

### Updating

`PATCH /indexes/vector-indexes/<index_id>` changes `name`, `description` or `replicas` with
optimistic concurrency and requires at least one of them. The request model has no geometry field.
A replica change updates the replica count on the record and makes no call to OpenSearch.

### Revisions

`POST /indexes/vector-indexes/<index_id>/revisions` mints the next revision of an OpenSearch-backed
index. It increments `revision`, derives the new concrete index name, replaces the stored geometry
immediately with the supplied geometry or keeps the existing one, clears `provisioned_at` and `error_message`, and moves
the record to `declared`. An S3 Vectors index has no alias to repoint and therefore no revisions. A
geometry change on that backend is a new index with a new ordinal. The route answers 202.

The read alias and write alias derive from the ordinal and stay the same across revisions. The
service does not move an alias from the old concrete index to the new one.

### Retirement

`DELETE /indexes/vector-indexes/<index_id>` retires an index. It refuses a system index, accepts
only an `active` or `draining` index, and refuses while any active route lists the index as a
target or as its write index. It sets the status to `retired` and a `ttl` 90 days ahead, and it
answers 202. Retirement never deletes the record and does not delete the physical index.

### Reading

`GET /indexes/vector-indexes` accepts `status`, `backend`, `limit` and `cursor`. A `status` filter
queries `GSI1` by the status prefix. `backend` is always a filter applied after the page is read.
The response holds `items` and a `pagination` block with `nextCursor`, `hasMore` and `pageSize`.
`GET /indexes/vector-indexes/<index_id>` returns one record. The response flattens the placement
into `concreteIndex`, `readAlias`, `writeAlias`, `s3IndexName`, `shards` and `replicas`, and
derives `acceptsWrites` and `isReadable` from the status. The record also carries
`expectedModels`, the models the index expects vectors from. Writes do not check them.

### System declarations

The deployment seeds one record and one default route for each declaration in
`backend/src/indexes/infra/vector_mappings.py`. Declarations cover:

| Family | Backend | Dimension |
|---|---|---|
| Marengo 3.0 video visual, audio, transcript and multimodal segments | OpenSearch | 512 |
| Marengo 3.0 image visual assets and audio segments, and audio transcript segments | OpenSearch | 512 |
| Text assets | OpenSearch | 512 |
| DINOv2 video shot centroids | S3 Vectors | 384 |
| Speaker voiceprints per audio speaker turn | S3 Vectors | 256 |
| Marengo 3.5 video visual and audio segments | OpenSearch | 512 |

The routes of the DINOv2 and Marengo 3.5 declarations are not default routes, because each shares
its modality, representation and granularity with an earlier declaration. Every other declaration
has a default route.

The seeder is a custom resource whose function carries no layers. It takes its records from the
`Declarations` property, a single JSON string generated at synth from the same module the
provisioner uses, so that the registry cannot describe an index the provisioner does not create.
The property is a string because CloudFormation converts structured scalar properties to strings,
which would write a dimension as text. A change to the declarations changes the property and
runs the resource again; the `Version` property triggers a run for a change to the seeder code only.

- Records are written under the tenant `default`, in this order: vector indexes, vector routes,
  search indexes.
- Seeded indexes have status `active`, `is_system` true, provisioning mode `system`, creator
  `system` and version 1.
- A write uses the condition `attribute_not_exists(PK) OR version = 1`. A record that an operator
  changed (version above 1) is skipped, so a deploy does not revert a repointed route.
- A delete event is a no-op. A stack deletion keeps the records.
- A missing, malformed or wrongly typed `Declarations` property fails the resource.

The data plane stack creates the physical indexes of the declarations from the same constants. An
OpenSearch index is created with both aliases attached at creation. An S3 Vectors index is created
as a CloudFormation index resource in the vector bucket.

### Physical document mapping

An OpenSearch vector index created from a declaration uses a strict mapping, so an undeclared
field fails the write. The settings enable k-NN, set `ef_search` (512 by default), shards, replicas,
a refresh interval (5 seconds by default) and a total field limit of 200. The mapping metadata
describes the index, and the registry remains the source of truth. The mapping declares:

| Group | Fields |
|---|---|
| Vector | `embedding`, a `knn_vector` of the declared dimension with the declared method, engine, space type, `m` (16 by default) and `ef_construction` (256 by default) |
| Identity and lineage | `tenant_id`, `asset_id`, `representation_id`, `segment_id`, `embedding_set_id`, `source_uri`, `content_hash` |
| Taxonomy | `modality`, `embedding_representation`, `embedding_granularity`, `segmentation_method`, `segmentation_params` |
| Time | `start_ms`, `end_ms`, `duration_ms`, `start_seconds`, `end_seconds`, `start_timecode`, `end_timecode`, `frame_rate`, `frame_number` |
| Model | `model_id`, `model_version`, `model_provider`, `inference_provider`, `model_input_type`, `embedding_dimension` |
| Lifecycle | `status`, `is_latest_version`, `superseded_by`, `embedded_at`, `indexed_at`, `confidence` |
| Region | `bbox` with `x`, `y`, `w` and `h` |
| Pipeline | `pipeline_id`, `execution_id`, `node_id`, `node_run_id` |

`is_latest_version` is a `boolean` and `status` is a `keyword`, so that a term filter applies
before retrieval. The filter must run before retrieval because a k-NN query returns a fixed number
of neighbours, and removing a trashed or superseded row afterwards shrinks the page.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> declared: declare
    declared --> provisioning
    declared --> failed
    provisioning --> active
    provisioning --> failed
    active --> draining: cutover
    draining --> active
    active --> retired: retire
    draining --> retired: retire
    failed --> declared: retry
    failed --> retired
    retired --> [*]
    active --> declared: mint revision
    failed --> declared: mint revision
    provisioning --> declared: mint revision
    draining --> declared: mint revision
    retired --> declared: mint revision
```

The diagram shows the transitions the status model allows. Retry and minting a revision return a
record to `declared`, and minting a revision does so from any status, including `retired`.

| Status | Accepts writes | `isReadable` | Meaning |
|---|---|---|---|
| `declared` | No | No | Declared, physical index not created. |
| `provisioning` | No | No | Being created. |
| `active` | Yes | Yes | Exists and accepts writes. |
| `draining` | No | Yes | Exists and answers reads but accepts no writes, for the old revision during a cutover. |
| `retired` | No | No | Terminal. An ordinal is never reused. |
| `failed` | No | No | Provisioning failed. |

The route layer applies two transitions: minting a revision, which sets `declared` from any status
without checking the transition table, and retirement, which checks the table. No code in the
service applies the other transitions. Seeded records start in `active`.

Queries do not consult the index status: a route that targets an index in any status is queried.
Only the `isReadable` field of the index response derives from the status.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /indexes/vector-indexes` | `platform.indexes:read` | 200 |
| `POST /indexes/vector-indexes` | `platform.indexes:manage` | 201 |
| `GET /indexes/vector-indexes/<index_id>` | `platform.indexes:read` | 200 |
| `PATCH /indexes/vector-indexes/<index_id>` | `platform.indexes:manage` | 200 |
| `POST /indexes/vector-indexes/<index_id>/revisions` | `platform.indexes:manage` | 202 |
| `DELETE /indexes/vector-indexes/<index_id>` | `platform.indexes:manage` | 202 |

The records are stored under the keys listed in [overview](overview.md#data-model). The full
request and response shapes are in [API](api.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `VALIDATION_ERROR` | The slug disagrees with its taxonomy, the backend cannot express the metric, a `PATCH` names no field, the revision route targets a backend without revisions, the index status is not retirable, or the `limit` query parameter is not a positive integer. |
| 400 | `BAD_REQUEST` | The body fails validation, or the backend name is neither `opensearch` nor `s3_vector`. |
| 403 | `FORBIDDEN` | The caller lacks the permission, or the index is a system index and cannot be retired. |
| 404 | `NOT_FOUND` | No index record has the identifier for the tenant. |
| 409 | `CONFLICT` | The `version` does not match, the identifier exists, or an active route still targets the index. |

## Limits

| Limit | Value |
|---|---|
| Dimension | 1 to 4096 |
| Shards at declaration | 1 to 64 |
| Replicas | 0 to 8 |
| Slug length | 3 to 120 characters |
| Name length | 3 to 200 characters |
| Description length | 2,000 characters |
| Embedding space length | 64 characters |
| Total fields of an OpenSearch vector index | 200 |
| Ordinals reserved for system declarations | 100 |
| Retention of a retired record | 90 days |

## Related

- [Overview](overview.md)
- [Vector routes](vector-routes.md)
- [Vector data](vector-data.md)
- [Search indexes](search-indexes.md)
- [Architecture](architecture.md)
- [API](api.md)
