---
type: Domain Topic
title: Models invocation history
description: The three tiers that hold invocation records, the stream consumers that feed them,
  the read route that ladders across them, and cold-tier retention.
status: draft
owners:
- media-platform
sources:
- id: list-invocation-history
  title: backend/src/models/api/routes/list-invocation-history.ts
  resource: ../../../backend/src/models/api/routes/list-invocation-history.ts
- id: invocations-projector
  title: backend/src/models/workers/invocations_projector/handler.py
  resource: ../../../backend/src/models/workers/invocations_projector/handler.py
- id: invocations-archiver
  title: backend/src/models/workers/invocations_archiver
  resource: ../../../backend/src/models/workers/invocations_archiver
- id: invocations-indexer
  title: backend/src/models/workers/invocations_indexer
  resource: ../../../backend/src/models/workers/invocations_indexer
- id: invocation-search
  title: backend/src/models/infra/invocation-search.ts
  resource: ../../../backend/src/models/infra/invocation-search.ts
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
- id: models-stack
  title: infra/stacks/models_service_stack.py
  resource: ../../../infra/stacks/models_service_stack.py
---

# Models invocation history

## Overview

An invocation record is written to DynamoDB when the call finishes. Two stream consumers copy it
to the other tiers: an OpenSearch fast tier for recent history and an Iceberg cold tier for the
durable record. `GET` `/models/invocations` reads the tiers in order, cheapest first.

## Rules and behaviour

### Tiers

| Tier | Store | Content | Freshness |
|---|---|---|---|
| `hot` | DynamoDB `INV#` rows | The domain's own rows, kept for 7 days | Strongly consistent, so a caller sees the invocation it just made. |
| `recent` | OpenSearch | The conformed invocation fact, for the window of the index lifecycle | The index refreshes every 5 seconds. |
| `archive` | Iceberg on S3 Tables, queried through Athena | Every invocation, until cold retention removes it | Written after batching. |

### Write path

```mermaid
flowchart LR
  Inv[(ModelInvocations stream)] --> Proj[invocations_projector]
  Proj --> Q[invocations-archival queue]
  Q --> Arch[invocations_archiver]
  Arch --> Ice[(Iceberg table)]
  Inv --> Idx[invocations_indexer]
  Idx --> OS[(OpenSearch fast tier)]
  Ret[invocations_archiver.retention] --> Ice
  Read[archive_reader] --> Ice
```

The diagram shows two consumers of one stream and the retention and read functions that act on the
cold table.

- **Projector.** `invocations_projector` reads the table stream (batch 100, 3 retries, bisect on
  error, partial batch responses, failures to a dead-letter queue) and republishes each `INV#` row as
  a conformed invocation fact, `shared_utilities.invocation.InvocationFact`, on the
  `models-invocations-archival` queue. It skips `JOB#` rows, because a job is the mechanism of an
  invocation and the invocation row already exists. Projecting at the boundary keeps the cold
  schema independent of the table's own record shape.
- **Queue.** The queue holds messages for 14 days with a 6 minute visibility timeout. The stream
  keeps records for 24 hours, so the queue turns a long writer outage into a backlog instead of
  data loss.
- **Archiver.** `invocations_archiver` has reserved concurrency 1, because Iceberg accepts one
  commit at a time and two concurrent writers conflict with `ICEBERG_COMMIT_ERROR`. It takes batches
  of up to 1,000 messages with a window of 60 seconds and writes one merge per batch. Partial batch
  responses keep a bad message from blocking the rest.
- **Indexer.** `invocations_indexer` reads the same stream (batch 100, 3 retries, bisect on error,
  dead-letter queue) and writes to the invocations write alias in OpenSearch. Reading the same
  stream as the projector means the two tiers cannot disagree about what happened. The function
  runs in the VPC under the models OpenSearch role.
- **Skipped without a cold tier.** The archival path is created only when the stack has a cold
  tier. Without one the environment runs with the hot and search tiers only.

### Read path

`GET` `/models/invocations` reads the hot table, OpenSearch or the archive, by `tier`. Its query parameters
are `tier` (`hot` by default, `recent` or `archive`), `limit` (1 to 200, default 50), `cursor`,
`modelId`, `status`, `since` and `until`. A response carries the rows in one conformed shape on every
tier, with the status mapped to the shared vocabulary so a status filter behaves the same on each
rung. Unknown statuses pass through in uppercase.

| Tier requested | Behaviour |
|---|---|
| `hot` | Reads the DynamoDB rows of the tenant. |
| `recent` | Searches OpenSearch. The response `meta` carries `searchedTier`, `window` (for example `30d`), `total` and whether a cold query is available, so an empty page can offer the archive instead of reporting no history. A malformed cursor is a 400. |
| `archive` | Invokes the `archive_reader` Lambda, which queries Iceberg through Athena. When the archive is not enabled in the environment the route answers 501 `NOT_IMPLEMENTED`. |

The archive is a second, explicit request, so the common path does not pay Athena latency to
confirm that nothing is there. The API invokes the reader through one function name taken from the
`INVOCATIONS_ARCHIVE_READER_FUNCTION` environment variable and holds one narrow invoke grant, so it
cannot be asked to invoke an arbitrary ARN. The reader owns the identifier rules and literal
escaping for Athena, in Python.

### Retention

`invocations_archiver.retention` runs daily at 04:30 UTC. It deletes cold rows older than
`COLD_RETENTION_DAYS` with a predicate on the partition column, so Iceberg prunes to whole
partitions and the delete is metadata work. The function and its schedule exist even when
retention is 0, so enabling retention is a configuration change. A value of 0 disables deletion.
The deletion unit is the partition granularity (`hour`, `day` or `month`). S3 Tables record
expiration and Iceberg history table properties are not used, because the first is unavailable for
customer tables and the second stops S3 Tables snapshot maintenance for the whole table.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/models/invocations` | `models:read` |

## Errors

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 400 | `limit` is outside 1 to 200, `tier` is unknown, or the cursor is malformed. |
| `NOT_IMPLEMENTED` | 501 | The archive tier is not enabled in this environment. |

## Related

- [Data model](data-model.md)
- [Pricing and cost](pricing-and-cost.md)
- [Architecture](architecture.md)
