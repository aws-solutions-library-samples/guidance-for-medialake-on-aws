---
type: Domain Topic
title: Search indexes
description: How the Indexes service records a search index, provisions and removes its physical index asynchronously, and moves it between lifecycle statuses.
status: draft
owners:
- media-platform
sources:
- id: indexes-api-models
  title: backend/src/indexes/api/models.py
  resource: ../../../backend/src/indexes/api/models.py
- id: indexes-search-routes
  title: backend/src/indexes/api/routes
  resource: ../../../backend/src/indexes/api/routes
- id: indexes-domain-models
  title: backend/src/indexes/domain/models.py
  resource: ../../../backend/src/indexes/domain/models.py
- id: indexes-domain-validation
  title: backend/src/indexes/domain/validation.py
  resource: ../../../backend/src/indexes/domain/validation.py
- id: indexes-repositories
  title: backend/src/indexes/infra/repositories.py
  resource: ../../../backend/src/indexes/infra/repositories.py
- id: indexes-create-worker
  title: backend/src/indexes/workers/create_search_index/handler.py
  resource: ../../../backend/src/indexes/workers/create_search_index/handler.py
- id: indexes-delete-worker
  title: backend/src/indexes/workers/delete_search_index/handler.py
  resource: ../../../backend/src/indexes/workers/delete_search_index/handler.py
- id: indexes-bootstrap-worker
  title: backend/src/indexes/workers/bootstrap_indexes/handler.py
  resource: ../../../backend/src/indexes/workers/bootstrap_indexes/handler.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Search indexes

## Overview

A search index record describes one OpenSearch keyword index, one OpenSearch vector index or one
S3 Vectors index that an administrator manages through the API. The record is stored in the
`config` table. The API changes the record and publishes an event, and a worker reacts to the
event by creating or deleting the physical index and by recording the outcome on the record.

The service also seeds system records that describe the asset, segment and entity search
projections. The query path resolves those projections from constants and does not read the
records, so the records describe the projections and do not control them. The API refuses to
delete a system record and allows its update, activation and deactivation.

## Rules and behaviour

### Creation

- `POST /indexes/search-indexes` generates the identifier `sidx-{id}` and stores the record with
  status `pending`, version 1, provisioning mode `admin`, and `is_system` and `is_default` false.
  A conditional write refuses a duplicate identifier.
- The request carries `name`, `indexType` (`keyword` or `vector`), `storageBackend`
  (`opensearch` or `s3_vector`), an optional `description`, and a configuration block that
  matches the type. A keyword index requires `keywordConfig.schemaId`. A vector index requires
  `vectorConfig` with `dimensions`, `similarityMetric` (`l2`, `cosine` or `euclidean`) and
  `modality` (`video`, `image`, `audio` or `text`). `schemaVersion`, `analyzerType`, `modelId`
  and `modelVersion` are stored and not interpreted.
- Before the write, the route builds the candidate physical name from the tenant, the type and
  the first 18 characters of the identifier, and rejects a name that starts with `sys-` or
  contains `-sys-`. The `sys` segment is reserved for system indexes.
- After the write, the route publishes `SearchIndexCreateRequested` and answers 202 with the
  record. The route does not check whether the event reached the bus, so a record can remain
  `pending` when publishing fails.

### Provisioning

The create worker reads the record, returns without action when the status is not `pending`, and
moves the record to `creating` with a version check. When that transition fails, for example on a
version conflict, the worker logs the error and returns: the record stays `pending`, no event is
published and nothing retries it. Otherwise it provisions the physical index named
`{tenantId}-{indexType}-{first 18 characters of the identifier}`:

| Backend and type | Physical index |
|---|---|
| `opensearch`, `keyword` | An index with one shard, one replica and the properties from `keyword_config.fieldMappings`. The create request does not accept `fieldMappings`, so an index created through the API has no declared properties. |
| `opensearch`, `vector` | A k-NN index with one shard and one replica. The `embedding` field is a `knn_vector` of the configured dimension (1024 when absent) using the HNSW method on the Faiss engine, with `ef_construction` 256, `m` 16 and `ef_search` 512. The create request does not accept `hnswConfig`, so an index created through the API always uses these values. The space type is `cosinesimil` for `cosine` and `l2` for `l2`, `euclidean` and an absent metric. |
| `s3_vector` | An S3 Vectors index in the vector bucket with the configured dimension, data type `float32` and distance metric `cosine` or `euclidean`. |

The OpenSearch vector index declares `asset_id`, `representation_id`, `modality`,
`embedding_option`, `model_id`, `model_version`, `status` and `segment_id` as `keyword`, `start_ms`
and `end_ms` as `long`, and `is_latest_version` as `boolean`, so that term filters and range
filters match instead of falling to dynamic mapping. For an S3 Vectors index, the worker also
records the index in the runtime resource registry so that the teardown sweeper removes it before
the vector bucket. A failure to register is logged and does not fail the index.

On success the worker sets the status to `active`, stores `physical_index_name` and
`provisioned_at`, and publishes `SearchIndexCreated`. On an error it sets the status to `failed`,
stores `error_message` and publishes `SearchIndexFailed`. A failed index has no transition back
to `pending` through the API.

The OpenSearch rows depend on the `vectors` category role, whose index pattern is `vec-osm-*`.
The physical name above does not match that pattern, so OpenSearch can refuse the creation of an
OpenSearch-backed search index made through the API, and the record then ends `failed`.

### Stored fields

Besides the request fields, a search index record stores `physical_index_name` (set on success),
`provisioned_at` (set on success) and `error_message` (set on failure), together with the status,
version and the system and default flags.

### Update, activation and deactivation

- `PUT /indexes/search-indexes/<index_id>` changes `name` (3 to 200 characters) and `description`
  with optimistic concurrency. The request must carry the current `version`. The update does not
  check the status, does not refuse a system record and publishes no event.
- `POST /indexes/search-indexes/<index_id>/activate` accepts only a `deactivated` index and
  `POST /indexes/search-indexes/<index_id>/deactivate` accepts only an `active` index. Each
  changes the status with a version check, publishes `SearchIndexActivated` or
  `SearchIndexDeactivated`, and answers 200. Neither touches the physical index.

### Deletion

- `DELETE /indexes/search-indexes/<index_id>` refuses a system record, and accepts only an
  `active` or `deactivated` index. It moves the record to `deleting`, publishes
  `SearchIndexDeleteRequested` and answers 202.
- The delete worker returns without action unless the status is `deleting`. It deletes the
  physical index, ignoring a missing OpenSearch index, and removes the runtime resource row of an
  S3 Vectors index. It then sets the status to `deleted` with a `ttl` 30 days ahead and publishes
  `SearchIndexDeleted`. When the physical deletion raises, the record stays `deleting` and the
  rule retries the invocation twice.

### Reading

- `GET /indexes/search-indexes/<index_id>` returns the full record: identifier, name, description,
  type, backend, provisioning mode, status, `isSystem`, `isDefault`, the two configuration blocks,
  version, and creation and update attribution. The physical index name is not part of the
  response.
- `GET /indexes/search-indexes` returns a summary of each record without the configuration
  blocks. It accepts `indexType`, `status`, `storageBackend`, `limit` and `cursor`. A request with
  `indexType` queries `GSI1`, and adds a `begins_with` condition on the status when `status` is
  also present. A request without `indexType` queries the tenant partition and filters on the
  status. `storageBackend` is always a filter. A filter applies after the page is read, so a page
  can hold fewer items than `limit`. A cursor that cannot be decoded is ignored.

### System search indexes

The seeder writes one record per search projection, with the projection name as the identifier,
type `keyword`, backend `opensearch`, `is_system` and `is_default` true, status `active`, and the
revision index as `physical_index_name`. The record names the revision index and not an alias,
because an alias can move. The name and description come from the projection declaration. The
seeder does not overwrite a record whose version is above 1.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending: create
    pending --> creating: create worker
    creating --> active: provisioned
    creating --> failed: provisioning error
    active --> deactivated: deactivate
    deactivated --> active: activate
    active --> deleting: delete
    deactivated --> deleting: delete
    deleting --> deleted: delete worker
    deleted --> [*]
```

The diagram shows the statuses of a search index and the actions that move a record between them.

| Status | Meaning | Left by |
|---|---|---|
| `pending` | Recorded, physical index not created. | The create worker, when its move to `creating` succeeds. |
| `creating` | The create worker is provisioning the physical index. | The create worker. |
| `active` | The physical index exists. | Deactivate or delete. |
| `failed` | Provisioning raised an error. The message is on the record. | No action in the service. |
| `deactivated` | Switched off by an administrator. | Activate or delete. |
| `deleting` | The delete worker is removing the physical index. | The delete worker. |
| `deleted` | The record is retained until its time-to-live expires. | Expiry. |

The domain model declares a transition table that also allows `failed` to return to `pending`, and
a validation function for it. No route or worker calls that function, so the transitions above are
the ones the code applies.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /indexes/search-indexes` | `search:read` | 200 with a paginated list |
| `POST /indexes/search-indexes` | `search:update` | 202 |
| `GET /indexes/search-indexes/<index_id>` | `search:read` | 200 |
| `PUT /indexes/search-indexes/<index_id>` | `search:update` | 200 |
| `DELETE /indexes/search-indexes/<index_id>` | `search:update` | 202 |
| `POST /indexes/search-indexes/<index_id>/activate` | `search:update` | 200 |
| `POST /indexes/search-indexes/<index_id>/deactivate` | `search:update` | 200 |

The events are `SearchIndexCreateRequested`, `SearchIndexCreated`, `SearchIndexFailed`,
`SearchIndexActivated`, `SearchIndexDeactivated`, `SearchIndexDeleteRequested` and
`SearchIndexDeleted`. See [events](events.md). The full request and response shapes are in
[API](api.md).

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `BAD_REQUEST` | The body fails validation (a name outside 3 to 200 characters, a missing configuration block for the type, or a value outside the enumerations), the status does not allow the action (delete, activate or deactivate), or the candidate physical name contains the reserved `sys` segment. |
| 400 | `VALIDATION_ERROR` | The `limit` query parameter is not a positive integer. |
| 403 | `FORBIDDEN` | The index is a system index and cannot be deleted. |
| 404 | `NOT_FOUND` | No record has the identifier for the tenant. |
| 409 | `CONFLICT` | The `version` in the request does not match the stored record, or the identifier already exists. |

## Limits

| Limit | Value |
|---|---|
| Name length | 3 to 200 characters |
| Description length on create | 2,000 characters |
| Vector dimensions | 1 to 4096 |
| List page size | 50 by default, at most 100 |
| Retention of a deleted record | 30 days |
| Retries of a worker invocation by the rule | 2 |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Vector indexes](vector-indexes.md)
