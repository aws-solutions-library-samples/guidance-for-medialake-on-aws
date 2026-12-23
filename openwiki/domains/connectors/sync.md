---
type: Domain Topic
title: Connector sync
description: How a full sync lists a connector's bucket with S3 Batch Operations, feeds the objects through a shared queue and consumer, records failures, and reports progress; and how a poll-shape connector's own worker runs and reports its sync instead.
status: draft
owners:
- media-platform
sources:
- id: manage-sync
  title: backend/src/connectors/api/routes/manage_sync.py
  resource: ../../../backend/src/connectors/api/routes/manage_sync.py
- id: sync-live
  title: backend/src/connectors/api/sync_live.py
  resource: ../../../backend/src/connectors/api/sync_live.py
- id: sync-engine
  title: backend/src/connectors/workers/sync/engine/handler.py
  resource: ../../../backend/src/connectors/workers/sync/engine/handler.py
- id: sync-intake
  title: backend/src/connectors/workers/sync/intake/handler.py
  resource: ../../../backend/src/connectors/workers/sync/intake/handler.py
- id: sync-processor
  title: backend/src/connectors/workers/sync/processor/handler.py
  resource: ../../../backend/src/connectors/workers/sync/processor/handler.py
- id: sync-relay
  title: backend/src/connectors/workers/sync/relay/handler.py
  resource: ../../../backend/src/connectors/workers/sync/relay/handler.py
- id: sync-retry
  title: backend/src/connectors/workers/sync/retry/handler.py
  resource: ../../../backend/src/connectors/workers/sync/retry/handler.py
- id: sync-completion
  title: backend/src/connectors/workers/sync/completion/handler.py
  resource: ../../../backend/src/connectors/workers/sync/completion/handler.py
- id: sync-intake-infra
  title: backend/src/connectors/infra/sync_intake.py
  resource: ../../../backend/src/connectors/infra/sync_intake.py
- id: sync-failures
  title: backend/src/connectors/infra/sync_failures.py
  resource: ../../../backend/src/connectors/infra/sync_failures.py
- id: sync-pipeline-domain
  title: backend/src/connectors/domain/sync_pipeline.py
  resource: ../../../backend/src/connectors/domain/sync_pipeline.py
- id: sync-pipeline-gateway
  title: backend/src/connectors/infra/sync_pipeline_gateway.py
  resource: ../../../backend/src/connectors/infra/sync_pipeline_gateway.py
- id: sync-engine-domain
  title: backend/src/connectors/domain/sync_engine.py
  resource: ../../../backend/src/connectors/domain/sync_engine.py
- id: worker-sync-jobs
  title: backend/src/connectors/infra/worker_sync_jobs.py
  resource: ../../../backend/src/connectors/infra/worker_sync_jobs.py
- id: sync-monitor
  title: backend/src/connectors/domain/sync_monitor.py
  resource: ../../../backend/src/connectors/domain/sync_monitor.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Connector sync

## Overview

A sync registers the objects a connector's bucket already holds. Real-time events cover new
objects; a sync covers the rest, and it recovers objects whose events were lost. S3 Batch
Operations lists the connector's scope. A per-sync intake function puts each object on a shared
work queue. A shared consumer looks each object up in the Assets service and sends the ones the
catalog lacks to the sync relay, which hands them to the connector's own ingestion queue. The
Worker then registers them like any other object, with origin `sync`. A completion monitor closes
the run.

That is the **batch engine**, used by the queue shape (S3). A poll-shape type that declares
`sync` (Box) uses the **worker engine** instead: the connector's own worker walks the remote
system and reports as it goes. Both engines share one API, the same job, failure and history
rows, and the same lock. See [Worker engine](#worker-engine).

## Rules and behaviour

### Pipeline

```mermaid
flowchart LR
    api[Start sync route] -- invoke --> engine[Sync engine]
    engine -- create job --> batch[S3 Batch Operations]
    batch -- one call per object --> intake[Intake function]
    intake --> work[[Sync work queue]]
    work --> consumer[Sync consumer]
    consumer -- lookup --> assets[Assets API]
    consumer -- missing or changed --> relay[[Sync relay queue]]
    relay --> forward[Relay function]
    forward --> ingest[[Connector ingestion queue]]
    ingest --> worker[Connector Worker]
    monitor[Completion monitor] -. polls .-> batch
```

The diagram shows the stages of a sync. Objects flow from the batch job through the intake
function and the work queue to the consumer, and from there to the connector's own queue.

### Starting a sync

`POST /connectors/{connectorId}/sync` starts a manual sync.
`POST /connectors/{connectorId}/sources/{sourceRef}/sync` starts a sync of one watched source;
only the worker engine takes it, and the source must be watched (`404` otherwise).

1. The connector must exist, its type must declare `sync`, and it must not be `inactive`;
   otherwise the route answers `400`. A connector in `awaiting_setup` answers
   `409 CONNECTOR_AWAITING_SETUP`. The declaration picks the engine: `worker` when the type
   also declares `poll`, `batch` otherwise. A source sync on the batch engine answers `400`.
   The body may carry `mode`: `copy` (the default) or `count`. A `count` only lists the
   source and reports its totals, so it needs the worker engine (`400` on the batch engine).
   An unknown mode answers `400`. The route stores the mode on the history and job rows.
2. The route writes a `SYNC#` history row of type `manual` (or `source`) with status `running`
   and the mode.
3. It takes the connector's lock with a conditional write on `active_sync_job_id`, which also
   sets the status to `syncing`. A connector that already syncs answers `409`, and the
   history row of that attempt stays in status `running`.
4. Batch engine: it invokes the sync engine asynchronously with `jobId`, `connectorId`,
   `tenantId` and `bucketName`. Worker engine: it writes the `JOB#` row (below), then invokes
   the connector's worker asynchronously with `{"action": "sync", "syncId", "mode"}` and, for a
   source sync, `sourceRef`. The job id is the sync id. When the engine cannot be started, the
   route releases the lock, marks the history row `failed` and answers `500`.
5. A `copy` sync that starts sets the connector's `first_copy_started_at` once (served as
   `firstCopyStartedAt`; the web app shows Start copy while it is unset). A `count` never sets
   it. A count reports like any worker sync and ends `completed` with its totals.
6. It publishes `ConnectorSyncStarted` and answers with `syncId`, status `syncing`, the type,
   `mode`, `startedAt` and, for a source sync, `sourceRef`.

A connector's `fullSyncSchedule` setting holds six cron fields in UTC. When it is set, an
EventBridge Scheduler schedule starts the sync engine for the connector. The schedule is created
through the scheduler role, `SCHEDULER_ROLE_ARN`, which the stack provides and which may start
the sync engine only. An update that sets a schedule when the deployment has no `SYNC_LAMBDA_ARN`
or `SCHEDULER_ROLE_ARN` is refused, and nothing changes. An empty value removes the schedule.

### Worker engine

A worker sync's `JOB#{syncId}` / `INFO` row has `engine: worker`, starts in `processing`, and
holds `scope` for a source sync. The worker reports through
`POST /connectors/{connectorId}/sync/{syncId}/report` with:

| Field | Meaning |
|---|---|
| `status` | `running`, or `completed` / `failed` to end the sync |
| `stats` | Any of `total_objects_scanned`, `total_bytes_scanned`, `total_objects_to_process`, `total_objects_processed`, `objects_created`, `objects_updated`, `objects_skipped`, `errors`, `bytes_copied`; non-negative integers that replace the stored values. A `count` reports `total_objects_scanned` and `total_bytes_scanned`. |
| `failures` | `[{key, reason}]` for objects that failed; a key already failed is counted as a failed retry |
| `succeeded` | Keys a retry copied; their failure rows are deleted |
| `message` | Optional status text, cut to 500 characters |

- Only the connector's own worker may report: the caller must be a signed service call whose
  `callerConnectorId` is the connector (`403` otherwise). The capability is
  `connectors.sync:write`, held by the connector-worker identity alone.
- A report for a batch-engine job answers `409`; a malformed report answers `400`. At most
  1,000 failures and succeeded keys go in one report.
- A report on a job that has left `processing` (it completed, failed, or the completion
  monitor failed it) updates only the failure rows: `failures` record or re-count a failed key,
  `succeeded` delete the row of a retried copy that went through, and the job's `errors` stat
  moves by the rows that appeared or disappeared (never below zero). Its status, other stats,
  message and completion time stay, the sync lock is not touched and the history row is not
  rewritten, whatever `status` the report names. This is how the worker settles a retry that
  ends after the sync did. The caller check is the same.
- A failure row is written in one transaction with a condition check on the job's `INFO` row: the
  row must exist and not be `cancelled`. A tenant erasure cancels a sync before it deletes the
  job's partition, so a report in flight at that moment writes nothing (`409`, "This sync was
  cancelled or does not exist") and no row appears after the eraser's first pass. The API role
  holds `dynamodb:ConditionCheckItem` on the sync-job table for this.
- A final report sets the job `completed` or `failed`, releases the lock back to `active`, and
  closes the history row with the job's counts.
- A history entry's `stats` on `GET /connectors/{id}/sync` carry `totalObjectsScanned` and
  `totalBytesScanned` (camelCase, as every key on the wire is; the worker reports them as
  `total_objects_scanned` and `total_bytes_scanned`), each absent when the worker reported
  none, and the entry keeps its `mode`. A
  `count` therefore shows the objects and the bytes it found while `objectsProcessed` stays 0.
  The route reads the live job row when it exists.
- The poll role may call the report route for its own connector only, when the type declares
  `sync`.
- Retrying failures of a worker sync moves up to 1,000 rows to `retrying` and invokes the worker
  with `{"action": "sync_retry", "syncId", "keys"}`. With no `keys`, the first 500 failed rows
  are retried. The job may be finished already; the worker's reports on the retry then follow
  the rule above.
- The batch views (`/batch`, `/pipeline`, `/logs`) answer `409` for a worker job.

### Sync engine

The engine creates the job row `JOB#{jobId}` (`pending`), moves it to `discovering`, and loads
the connector. Before it uses the version retention, it re-reads the bucket's configuration; a
change is stored, pushed to the Worker and published as `ConnectorVersionRetentionChanged`. A
failure keeps the stored policy. The engine then:

1. fails the job when the connector has no ingestion queue, releasing the lock;
2. reuses the intake function a failed sync of the same connector kept, or creates one;
3. creates an S3 Batch Operations job with a manifest generator over the connector's bucket,
   filtered to the connector's prefix, with the intake function as the `LambdaInvoke` target
   (invocation schema 2.0). The generated list is written to the `reports` bucket
   under `connector-sync/sync-manifests/{connectorId}/{jobId}/generated`, failed-task reports under
   `connector-sync/sync-reports/{connectorId}/{jobId}`, and the job is tagged `ConnectorId`, `SyncJobId` and
   `ManagedBy`;
4. sets the job `processing`.

A scope that matches nothing makes Batch fail the job with `InvalidManifestContent`; the
completion monitor treats that as an empty, completed sync. Any exception sets the job `failed`,
releases the lock and closes the history row. The engine also has a `chunks` mode, in which it
lists the bucket itself, bounded by `SYNC_LIST_MAX_OBJECTS` (250,000 by default). The stack sets
`SYNC_MANIFEST_MODE` to `generated`.

### Intake function

Each sync has its own intake function, `{prefix}-{env}-sync-intake-{id}`, created from one
dependency-free code package with a 60-second timeout, 256 MB and reserved concurrency from
`connector_sync.intake_reserved_concurrency`. The reservation keeps a busy account from
throttling Batch, which backs off for minutes when throttled. For each task the function:

- refuses an object that is not in the connector's bucket (`PermanentFailure`);
- counts a folder placeholder, a key that ends in `/`, as skipped and processed;
- sends `{connectorId, tenantId, syncJobId, bucketName, targetQueueUrl, key, versionId?,
  importHistory, maxVersions}` to the work queue, and returns `TemporaryFailure` when the send
  fails so Batch may retry.

The completion monitor deletes the function when Batch completes. A failed or cancelled sync
keeps it for `failed_sync_retention_days`, so a retry can reuse the reservation, and the monitor
deletes it when the expiry passes. Lambda refuses a reservation that would leave fewer than 100
executions unreserved in the account; the engine then fails the sync and says how much can be
reserved.

Every path that ends a sync gives its reservation back or sets an expiry: a job past 24 hours
releases the function, and a delete that fails sets an expiry of now so the next sweep retries it.

**Erasure of a tenant with a sync running.** The sync-job eraser
(`backend/src/connectors/api/sync_job_eraser.py`) ends each running sync of the connector before
it deletes the job rows: it marks the job `cancelled`, cancels its S3 Batch job, and deletes its
intake function (named on the row, or derived from the job id for an engine that had not yet
written it), with retries on throttling and on a function still being created. A failure raises,
so the erasure is not acknowledged and is retried. The erasure worker calls the eraser again
after the connector rows are gone, and the engine checks (strongly consistent) that the connector
and job still exist after it creates the function and when it writes `processing`; if not, it
deletes the function and cancels the batch job. The work-queue consumer and the relay drop work
of a job that is `cancelled` or gone (INFO, `SyncWorkDropped` and `RelayDropped` metrics), and the
relay treats a deleted connector queue (`QueueDoesNotExist`) as a quiet drop. The sync lock
release never recreates a connector row (it is conditional on the row existing).

### Consumer

The consumer is the sync processor function with an SQS event source on the work queue. The
event source's maximum concurrency is the sync's concurrency limit. It reads batches, groups the
objects by sync, and looks them up `lookup_concurrency` at a time through
`GET` `/assets/by-location`. A 429 or 5xx answer is retried up to four times with jittered
backoff. Each object has one outcome:

| Outcome | Condition | Action |
|---|---|---|
| `skipped` | The asset exists, and its object version is known or the object has no version. A candidate held for duplicate review also counts as skipped. | None. |
| `new` | The lookup answers 404, answers 200 without an asset, or the Assets service is unreachable. | Sends the object to the relay queue. The registration's decision rule makes a repeat harmless. |
| `modified` | The asset exists but the object's current version is not among the versions the catalog knows. | Sends it to the relay queue. |
| `history` | The object is known and unchanged, and older versions of it can be imported. | Sends it with the older versions. |
| `error` | Any other answer. | Records a failure row and counts an error. |

A failed object does not return to the queue, so the sync can finish. Only a message that cannot
be read returns, and goes to the dead-letter queue after 3 receives.

With the `importHistory` setting on, the consumer lists an object's older S3 versions, skips
delete markers, and sends at most `maxVersions - 1` of them, oldest first, as history. The
counters `versions_imported`, `versions_skipped` and `versions_beyond_retention` appear in the
job's stats. With a retention of 1, no history is imported.

### Relay

The relay function reads the relay queue in batches of 10 with a 5-second window and a reserved
concurrency of 5. It writes a simulated `Object Created` envelope from source `aws.s3`, with
`_origin: sync`, the optional `_history`, and the key URL-encoded as S3 does, to the connector's
ingestion queue (the envelope's `region` is the `region` of the queued message, or `us-east-1`
when the message has none), with message attributes `syncJobId` and `source: sync-relay`. It then increments
`stats.total_objects_processed`, except for a retried object, which was already counted.

### Completion

The completion monitor runs every minute. It reads up to 100 jobs in `processing` or
`discovering`, deletes expired kept intake functions, and checks each job:

- A worker-engine job is never polled and has no age limit. It is failed, its lock released and
  its history row closed, only when it has sent no report for 6 hours (`last_updated`, or
  `create_time` before the first report).
- A batch job older than 24 hours is failed, its lock released and its history row closed.
- It persists S3 Batch's status, progress counts and report location on the job row, so the
  API never calls `DescribeJob`.
- When Batch is `Complete`, it deletes the intake function and records the total as Batch's
  task count and the unqueued tasks as Batch's failed count. The sync completes when processed
  objects plus unqueued tasks reach the total, and the unqueued tasks are added to the error
  count once.
- `Failed` with `InvalidManifestContent` and no keys completes the sync as empty. Any other
  `Failed` keeps the intake function, sets the job `failed`, releases the lock and closes the
  history row.
- A `Cancelled` batch job that was cancelled outside the sync API sets the job `cancelled` and
  releases the lock.

Completion sets the job `completed`, releases the connector's lock back to `active`, and writes
the final counts to the history row (`objects_processed`, `objects_created`, `objects_updated`,
`errors`, and the version counters). The monitor emits the `SyncJobsCompleted` metric.

### States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending: engine starts
    pending --> discovering: job row created
    discovering --> processing: batch job created
    discovering --> failed: engine error
    processing --> completed: all objects accounted for or nothing in scope
    processing --> failed: batch failed or 24 hours pass
    processing --> cancelled: batch cancelled outside the API
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

The diagram shows the status of a sync job row. The history row uses `running`, `completed`,
`failed` and `cancelled`; the status route reports the job row's status when it exists and maps
a history `running` to `processing`.

### Cancel

`POST /connectors/{connectorId}/sync/{jobId}/cancel` is valid only for the connector's active
job. It releases the connector's lock, sets the status `active`, closes the history row as
`cancelled` and publishes `ConnectorSyncCancelled`. It does not stop the S3 Batch job and does
not change the job row. The completion monitor therefore still finishes the job: when the batch
or the objects complete, it marks the job `completed`, releases the connector's lock
unconditionally, which can release the lock of a newer sync, and sets the history row to
`completed`, replacing `cancelled`.

### Failed objects and retry

Each failed object is one row under the job, `FAILED#{sha256(key)[:40]}`, with `key`, `reason`
(at most 500 characters), `status` (`failed` or `retrying`), `attempts` and `failed_at`. A retry
claims a row (`failed` to `retrying`), so no key is queued twice. A key that succeeds is deleted;
one that fails again returns to `failed` with its attempts counted.

- `GET .../failures` lists a page, 100 rows by default and at most 500, with an opaque cursor.
- `GET .../failures/summary` counts rows by status, reason and top-level prefix, and returns the
  current run. It stops after 10 seconds and reports `complete: false`.
- `POST .../failures/retry` with `keys` claims those keys, at most 1,000, and queues them on the
  work queue with `retry: true`. Without `keys`, it starts a background run for every failed
  object, optionally limited by an exact `reason` or a key `prefix`, and answers `202`.
  One run per sync at a time; a second answers `409`.
- Both forms are refused with `409` while S3 Batch is still queueing the sync, because its
  intake would queue the same keys.

The retry function pages through failed rows 1,000 at a time, claims and queues them in batches
of 10, and records progress on the `RUN#retry` row. When fewer than 60 seconds remain, it
invokes itself with a cursor. A run that another run replaced stops. A retried object does not
count as processed again, and one that recovers moves from `errors` to its outcome.

### Live view

For a sync in `pending`, `discovering` or `processing`, `GET .../pipeline` reads the work queue,
its dead-letter queue, the connector's ingestion queue, the consumer's settings and the intake
function, and returns the five stages (`batch`, `intake`, `workQueue`, `consumer`, `ingestion`)
with progress, a drain estimate against the queues' 14-day retention, and the rate over the last
five minutes. A finished sync is shaped from its job row alone. `GET .../logs` returns up to 200
recent lines of the intake, consumer, engine and completion functions for a running sync, filtered
by job id and read from the `since` timestamp in epoch milliseconds. It returns nothing for a
finished sync. `GET .../batch` returns the S3 Batch card: batch job id, a normalized status
(`queued`, `running`, `completed`, `failed`, `cancelled`), progress, task counts, a "Same Worker" badge
that names the deployed version, an ETA and the report location.

The three views describe the batch engine only and answer 409 for a worker-engine job. The web app
picks the engine from the connector's capabilities (`sync` with `poll` is the worker engine, as in
`sync_engine`) and, for a worker job, shows only the progress from the history row's stats, the
job's status message and the failed objects; it never requests the three views. A watched source of
a worker-engine type has its own Sync action (`POST .../sources/{ref}/sync`), and its history row
has type `source`.

### Shared consumer settings

`GET /connectors/sync-consumer` returns the consumer's live settings: `maxConcurrency`,
`batchSize`, `batchingWindowSeconds`, `reservedConcurrency`, `lookupConcurrency` and `enabled`.
`PUT /connectors/sync-consumer` changes them while syncs run. The setting applies to every
tenant's syncs, so the route requires `platform.console:execute`. The request is checked
against the limits below, and the reservation is raised before the event source and lowered
after it, so the consumer never runs above it.

## Interfaces

- Routes: the sync routes in [API](api.md).
- Events: `ConnectorSyncStarted` and `ConnectorSyncCancelled`, in [events](events.md).
- Permissions: `connectors:sync` starts a sync (whole or one source) and retries failures,
  `connectors:update` cancels, `connectors:read` reads, `platform.console:execute` changes the
  consumer, and `connectors.sync:write` (connector-worker identity only) reports a worker sync.
- Records: the sync job table and the connector's `SYNC#` history rows, in the
  [overview](overview.md#data-model).

## Errors

| Condition | Status |
|---|---|
| Connector not found, or job not found for the tenant | 404 |
| Starting a sync on an inactive connector, or on a type that does not sync | 400 |
| Starting a sync on a connector in `awaiting_setup` (`CONNECTOR_AWAITING_SETUP`) | 409 |
| A sync `mode` that is not `count` or `copy`, or `count` on the batch engine | 400 |
| A source sync on a type that syncs as a whole, or a source that is not watched | 400 / 404 |
| A sync report from anyone but the connector's own worker | 403 |
| A sync report for a batch-engine job | 409 |
| A malformed sync report | 400 |
| A batch view (`/batch`, `/pipeline`, `/logs`) of a worker-engine job | 409 |
| A sync already runs | 409 |
| Cancelling a job that is not the active one | 400 |
| `since` is not an epoch millisecond value | 400 |
| `keys` is not a list of non-empty strings, or more than 1,000 keys | 400 |
| Retry while Batch is still queueing, or a retry run already running | 409 |
| The sync engine is not configured, or cannot be invoked | 500 |
| The consumer's settings cannot be read | 500 |
| Changing the consumer without `platform.console:execute` | 403 |
| A setting outside its limit | 400 |

## Limits

| Setting | Default | Range |
|---|---|---|
| `intake_reserved_concurrency` | 300 | 1 to 900 |
| `consumer_max_concurrency` | 100 | 2 to 1,000 |
| `consumer_reserved_concurrency` | none | 2 to 900, at least `consumer_max_concurrency` |
| `consumer_batch_size` | 10 | 1 to 10,000; above 10 needs a batching window of at least 1 second |
| `consumer_batching_window_seconds` | 1 | 0 to 300 |
| `lookup_concurrency` | 8 | 1 to 64 |
| `failed_sync_retention_days` | 7 | 1 to 14 |

| Limit | Value |
|---|---|
| Sync age before the monitor fails it (batch engine) | 24 hours |
| Silence before the monitor fails a worker sync | 6 hours |
| Failures plus succeeded keys per worker report | 1,000 |
| Active jobs checked per monitor run | 100 |
| Work queue visibility timeout, retention, redrive | 30 minutes, 14 days, 3 receives |
| Relay queue visibility timeout, retention, redrive | 60 seconds, 14 days, 5 receives |
| Work queue oldest-message alarm | 10 days |
| Retry keys per call | 1,000 |
| Failed rows per page | 500 |
| Sync history rows searched by the status route | 50 |

## Related

- [Overview](overview.md)
- [Ingest](ingest.md)
- [Connector lifecycle](lifecycle.md)
- [Health and monitoring](health.md)
- [Versions and retention](versions.md)
