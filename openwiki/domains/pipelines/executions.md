---
type: Domain Topic
title: Pipeline executions
description: How executions and steps are recorded, projected, archived and read, and how Resume, Re-run,
  batch retry and abort act on them.
status: draft
owners:
- media-platform
sources:
- id: execution-event-processor
  title: backend/src/pipelines/workers/execution_event_processor/handler.py
  resource: ../../../backend/src/pipelines/workers/execution_event_processor/handler.py
- id: sfn-events-ingest
  title: backend/src/pipelines/workers/sfn_events_ingest/handler.py
  resource: ../../../backend/src/pipelines/workers/sfn_events_ingest/handler.py
- id: step-io-ingest
  title: backend/src/pipelines/workers/step_io_ingest/handler.py
  resource: ../../../backend/src/pipelines/workers/step_io_ingest/handler.py
- id: produced-asset-ingest
  title: backend/src/pipelines/workers/produced_asset_ingest/handler.py
  resource: ../../../backend/src/pipelines/workers/produced_asset_ingest/handler.py
- id: model-cost-ingest
  title: backend/src/pipelines/workers/model_cost_ingest/handler.py
  resource: ../../../backend/src/pipelines/workers/model_cost_ingest/handler.py
- id: execution-archiver
  title: backend/src/pipelines/workers/execution_archiver/handler.py
  resource: ../../../backend/src/pipelines/workers/execution_archiver/handler.py
- id: pipelines-search-indexer
  title: backend/src/pipelines/workers/pipelines_search_indexer/handler.py
  resource: ../../../backend/src/pipelines/workers/pipelines_search_indexer/handler.py
- id: redrive-domain
  title: backend/src/pipelines/domain/redrive.py
  resource: ../../../backend/src/pipelines/domain/redrive.py
- id: authorization-domain
  title: backend/src/pipelines/domain/authorization.py
  resource: ../../../backend/src/pipelines/domain/authorization.py
- id: list-executions
  title: backend/src/pipelines/api/routes/list_executions.py
  resource: ../../../backend/src/pipelines/api/routes/list_executions.py
- id: retry-execution
  title: backend/src/pipelines/api/routes/retry_execution.py
  resource: ../../../backend/src/pipelines/api/routes/retry_execution.py
- id: resume-execution
  title: backend/src/pipelines/api/routes/resume_execution.py
  resource: ../../../backend/src/pipelines/api/routes/resume_execution.py
- id: abort-execution
  title: backend/src/pipelines/api/routes/abort_execution.py
  resource: ../../../backend/src/pipelines/api/routes/abort_execution.py
- id: batch-retry
  title: backend/src/pipelines/api/routes/batch_retry.py
  resource: ../../../backend/src/pipelines/api/routes/batch_retry.py
- id: step-artifacts
  title: backend/src/pipelines/api/routes/step_artifacts.py
  resource: ../../../backend/src/pipelines/api/routes/step_artifacts.py
- id: get-step-logs
  title: backend/src/pipelines/api/routes/get_step_logs.py
  resource: ../../../backend/src/pipelines/api/routes/get_step_logs.py
- id: execution-cost
  title: backend/src/pipelines/api/routes/execution_cost.py
  resource: ../../../backend/src/pipelines/api/routes/execution_cost.py
- id: correlation-routes
  title: backend/src/pipelines/api/routes/correlation.py
  resource: ../../../backend/src/pipelines/api/routes/correlation.py
---

# Pipeline executions

## Overview

An execution record is created and kept current by several writers that own disjoint attributes of the
same rows. Step Functions status changes create and close the execution row. The state machine's log
stream writes step lifecycle. The node middleware's events write step input and output references. The
Assets service's events write the produced assets. Because the attribute sets are disjoint and each write is
conditional, out-of-order and repeated deliveries converge.

## Rules and behaviour

**Execution status.** The status of an execution is one of `running`, `succeeded`, `failed`, `timed_out`,
`aborted` or `cached`. A step's status is one of `pending`, `running`, `succeeded`, `failed`, `skipped`,
`timed_out`, `aborted` or `reused`.

**Execution record.** `execution_event_processor` consumes `Step Functions Execution Status Change` events
from the bus through a queue. It reads the pipeline and tenant from the state machine input, creates the
row on `RUNNING`, and closes it on a terminal status. It also:

- records the as-ran identity: the state machine version ARN, the alias ARN and the pipeline version, which
  is the numeric suffix of the version ARN;
- sets the `ttl` attribute only when the run is terminal, from `HOT_WINDOW_DAYS` (default 90). A running
  execution never carries a `ttl`;
- upserts a terminal row when the terminal event arrives in the same batch before the `RUNNING` event, so
  the terminal state is never lost, and the later `RUNNING` event is dropped;
- accepts events that the satellite Region forwards, and records `source_region` and `source_account_id`;
- publishes `ExecutionStarted`, `ExecutionCompleted` and `ExecutionFailed`, and `NodeExternalJobCompleted`
  when an execution that a parent started through an external Step Functions node ends;
- reads the history of the terminal execution to complete the step timeline, and writes one step-DLQ record
  per failed step. See [step failures](step-failures.md).

**Step lifecycle.** With `pipelines.sfn_logging_enabled` true, `sfn_events_ingest` receives the log events
of each state machine through a CloudWatch Logs subscription. It normalizes each history event to a node
status and applies it with an attribute-scoped conditional update guarded by the redrive epoch, so a late
event never regresses a newer state. It does not poll `GetExecutionHistory`. `step_io_ingest` consumes
`NodeRunStarted`, `NodeRunSucceeded` and `NodeRunFailed` and writes only the I/O attributes of the step
row, by reference to the step manifest. A reader tolerates a row that has no status yet and shows it as
`pending`. Rows are keyed `EXEC#{executionId}#STEP#{step}#ATTEMPT#{n}`.

**Produced assets.** `produced_asset_ingest` fills `produced_assets` and `involved_assets` of the execution
row from Assets events, as typed references written by an idempotent merge keyed on the artifact. It owns
only those two attributes. The set settles asynchronously, so a reader shows a resolving state until it
does. This catalog axis differs from the per-step `artifacts` and `document_uris`, which list the raw
objects a node wrote. The counts can legitimately differ.

**Model cost.** `model_cost_ingest` projects `ModelInvoked` events into one row per invocation
(`EXEC#{executionId}#MODELCOST#{invocationId}`), keyed on `callerContext.executionId`. The rows keep the
spend readable for the length of the execution's own retention, which is longer than the Models service
keeps its invocation records.

**Projection.** The executions table's stream feeds three consumers, each with a dead-letter queue and
batches of 25: `pipelines_search_indexer` (definitions to `ml-pipelines`), `execution_stream_dispatcher`
(the Playback state document and events, see [playback](playback.md)) and `execution_archiver`.

**Hot and cold tiers.** When the time-to-live removes a row, the stream carries a `REMOVE` with the old
image. `execution_archiver` is the only owner of that path. In strict order it merges the record into the
cold tier (S3 Tables, Iceberg) on the natural key, confirms the archive, writes the pointer
`COLDPTR#{executionId}`, and only then deletes the search document. A redelivered `REMOVE` never duplicates
a cold row. The cold tier keeps records for `COLD_RETENTION_DAYS` (default 395).

**Reconciliation.** Lost deliveries can leave a terminal execution with an incomplete step set.
`execution_event_processor` reads the execution's `GetExecutionHistory` at terminal time and fills the
step rows through the same guarded write.
A separate `execution_reconciler` sweep was never deployed and was deleted.

**Erasure.** No worker erases or redacts execution records when an asset or a data subject is erased.
Records leave the hot table by TTL and the cold tier by `COLD_RETENTION_DAYS`. Tenant erasure
(`pipeline_state_erasure`) erases trigger and state rows only, not the executions table.
An earlier `executions_erasure` worker was deleted: it was never wired, imported a module
that did not exist, and listened for events nothing emits.

**Reads.** `GET /pipelines/executions` lists through OpenSearch with filters and pagination. `GET
/pipelines/executions/facets` counts the distinct values of each filter axis (`pipeline`, `status`,
`trigger_source`, `environment`) with the same tenant, asset-lens and `is_test` predicates as the list. It
counts each axis as if its own selection were not applied, so sibling options stay visible. The two routes
share one filter builder.

**Pipeline lineage.** The `pipeline` axis is the run's `pipeline_lineage_id`, not its `pipeline_id`. A
pipeline id names one deployed incarnation. A pipeline the templates service installs is created again
when it is found missing, with a new id and the same name, so its runs would split by id. The lineage is
`template:<source_template_id>` for an installed pipeline and the pipeline id for any other. The execution
event processor records it on the run when it first sees the run. `pipeline_id` remains as a filter for one
exact incarnation, which is what a pipeline's own canvas lists.

**Run ownership.** Step Functions status events reach the event bus for every state machine in the account
and Region, including those of another environment deployed there. The execution event processor records a
run only when the run's pipeline is in this environment's pipelines table, or when this environment already
holds a row for the run. Any other run is ignored and counted in the `ForeignExecutionIgnored` metric. The routes `facets` and `correlations/...` are registered before
`/pipelines/executions/{executionId}`, so the literal paths win.

Other reads:

| Route | Returns |
|---|---|
| `GET /pipelines/executions/{executionId}` | The execution under the viewer's lens. |
| `GET /pipelines/executions/{executionId}/steps` and `/timeline` | Step rows by strong point read. The timeline collapses attempts to one entry with an attempt count. Both annotate the wave structure recomputed from the as-ran definition: members get `parent_wave`, and a wave gets `is_wave`, `wave_members` and a derived status. If the definition cannot be loaded, the flat shape is returned. |
| `GET /pipelines/executions/{executionId}/snapshot` | The as-ran graph from `PIPELINE#{id}#VERSION#{n}`. When no snapshot exists, the current configuration with `isAsRan: false`. |
| `GET /pipelines/executions/{executionId}/cost` | Per-step cost from a named, versioned price book. `priceBookVersion` is always stamped. `complete: false` marks a lower bound and names the unpriced services. `metered: false` means no step reported units. |
| `GET /pipelines/executions/correlations/{id}` and `/cost` | The executions that share a correlation id, and the sum of their model-cost rows. Needs `pipelines.executions:list` and `pipelines.costs:read`. |
| `GET /pipelines/executions/by-asset/{assetId}/correlations` | The correlation stories one asset took part in. |
| `GET /pipelines/{pipelineId}/executions/{executionId}/steps/{stepId}/logs` | One step's log lines. Needs `pipelines:read_logs`. |
| `GET /pipelines/{pipelineId}/executions/{executionId}/logs/search` | A CloudWatch Logs Insights search over the log groups that the execution's own steps recorded. Needs `pipelines:read_logs`. |
| `GET /pipelines/{pipelineId}/executions/{executionId}/steps/{stepId}/artifacts` | A generic document list: each entry has a `role`, a `kind` and inline data or a signed URL. A document that was never written is absent. The `calls` document comes from the node middleware's call recorder. |
| `GET /pipelines/{pipelineId}/executions/{executionId}/nodes/{instanceId}/preview` | A node's output, inline up to 64 KiB, otherwise a signed URL that lasts 300 seconds. A missing artifact answers `state: "unavailable"`. |

The step-logs query is scoped four ways: the log group from the step row, the log stream when recorded,
the step's `node_run_id` when recorded, and the step's time window, padded. Log lines of other executions
that share a function cannot appear. The retention that the route reports for an aged-out step is
`pipelines.step_log_retention_days`.

**Visibility.** An execution is visible when the viewer can read its pipeline or any subject asset. A
viewer who can read the pipeline gets the full lens. A viewer who reads only an involved asset gets the
asset lens: status, times, duration, trigger source and environment, with no timeline, graph or other
assets. Otherwise the execution is not visible. The same model applies to WebSocket subscription and media
signing.

**Resume.** `POST /pipelines/executions/{executionId}/resume` calls `RedriveExecution` on the same
execution. It applies to `failed`, `timed_out` and `aborted` executions that are within 14 days of the
start. It creates no new execution. A redrive restarts at the state that failed last. The compiler ends a
plain node's failure at the node's own task, so Resume re-runs the failed node and the nodes after it, and
the nodes that passed keep their results. The route reads the run's newest history events first and
refuses a resume that would fail again at once. The answers are:

| Status | Reason |
|---|---|
| `202` | The redrive was accepted. |
| `400` | The status is not resumable, the run is older than 14 days, or it has no execution ARN. |
| `404` | No such execution, or Step Functions does not hold it because its state machine was deleted or its history expired. |
| `409` | The run ended in a `Fail` state (a wired failure output ran, or `fail-execution` stopped it), or Step Functions answered `ExecutionNotRedrivable`. |

Every refusal names the reason and points to Re-run. Any other Step Functions error is not converted.

When Step Functions accepts the redrive, the route reads the attempt number from `DescribeExecution`
(`RedriveExecution` answers only a date) and moves the row to `running` in one conditional write. The write
clears the error type and message, the end time, the duration and the `ttl`, and stores `redrive_count`. It
applies only while the row belongs to an earlier attempt, so a slow response cannot reopen a run whose
redriven attempt already ended. The write is best effort: the redrive is already accepted, and the terminal
event of the redriven attempt sets the final state either way.

Every status-change event carries its redrive count, which is 0 for the first attempt. The event processor
applies a terminal event only when the row's `redrive_count` is not above the event's, and stores the
event's count. A late or replayed `FAILED` event of the first attempt therefore cannot turn a resumed,
running row back to `failed`; the processor logs it and drops it. The terminal event of the redriven
attempt sets the status, the end time and the duration, and removes any error field it does not carry. The
duration runs from the original start to the final stop, so it includes the time the run sat failed before
the Resume.

**Re-run.** `POST /pipelines/executions/{executionId}/retry` accepts any terminal status. The body may set
`definition_choice` to `as_ran` or `current`. The default is `as_ran`, and an unknown value falls back to
it. `as_ran` pins the version ARN that executed. If the run has no pinned version, the route falls back to
`current`. The route replays the persisted trigger input through the trigger worker with `re_driven_from`
and a pre-minted execution name, and answers `202` with `queued: true`. When neither the original envelope
nor an inline payload resolves, the run still starts and the response flags it, because the run may then
differ from the original. A Re-run of a succeeded run may duplicate or overwrite outputs.

**Batch retry.** `POST /pipelines/executions/batch-retry` takes 1 to 100 execution ids and Re-runs them
one after the other. It returns a summary of each result.

**Abort.** `POST /pipelines/executions/{executionId}/abort` calls `StopExecution` on a `running`
execution, which then becomes `aborted` and is eligible for Resume.

**Audit.** Resume and Re-run publish `ExecutionRedriven`, and abort publishes `ExecutionAborted`. The
actions need the `abort_redrive` grant on the execution's pipeline.

**Circuits.** `GET /pipelines/circuits` lists circuit breaker states and `POST
/pipelines/circuits/{circuit_id}/close` forces one closed. The states live in the memory of the API
function's container, so each container reports its own set.

**Replay invalidation.** Step replay lets a node reuse an earlier result by a replay pointer. `POST
/pipelines/replay-invalidations` revokes that eligibility for a scope of `asset`, `node_type`, `pipeline`
or `identity`. The edge requires `pipelines:update` and the handler also requires the platform pipelines
admin capability. The invalidation is soft: manifests and pointer rows stay, matching pointers get
`invalidated=true` with the actor, reason and time, and an immutable audit record is written first. Later
lookups treat a match as a miss, and a later successful run with the same key writes a fresh pointer. A
denied attempt also emits an audit event. `GET /pipelines/replay-invalidations` lists the records.

**Async webhook.** `POST /pipelines/async-jobs/{event_source}/{job_id}/complete` publishes a
`NodeExternalJobCompleted` event so an external system can complete a waiting job. The route is
deprecated in favour of the single-use callback URLs of the webhooks service. It logs the caller's
principal type.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> running
    running --> succeeded
    running --> failed
    running --> timed_out
    running --> aborted : abort
    failed --> running : resume
    timed_out --> running : resume
    aborted --> running : resume
    succeeded --> [*]
```

The diagram shows execution status. Resume returns an execution to `running` within the 14-day window. A
Re-run starts a new execution and does not appear here.

## Interfaces

| Permission | Routes |
|---|---|
| `pipelines.executions:list` | Execution list, facets, detail, steps, timeline, snapshot, correlations, playback, DLQ analytics. |
| `pipelines.costs:read` | Execution cost and correlation cost. |
| `pipelines:read_logs` | Step logs and log search. |
| `pipelines:read` | Artifacts and node preview, with `authorize("view", pipeline)` in the handler. |
| `pipelines:execute` | Resume, retry, batch retry, abort. |
| `pipelines:update` | Replay invalidation, circuit close, async webhook. |

## Errors

| Outcome | Cause |
|---|---|
| `400` | The status does not allow the action, the execution has no ARN, or the pipeline has no state machine. |
| `404` | The execution or the pipeline is not found. |

## Limits

| Limit | Value |
|---|---|
| Hot window | 90 days after the terminal time |
| Cold retention | Default 395 days (`COLD_RETENTION_DAYS`) |
| Resume window | 14 days |
| Batch retry | 100 executions |
| Execution list page | 1 to 100, default 20 |
| Filter values | 200 per parameter, rejected beyond that |

## Related

- [Step failures](step-failures.md)
- [Playback](playback.md)
- [Triggers](triggers.md)
- [Run groups](run-groups.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
