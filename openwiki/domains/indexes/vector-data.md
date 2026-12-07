---
type: Domain Topic
title: Vector data
description: How the Indexes service writes, deletes and queries embedding vectors through a route alias, how it validates a batch, and how tenants are kept apart in a shared index.
status: draft
owners:
- media-platform
sources:
- id: indexes-vector-data-route
  title: backend/src/indexes/api/routes/vector_data.py
  resource: ../../../backend/src/indexes/api/routes/vector_data.py
- id: indexes-api-models
  title: backend/src/indexes/api/models.py
  resource: ../../../backend/src/indexes/api/models.py
- id: indexes-vector-store
  title: backend/src/indexes/infra/vector_store.py
  resource: ../../../backend/src/indexes/infra/vector_store.py
- id: indexes-vectors-domain
  title: backend/src/indexes/domain/vectors.py
  resource: ../../../backend/src/indexes/domain/vectors.py
- id: indexes-temporal
  title: backend/src/indexes/domain/temporal.py
  resource: ../../../backend/src/indexes/domain/temporal.py
- id: indexes-vector-mappings
  title: backend/src/indexes/infra/vector_mappings.py
  resource: ../../../backend/src/indexes/infra/vector_mappings.py
- id: indexes-service-construct
  title: infra/constructs/domain/index_service.py
  resource: ../../../infra/constructs/domain/index_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Vector data

## Overview

The Indexes service is the single write path for embedding vectors and the service that answers
nearest-neighbour queries over them. Pipeline nodes and Search call three routes under
`/indexes/vector-routes/<alias>`. The API function assumes the `vectors` OpenSearch category role
for OpenSearch calls, and its own execution role holds the S3 Vectors data-plane actions. A caller
names a route alias and no backend, so moving an index between backends is a change to a route's
target.

## Rules and behaviour

### Writing

`POST /indexes/vector-routes/<alias>/vectors` requires `platform.indexes:write`. The body carries
`vectors`, a list of 1 to 500 items. Each item has a `key` (1 to 1,024 characters), a `vector` of
1 to 4,096 finite numbers, and optional `metadata` and `nonFilterableMetadata` objects. The route
applies these steps in order and writes nothing when a step fails:

1. Find the active route with the alias.
2. Take the write target: the target whose `index_id` equals `write_index_id`. A route without a
   write index, without a target for it, or with several targets for it fails.
3. Require the target's index record to have the status `active`.
4. Split the metadata. The keys `embedded_at`, `pipeline_id`, `execution_id`, `node_run_id` and
   `job_id` are provenance and are never filterable. Every other key is filterable, and a key with
   a `null` value is dropped. On an S3 Vectors target, the JSON encoding of the filterable half
   must not exceed 2,048 bytes.
5. Require every vector's length to equal the index's declared dimension.
6. Set `embedded_at` to the current time on every vector that does not carry it.
7. Write to the target's write address.

The filterable keys that queries narrow by are `asset_id`, `modality`, `representation_id`,
`start_ms`, `end_ms`, `model_id`, `model_version`, `segment_id`, `status` and `is_latest_version`.
The OpenSearch mapping declares each of these keys explicitly as `keyword`, `long` or `boolean`,
so that term and range filters match.

| Backend | Write behaviour |
|---|---|
| OpenSearch | The service checks that the index exists, that `embedding` is a `knn_vector` and that its dimension equals the vectors'. It then sends `_bulk` index actions in batches of 500. The document identifier is the vector key, so a write with the same key replaces the document. A bulk response with item errors fails the request with the first reason. |
| S3 Vectors | The service sends `PutVectors` in batches of 500 with data type `float32`. The key is the vector identity, and both metadata halves go into one metadata map. |

The existence check refuses to write to a missing index, which OpenSearch would otherwise create
with a dynamic mapping that maps a float array as a plain `float`. The write, count and delete
calls to OpenSearch have a 25-second request timeout.

The response carries `alias`, `routeId`, `indexId`, `writeTarget` and `written`.

### Deleting

`DELETE /indexes/vector-routes/<alias>/vectors?assetId=<asset id>` requires
`platform.indexes:write`. The `assetId` parameter is required, because a delete without it would
empty the index. The route resolves the same write target and applies the same active-status check
as a write. The delete addresses the target's read address.

| Backend | Delete behaviour |
|---|---|
| OpenSearch | The service counts documents with a `term` on `asset_id` and returns 0 when none exists. Otherwise it runs `_delete_by_query` with a refresh and with version conflicts ignored. |
| S3 Vectors | The service lists the index in pages of 500 and deletes the keys that equal the asset identifier or start with the asset identifier followed by `#`. `ListVectors` accepts no prefix, so the cost grows with the size of the index. |

The response carries `alias`, `routeId`, `indexId`, `assetId` and `deleted`.

### Querying

`POST /indexes/vector-routes/<alias>/query` requires `platform.indexes:read`. A query is a read
and a POST only because its body carries the vector. The body carries `vector` (at least one
number), `k` (1 to 200, default 10) and `assetIds` (at most 100 identifiers). The caller embeds the
query: the route takes a vector and never text.

- A route with no targets fails.
- The query vector's length must equal the route's `dimension`. A mismatched width matches nothing
  in OpenSearch without an error, so the route refuses it before the backend call.
- The route's strategy picks the targets: the first target in the list for `single`, and every
  target for the fan-out strategies. See [vector routes](vector-routes.md#query-strategies).
- The query path does not skip `write_only` targets. A selected target without a read address
  makes the query fail with 409, so a queried route needs a readable first target (`single`) or
  only readable targets (fan-out).
- The service queries the read address of each target, which makes a cutover invisible to callers.
- A target's `weight` multiplies the scores it returns. The results of all targets are merged by
  the highest score per key, sorted by descending score and cut to `k`.
- OpenSearch targets run a k-NN query with `size` and `k` equal to the requested `k`. A boolean
  filter inside the query holds a `term` on `tenant_id` and, when asset identifiers are supplied, a
  `terms` on `asset_id`. The filter applies inside the k-NN query, so it narrows the candidates before the top `k` is
  taken. The response excludes the stored vector.
- S3 Vectors targets run `QueryVectors` with `topK` equal to `k`, a filter on `tenant_id`, and a
  filter on `asset_id` when exactly one identifier is supplied. With several identifiers, the
  service filters the returned vectors afterwards, so the result can hold fewer than `k` hits.
  S3 Vectors reports a distance, and the service converts it to `1 - distance`, so that a higher
  score means nearer on both backends.

Each hit carries `key`, `score`, `assetId`, `segmentId`, `representationId`, `startMs`, `endMs`,
`startSeconds`, `endSeconds`, `representation`, `modality`, `granularity` and `indexId`. A missing
time bound stays `null`, which is different from a clip of length zero. `representation` is the
taxonomy value stored on the document, for example `text`, and not the provider's own term.

The response carries `alias`, `routeId`, `strategy`, `dimension` and `hits`.

### Tenant isolation

A route and its indexes are records of one tenant, so an alias always resolves within the caller's
tenant. Isolation inside a shared physical index depends on the `tenant_id` field of the stored
documents:

- The query filters on `tenant_id` in both backends.
- The write route does not set `tenant_id`. The `store-embeddings` node sets it from its execution
  context and treats it as a reserved key. A producer that omits it writes vectors that no query
  returns.
- The delete route filters on `asset_id` and not on `tenant_id`.

### Key and time conventions

The write route stores a key exactly as the caller sends it. The domain layer defines the
conventions that producers follow. No route in the service calls the helpers named here
(`build_vector_key`, `normalize_temporal` and `document_id`); the pipeline nodes implement the
same rules:

- The key is the identity of a vector. Both backends replace the entry of an existing key, so a
  re-embed that reproduces the same key replaces the old vector and any other key leaves a
  duplicate.
- The `build_vector_key` helper builds
  `{asset_id}#rep:{representation_id}#set:{embedding_set_id}#seg:{start_ms}-{end_ms}#unit:{segment_id}#opt:{embedding_option}`,
  and omits each part that is not supplied. The asset identifier is always the prefix, because a
  delete on S3 Vectors is a prefix sweep. A range with only one bound is omitted. An inverted range
  or an empty asset identifier raises an error. The embedding option is lowercased.
- The `document_id` helper in `vector_mappings.py` builds a second format with `#gran:`, `#kind:`
  and `#model:` parts. No route calls it.
- Integer milliseconds are the canonical time. `normalize_temporal` accepts each bound as
  milliseconds, seconds or a timecode, and always computes the duration and the seconds fields. It
  computes timecodes only when a frame rate is known. A bound supplied in several encodings must
  agree within one millisecond, and a conflict is an error. A
  whole-asset vector starts at 0 and ends at the asset duration when it is known, and the end is
  omitted otherwise. A segment needs both bounds. A frame needs equal bounds. A timecode requires a
  frame rate, and drop-frame notation is refused.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `POST /indexes/vector-routes/<alias>/vectors` | `platform.indexes:write` | 200 |
| `DELETE /indexes/vector-routes/<alias>/vectors` | `platform.indexes:write` | 200 |
| `POST /indexes/vector-routes/<alias>/query` | `platform.indexes:read` | 200 |

The query route requires the read permission and not the write permission. See [API](api.md) for the request and response shapes and
[vector routes](vector-routes.md) for the route record.

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `BAD_REQUEST` | The body fails validation (an empty or oversized `vectors` list, a key or vector outside its length, a non-finite component, `k` outside 1 to 200, or more than 100 asset identifiers), or no active route has the alias. |
| 400 | `VALIDATION_ERROR` | The `assetId` parameter of a delete is missing. |
| 403 | `FORBIDDEN` | The caller lacks the permission. |
| 409 | `CONFLICT` | The route has no single write target, the target index is not `active`, a route queried has no targets, a target has no address for the operation or a role that forbids it, the OpenSearch index is missing, lacks a `knn_vector` mapping or has another dimension, or a bulk write reports item errors. An error raised by S3 Vectors or by an OpenSearch transport call is not wrapped and returns the status the shared exception handler maps for it, or 500. |
| 422 | `UNPROCESSABLE_ENTITY` | Filterable metadata on S3 Vectors exceeds 2,048 bytes, a vector's length differs from the index dimension, or the query vector's length differs from the route's dimension. |

## Limits

| Limit | Value |
|---|---|
| Vectors per write request | 500 |
| Vectors per backend call | 500 |
| Vector key length | 1 to 1,024 characters |
| Vector length | 1 to 4,096 numbers |
| Filterable metadata per vector on S3 Vectors | 2,048 bytes |
| Neighbours per query | 1 to 200, default 10 |
| Asset identifiers per query | 100 |
| S3 Vectors list page in a delete | 500 keys |
| OpenSearch request timeout for writes, counts and deletes | 25 seconds |

## Related

- [Overview](overview.md)
- [Vector routes](vector-routes.md)
- [Vector indexes](vector-indexes.md)
- [API](api.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
