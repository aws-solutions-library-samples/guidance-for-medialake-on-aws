---
type: Domain Topic
title: Asynchronous node jobs
description: How a node waits for an external job, how the completion router correlates an event with the
  paused step, and how the sweeper fails or keeps alive pending jobs.
status: draft
owners:
- media-platform
sources:
- id: async-job-router
  title: backend/src/pipelines/workers/async_job_router/handler.py
  resource: ../../../backend/src/pipelines/workers/async_job_router/handler.py
- id: async-job-correlation
  title: backend/src/pipelines/workers/async_job_router/correlation.py
  resource: ../../../backend/src/pipelines/workers/async_job_router/correlation.py
- id: stale-job-sweeper
  title: backend/src/pipelines/workers/stale_job_sweeper/handler.py
  resource: ../../../backend/src/pipelines/workers/stale_job_sweeper/handler.py
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
- id: async-job-webhook
  title: backend/src/pipelines/api/routes/async_job_webhook.py
  resource: ../../../backend/src/pipelines/api/routes/async_job_webhook.py
- id: ecs-dispatcher
  title: backend/src/pipelines/workers/ecs_dispatcher/handler.py
  resource: ../../../backend/src/pipelines/workers/ecs_dispatcher/handler.py
---

# Asynchronous node jobs

## Overview

A node that starts a long job, such as a MediaConvert job, a Transcribe job or a connector upload, parks its
step on a Step Functions task token. The node registers a pending job in the `pending-jobs` table with the
token. When the job ends, an event reaches the completion router, which finds the pending row and calls
`SendTaskSuccess` or `SendTaskFailure`. The sweeper covers the jobs whose completion never arrives.

## Rules and behaviour

**Pending jobs.** The `pending-jobs` table holds one row per job, keyed by event source and job id. Its
`GSI1` projects all attributes, with a numeric sort key `timeout_at`, which is also the table's
time-to-live attribute. The sweeper reads the task token from the index, so the index must project all
attributes.

**Completion router.** `async-job-completion-router` consumes a queue with a batch of 10, reports per-record
batch item failures and runs with a reserved concurrency of 10. The queue receives these events from rules on
the app bus.

| Source | Detail type | Correlation path | Success | Failure |
|---|---|---|---|---|
| `aws.mediaconvert` | `MediaConvert Job State Change` | `detail.jobId` | `COMPLETE` | `ERROR`, `CANCELED` |
| `aws.transcribe` | `Transcribe Job State Change` | `detail.TranscriptionJobName` | `COMPLETED` | `FAILED` |
| `aws.rekognition` | `Rekognition Video Analysis Complete` | `detail.jobId` | `SUCCEEDED` | `FAILED` |
| `aws.bedrock` | `Batch Inference Job State Change` | `detail.jobId` | `COMPLETED`, `SUCCEEDED` | `FAILED`, `ERROR` |
| `media-lake.nodes` | `NodeExternalJobCompleted` | `detail.job_id` | `completed`, `success` | `failed`, `error`, `aborted`, `timed_out` |
| `media-lake.models` | `ModelJobCompleted` | `detail.job_id` | `completed`, `succeeded` | `failed`, `error` |
| `media-lake.assets` | `ArchiveRetrievalCompleted`, `StorageTierRequestFailed` | `detail.request_id` | the detail type `ArchiveRetrievalCompleted` | the detail type `StorageTierRequestFailed` |
| `media-lake.connectors` | `ObjectIngestCompleted`, `ObjectIngestAborted` | `detail.asset_id` | `completed` | `aborted` |
| `media-lake.webhooks` | `WebhookReceived` of kind `callback` | Adapted to a `media-lake.nodes` completion, then handled like it | as `media-lake.nodes` | as `media-lake.nodes` |

The Models service publishes `ModelJobCompleted` as the control signal. `ModelInvoked` is a billing fact
that is also emitted for synchronous calls, so routing on it would try to resume executions that were never
paused. An `aborted` or `timed_out` child execution is a failure that propagates to the parent as an
aborted-child failure.

**Completion buffer.** A completion event can arrive before the node registers its job. The router writes
such an event to a completion buffer under the pipeline data bucket, and the node reads and deletes it
when it registers. The pipeline boundary allows `s3:DeleteObject` on `completion-buffer/*` for this
deletion.

**Fan-out sources.** For a source in `FANOUT_SOURCES`, the correlation id names a subject that many runs
wait on, and not one job. Only `media-lake.connectors` is one. For such a source `_process_record`
queries every pending row under the prefix `JOB#media-lake.connectors#{asset}#`, with a strongly consistent
read paged to the end, and resumes each of them with the same resume logic as the single-job path. There
is no completion buffer on this path: a waiter that registers after the event checks the subject's state
itself. On success the router writes the waiter's own `output.json` back with `ingest.status: completed`, so
the next step sees the data that flowed into the wait and never a job handle. The router's role holds
`dynamodb:Query` for this prefix read.

**Wait for ingest.** The `wait-for-ingest` node (execution pattern `task_token`) reads the subject asset's
representations.

- When the asset is complete, it writes its output and redeems its own task token. No wait is registered.
- When the asset is `receiving`, it writes its output first (the upstream data plus `ingest.status:
  waiting`), registers a pending job with `event_source` `media-lake.connectors` and `job_id =
  {asset}#{execution}#{step}`, and reads the asset again. A completion between the two reads is redeemed
  there, and the pending row is deleted.
- When the asset is gone (404, or no live location), it fails with `NodeContractError`.

**Sweeper.** `async-job-stale-sweeper` runs every 15 minutes. It reads all pending jobs from `GSI1`, fails
each job whose `timeout_at` has passed with `SendTaskFailure`, and sends `SendTaskHeartbeat` for the others.
A read of the index is eventually consistent, so a row that the router just resumed can still appear, and the
sweeper treats an already-completed token as harmless.

**Container nodes.** An `ecs_fargate` or `aws_batch` node is a `waitForTaskToken` task of its own.
`ecs_dispatcher` starts the task or submits the Batch job and returns, and the container redeems the token
through the node runtime adapter. See [deployment](deployment.md).

**Webhook completion.** `POST /pipelines/async-jobs/{event_source}/{job_id}/complete` publishes
`NodeExternalJobCompleted` for the router. Prefer single-use callback URLs. See
[executions](executions.md).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> registered : node registers job
    registered --> resumed : completion event
    registered --> failed : timeout_at passed
    registered --> registered : heartbeat
    resumed --> [*]
    failed --> [*]
```

The diagram shows one pending job. A completion event resumes the step, and the sweeper fails a job whose
deadline has passed.

## Interfaces

| Interface | Purpose |
|---|---|
| Rules on the app bus | Deliver the events of the table above to the router queue. |
| `POST /pipelines/async-jobs/{event_source}/{job_id}/complete` | Webhook that publishes `NodeExternalJobCompleted`. Needs `pipelines:update`. |

## Errors

A record that raises is reported as a batch item failure and the queue redelivers it. After the queue's
maximum receive count it goes to the queue's dead-letter queue.

## Limits

| Limit | Value |
|---|---|
| Router batch size | 10 |
| Router reserved concurrency | 10 |
| Queue visibility timeout | 6 minutes |
| Sweeper period | 15 minutes |

## Related

- [Executions](executions.md)
- [Deployment](deployment.md)
- [Node behaviours](node-behaviours.md)
- [Events](events.md)
