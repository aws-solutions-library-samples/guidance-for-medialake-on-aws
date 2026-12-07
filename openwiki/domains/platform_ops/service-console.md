---
type: Domain Topic
title: Platform Ops service consoles
description: How the OpenSearch, Neptune and S3 Vectors consoles run presets and queries, which commands the guard refuses, and how each command is audited.
status: draft
owners:
- media-platform
sources:
- id: opensearch-routes
  title: backend/src/platform_ops/api/routes/opensearch.py
  resource: ../../../backend/src/platform_ops/api/routes/opensearch.py
- id: neptune-routes
  title: backend/src/platform_ops/api/routes/neptune.py
  resource: ../../../backend/src/platform_ops/api/routes/neptune.py
- id: s3vectors-routes
  title: backend/src/platform_ops/api/routes/s3vectors.py
  resource: ../../../backend/src/platform_ops/api/routes/s3vectors.py
- id: opensearch-console
  title: backend/src/platform_ops/api/services/opensearch_console.py
  resource: ../../../backend/src/platform_ops/api/services/opensearch_console.py
- id: neptune-console
  title: backend/src/platform_ops/api/services/neptune_console.py
  resource: ../../../backend/src/platform_ops/api/services/neptune_console.py
- id: s3vectors-console
  title: backend/src/platform_ops/api/services/s3vectors_console.py
  resource: ../../../backend/src/platform_ops/api/services/s3vectors_console.py
- id: command-guard
  title: backend/src/platform_ops/api/services/command_guard.py
  resource: ../../../backend/src/platform_ops/api/services/command_guard.py
- id: console-audit
  title: backend/src/platform_ops/api/services/audit.py
  resource: ../../../backend/src/platform_ops/api/services/audit.py
- id: console-auth
  title: backend/src/platform_ops/api/auth.py
  resource: ../../../backend/src/platform_ops/api/auth.py
- id: console-models
  title: backend/src/platform_ops/api/models.py
  resource: ../../../backend/src/platform_ops/api/models.py
- id: console-stack
  title: infra/stacks/platform_console_service_stack.py
  resource: ../../../infra/stacks/platform_console_service_stack.py
---

# Platform Ops service consoles

## Overview

Three consoles let a platform administrator look inside the data stores. Each has a health
summary, a list of preset diagnostic tools and a way to run one tool.

| Service | Free-form command | Guard |
|---|---|---|
| OpenSearch | A REST request, as in Dev Tools. | The command guard, and the read-only role. |
| Neptune | An openCypher query. | The command guard, and the read-only role. |
| S3 Vectors | A bounded nearest-neighbour query. | None needed: the service has no mutating call. |

The consoles use `platform.console`, which is separate from `platform.observability`, so that the
failed-message inbox can be granted without a shell. Every route calls `require_platform_admin`.
That check passes only for `platform.console:read`, `platform.console:execute`,
`platform.console:*` or `platform:*`. Responses carry raw upstream keys, with no case conversion.

## Rules and behaviour

### Result envelope

A preset returns `{ok, tookMs, result}`. A free-form OpenSearch request returns `ok`, `status`,
`tookMs`, `response` and `error`. The Neptune calls and the S3 Vectors query report an upstream
error as `ok` false with the error text, and the status code where one exists, instead of
raising, so the console renders it as Dev Tools does. The OpenSearch and S3 Vectors presets do
not catch upstream errors, so a failed call there raises and the shared handler answers.
A `result` or `response` value over 200,000 serialized characters is replaced by
`{truncated, sizeChars, preview}`, where the preview holds the first 200,000 characters.
Error text is the exception type and the first 300 characters of the message. A Neptune client
error returns the first 500 characters of its message.

### Command audit

Every OpenSearch and Neptune command, and every preset and S3 Vectors query, records one
`ServiceConsoleCommandExecuted` event through `record_command`. The event holds the service, the
command type (`preset` or `query`), a summary of at most 500 characters, the outcome
(`executed`, `rejected` or `error`), the duration and whether the command was a mutation. The
event never holds a response body.

A command that raises before it produces a result records no event. This covers an unknown
preset tool, a missing preset parameter, a failed OpenSearch or S3 Vectors preset call, and an
S3 Vectors query with a missing argument. A Neptune preset that returns an upstream error
records `error`. An OpenSearch or S3 Vectors preset that returns a result records `executed`.

### OpenSearch

The console client is signed with SigV4 and imported when first used, so that the observability
routes in the same function do not load it.

**Health.** `health_summary` reads the cluster health and statistics. It returns the band
resolved from the cluster colour (`green` is `healthy`, `yellow` is `degraded`, `red` is `error`),
the raw status and metrics: node counts, shard counts, index count, document count and store
size in bytes. A failure returns `status` `unavailable` with the error.

**Presets.**

| Tool | Parameter | Reads |
|---|---|---|
| `cluster_health` | | Cluster health. |
| `list_indexes` | | Every index with health, status, document count, store size and creation date. |
| `document_count` | `index` | The count of one index or pattern. |
| `cluster_stats` | | Cluster-wide totals. |
| `node_stats` | | JVM, OS and file system statistics per node. |
| `index_mapping` | `index` | The mapping of one index. |
| `knn_stats` | | The k-NN plugin statistics. |
| `knn_indexes` | | Every `vec-osm-*` index. |
| `knn_index_stats` | `index` | Statistics, settings and mapping of one vector index or alias. |

An unknown tool answers `404`. A missing required parameter answers `400`.

**Free-form requests.** The request has a `method` of 3 to 7 characters, which must be `GET`,
`HEAD`, `POST`, `PUT`, `DELETE` or `PATCH` after trimming and upper-casing, a `path` of 1 to
2,000 characters, and an optional `body`. The `body` is a JSON value or an NDJSON string.

`normalize_os_path` strips leading slashes and rejects an absolute URL, a path that starts with
`//`, and a `..` segment. A rejected path answers `400`.

`classify_opensearch_request` then classifies the request:

| Request | Classification |
|---|---|
| `GET`, `HEAD` | Read. |
| `PUT`, `DELETE`, `PATCH` | Mutation. |
| `POST` to a path with a write segment such as `_bulk`, `_doc`, `_update`, `_delete_by_query`, `_reindex`, `_settings`, `_mapping`, `_aliases`, `_snapshot`, `_security`, `_plugins`, `_scripts` or `_cluster` | Mutation. |
| `POST` to a read endpoint such as `_search`, `_count`, `_msearch`, `_mget`, `_analyze`, `_field_caps`, `_explain`, `_validate`, `_search_shards`, `_rank_eval` or `_terms_enum` | Read. |
| Any other `POST` | Mutation, because it could create a document. |

The write segments are checked before the read endpoints, so a path with both is a mutation.
Any other method is a mutation. A mutation is refused with `403` and an `outcome` of `rejected`
unless `PLATFORM_CONSOLE_ALLOW_MUTATIONS` is `true`.

### Neptune

**Configuration.** `NEPTUNE_ENDPOINT` names the cluster's read endpoint, and `NEPTUNE_PORT`
defaults to `8182`. Every call opens an asynchronous client, runs the query and closes the
client. With no endpoint, `health_summary` returns the band `unknown` and the lifecycle
`not_configured`.

**Health.** The probe counts the caller's tenant's nodes and edges, which proves connectivity
and shows the counts. It returns `healthy` with the counts, the endpoint, the port and the probe
time, or `error` with the error text. An empty tenant becomes the `platform` sentinel.

**Presets.** All three are tenant-scoped openCypher.

| Tool | Reads |
|---|---|
| `graph_summary` | Node and relationship counts. |
| `node_count` | The node count. |
| `label_counts` | Node counts per label. |

`POST /platform/services/neptune/tools/{toolId}` returns the health summary instead of running
the tool when Neptune is not configured. An unknown tool answers `404`.

**Free-form queries.** The request holds `query` of 1 to 20,000 characters, optional
`parameters` and `crossTenant`, false by default. The route checks, in order:

1. With no configured Neptune, it answers `403`.
2. `crossTenant` requires a console write scope, meaning `platform.console:execute`,
   `platform.console:*` or `platform:*`. The route then passes no tenant, and `execute_query`
   substitutes the `platform` sentinel tenant. Without that scope the route answers `403`.
3. `classify_neptune_query` removes comments and string literals, upper-cases the query, and
   searches for the whole words `CREATE`, `MERGE`, `DELETE`, `SET`, `REMOVE`, `DETACH` or `DROP`.
   A match is a mutation. With mutations disabled, the route records a `rejected` event and
   answers `403`.

`execute_query` maps a tenant isolation error to `statusCode` 400 and a Neptune client error to
its own status code. Other failures return `statusCode` null.

### S3 Vectors

The console addresses one bucket, named by `S3_VECTOR_BUCKET_NAME`. A caller cannot name a
bucket. Without the variable, a request answers `400` with the variable's name. The service
exposes only list, describe, sample and query calls, so there is no classification and no flag.

**Health.** The summary resolves the bucket and lists its indexes. It returns `healthy` with the
bucket name, its ARN and the index count, or `unknown` with `status` `unavailable` and the error.

**Presets.**

| Tool | Parameter | Reads |
|---|---|---|
| `list_indexes` | | Every index, following pagination in pages of 100. |
| `describe_index` | `index` | Dimension, distance metric, data type and non-filterable metadata keys. |
| `sample_vectors` | `index` | One page of at most 100 keys with metadata. |
| `bucket_summary` | | The bucket and its index count. |

`GET /platform/services/s3vectors/indexes` returns the bucket and its indexes, and
`GET /platform/services/s3vectors/indexes/{index}` returns one index's geometry.

**Query.** `POST /platform/services/s3vectors/query` takes `index`, `topK` of 1 to 100
(default 10), a `key` or a `vector`, and an optional `filter` in the S3 Vectors filter syntax.
The query needs a `key` or a non-empty `vector`. A `key` fetches that vector from the index and
queries with it. The `topK` is clamped to 1 to 100. The result holds the index, the effective
`topK`, `queriedKey` and the matching vectors with metadata and distance. A missing key, a key
whose vector has no `float32` data and a missing argument answer `400`. An upstream failure
returns `ok` false.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/platform/services/{service}/health` | `platform.console:read` |
| `GET` `/platform/services/{service}/tools` | `platform.console:read` |
| `POST` `/platform/services/{service}/tools/{toolId}` | `platform.console:execute` |
| `POST /platform/services/opensearch/query` | `platform.console:execute` |
| `POST /platform/services/neptune/query` | `platform.console:execute` |
| `POST /platform/services/s3vectors/query` | `platform.console:execute` |
| `GET /platform/services/s3vectors/indexes` and `.../indexes/{index}` | `platform.console:read` |

`{service}` is `opensearch`, `neptune` or `s3vectors`. See [API](api.md).

The API function runs on the data plane's console role, in the VPC. The role has read-only access
to OpenSearch and Neptune and, for S3 Vectors, only `GetVectorBucket`, `ListIndexes`, `GetIndex`,
`ListVectors`, `GetVectors` and `QueryVectors` on the one bucket. `ListVectorBuckets` is not
granted.

## Errors

| Status | Cause |
|---|---|
| `400` | A validation failure, an unsafe OpenSearch path, a missing preset parameter, or a missing S3 Vectors argument or bucket setting. |
| `403` | Not a platform administrator, Neptune not configured, a cross-tenant query without a write scope, or a mutation while mutations are disabled. |
| `404` | An unknown preset tool. |

## Limits

| Limit | Value |
|---|---|
| Result size | 200,000 characters. |
| Neptune query | 20,000 characters. |
| OpenSearch path | 2,000 characters. |
| Audit summary | 500 characters. |
| S3 Vectors `topK` | 100. |
| S3 Vectors sample | 100 vectors. |

## Related

- [Overview](overview.md)
- [Health observability](health.md)
