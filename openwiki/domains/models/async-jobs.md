---
type: Domain Topic
title: Models async jobs
description: The queue, workers, leases, poll generations, deadlines, sweeper, dead-letter
  consumer and provider-task runner that execute long model invocations.
status: draft
owners:
- media-platform
sources:
- id: enqueue-job
  title: backend/src/models/application/enqueue-job.ts
  resource: ../../../backend/src/models/application/enqueue-job.ts
- id: job-redrive
  title: backend/src/models/application/job-redrive.ts
  resource: ../../../backend/src/models/application/job-redrive.ts
- id: job-lifecycle
  title: backend/src/models/application/job-lifecycle.ts
  resource: ../../../backend/src/models/application/job-lifecycle.ts
- id: job-deadlines
  title: backend/src/models/domain/job-deadlines.ts
  resource: ../../../backend/src/models/domain/job-deadlines.ts
- id: job-status
  title: backend/src/models/domain/job-status.ts
  resource: ../../../backend/src/models/domain/job-status.ts
- id: run-job
  title: backend/src/models/workers/async-job-worker/run-job.ts
  resource: ../../../backend/src/models/workers/async-job-worker/run-job.ts
- id: provider-task
  title: backend/src/models/workers/async-job-worker/provider-task.ts
  resource: ../../../backend/src/models/workers/async-job-worker/provider-task.ts
- id: async-job-sweeper
  title: backend/src/models/workers/async-job-sweeper/index.ts
  resource: ../../../backend/src/models/workers/async-job-sweeper/index.ts
- id: async-job-dlq
  title: backend/src/models/workers/async-job-dlq/index.ts
  resource: ../../../backend/src/models/workers/async-job-dlq/index.ts
- id: async-job-wake
  title: backend/src/models/workers/async-job-wake/index.ts
  resource: ../../../backend/src/models/workers/async-job-wake/index.ts
- id: invocation-repository
  title: backend/src/models/infra/invocation-repository.ts
  resource: ../../../backend/src/models/infra/invocation-repository.ts
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
---

# Models async jobs

## Overview

Any invocation that can outlast the API Gateway limit of 29 seconds runs as a job. The API writes
a job record, sends a message to the `models-async-jobs` queue and returns 202. The
`async-job-worker` Lambda runs the invocation, and long provider operations make the worker park
the job and re-drive itself through the same queue until the provider finishes.

## Rules and behaviour

### Components

| Component | Trigger | Role |
|---|---|---|
| `async-job-worker` | The jobs queue, batch size 1, up to 500 concurrent invocations | Runs queued `/invoke`, generation, embedding, batch, transcription, video analysis, audio analysis and runtime-model calls. 15 minute timeout, 1,024 MB. `RecursiveLoop` is set to `Allow` because the worker re-drives itself through its own queue, and without it Lambda stops the chain after about 16 hops and the sweeper closes live jobs as `JOB_TIMEOUT`. |
| `async-job-dlq` | The dead-letter queue, batch size 10 | Records `WORKER_FAILED` on each job that never completed, unless the job is already terminal or its lease is live. Publishes the terminal events. |
| `async-job-sweeper` | EventBridge, every 5 minutes | Closes jobs that are past their deadline with no live lease. |
| `async-job-wake` | The wake queue, batch size 10 | Re-queues a provider job when its verified callback arrives. |
| `cost-aggregator` | `ModelInvoked` events | Updates the cost aggregates. |

The jobs queue has a visibility timeout of 16 minutes, which is longer than the worker timeout,
and a retention of 14 days. A shorter timeout would hand the message to a second worker while the
first still runs it, and the provider would be called and billed twice. The queue has no
escalator on its dead-letter queue, because two consumers on one queue would split its messages
and leave jobs unclosed. The wake queue has a 6 minute visibility timeout and a retention of one
day.

### Job lifecycle

```mermaid
stateDiagram-v2
  [*] --> queued: createJob
  queued --> processing: worker takes the lease
  processing --> processing: park and re-drive
  processing --> succeeded: provider result stored
  processing --> failed: error, deadline or DLQ
  queued --> failed: deadline or DLQ
  succeeded --> [*]
  failed --> [*]
```

The diagram shows the four job statuses. A parked job stays `processing` while its message waits
in the queue.

- **Enqueue.** `enqueueJob` resolves the model, checks the policy, validates the mode against the
  model, writes the job record and sends the message. A model that is removed, not invocable, or
  gated is refused before a job exists. A failed send marks the job failed with `JOB_ENQUEUE_FAILED`
  rather than leaving it queued.
- **Lease.** A worker takes a lease on the record with a conditional write before it calls a
  provider. A second delivery of the same message is refused as `leased`.
- **Terminal transitions.** `markSucceeded` and `markFailed` write the status, remove the sweep
  attributes and release the lease in one update. Both are conditional on the job not already being
  terminal.
- **Announcements.** A terminal job publishes `ModelJobCompleted`. A failed one also publishes
  `ModelInvocationFailed`. The pipelines async job router consumes `ModelJobCompleted`.
- **Effective status.** `effectiveJobStatus` reads a `queued` or `processing` job past its
  `deadlineAt` as `failed` with `JOB_TIMEOUT`, unless a lease is live. The single-job read and the
  list read share the rule, and the sweeper applies the same rule before it closes a job.

### Poll generation

Each job record has `pollGeneration`, starting at 0. A message may carry a generation. Every
re-drive goes through `redriveJob`: it sends the message at generation `G+1` and then raises the
record to `max(current, G+1)` with a conditional update that applies only to unfinished jobs. The
send comes first, so a lost bump leaves both messages valid.

The worker's lease write adds the condition `attribute_not_exists(pollGeneration) OR
pollGeneration <= :payloadGen` when the message carries a generation. A refusal maps to a
`superseded` transition error. The worker drops the delivery, increments the
`SupersededMessagesDropped` metric, and makes no provider call, no failure and no announcement.

A message that carries a generation and is refused as `leased` is current, because the
superseded check runs first, and it may be the only current message. The worker therefore does not
drop it. It sends the same payload again with a delay until the holder's lease ends plus 5 seconds,
clamped to 1 to 900 seconds, and increments `LeasedMessagesDeferred`. When the holder parks, the
copy becomes superseded. When the holder finishes, the copy finds the job terminal. When the
holder dies, the copy runs once the lease expires. A leased message without a generation is an
initial enqueue and is dropped, because it is always accepted on redelivery. The wake worker holds
`dynamodb:UpdateItem` on the invocations table for the bump.

### Deadlines

`deadlineMsFor(invocationType, provider)` returns the bound for a job, and every bound adds 5
minutes of slack. A pickup moves the deadline out to the later of the stored value and now plus
the bound. A parked job's heartbeat sets the deadline to the worker runtime of 15 minutes plus the
re-drive delay plus the slack. A job that waits in the queue has an allowance of 6 hours by
default, overridable with `ASYNC_JOB_MAX_QUEUE_WAIT_MS`.

| Job | Bound before slack |
|---|---|
| Embedding | 100 polls at 60 seconds |
| Audio separation and audio structure, `text_generation`, `image_segmentation`, image generation and transcription on the `internal` provider | 120 polls at 60 seconds |
| Amazon Transcribe batch transcription | 90 polls at 20 seconds |
| Video analysis on TwelveLabs | 180 polls at 30 seconds |
| Video analysis on Bedrock | The worker runtime of 15 minutes |
| AudioShake separation, diarization, music detection, music identification, transcription and alignment | 400 polls at 20 seconds |
| Everything else, including the internal ONNX modes | The worker runtime of 15 minutes |

### Sweeper

The sweeper queries `SweepIndex` for the due jobs of each of the four shards, oldest deadline
first, with a server-side filter that skips live leases. It handles at most 200 jobs per run. Each
shard gets an equal share of the budget, and budget that a quiet shard leaves unused goes to shards
that still have due rows. For each job past its deadline with no live lease it calls `markFailed`
with `onlyIfLeaseExpired`, then announces `JOB_TIMEOUT` with status 504 and the retryable flag. It
emits the `StaleJobsFound` metric. A job without a parseable deadline is not in the index and is
never closed.

### Provider-task runner

`runProviderTask` drives every job whose provider performs the work outside the worker. Each
provider supplies a `ProviderTaskAdapter` with `start`, `check`, optional `completed` and `cancel`,
`classify`, `combine`, `failure`, `timeout` and a timing policy.

| Job | Adapter | Policy |
|---|---|---|
| Image, audio and video generation | `queued-media.ts` | Inline wait of 60 seconds for images, 300 for audio and 10 for video (overridable with `MEDIA_INLINE_WAIT_SECONDS_{KIND}`). Backstop poll every 20 seconds, or 180 seconds when a callback is expected. At most 180 pickups. |
| Embeddings | `embed-processor.ts` | One unit per item. Re-drive every 60 seconds. Throttle delay 30 to 60 seconds. At most 100 pickups. |
| Batch transcription | `processors/transcribe.ts` | Re-drive every 20 seconds. At most 90 pickups. |
| Source separation and audio structure | `audio-processor.ts` | Start and park. Re-drive every 60 seconds. At most 120 pickups. |
| Video analysis | `processors/video-analysis.ts` | Start and park. Re-drive every 30 seconds. At most 180 pickups, and 10 for Bedrock. |
| Synchronous media providers | `runSynchronousTask` | Done at start. A provider rate refusal parks the job for 30 seconds or the `Retry-After` value, at most 20 times. |

The runner stores each unit's handle as soon as the provider accepts it, before any wait. It never
starts a unit that already has a handle. It parks on a throttled start or read, after `Retry-After`
when given, capped at 900 seconds. It collects every failed unit into one adapter error. At the
pickup cap it starts nothing, reads once more, cancels what still runs where the provider can
cancel, and fails with the adapter's timeout error. Bedrock embedding starts send a
`clientRequestToken` of `{jobId}-{index}`, and a fan-out unit's key is always scoped to the unit.
A provider rate refusal is an HTTP 429 or an AWS throttling error name, and a storage `SlowDown`
is not one.

Pipeline nodes that queue a job share `medialake_node_core.models_jobs`, which holds the handle,
the incoming-handle check, the finished-job read and the offloaded-result read. The
`image-generation`, `analyze-text` and `analyze-video` nodes use it.

### Callbacks

A provider callback reaches the worker through the webhooks service. The service publishes
`WebhookReceived` with `kind: callback` and `event_source: media-lake.models`. An EventBridge rule
sends it to the wake queue. The wake worker re-queues the job at once. `mintJobCallback` creates
the callback URL, which is valid for six hours. When `MODELS_PROVIDER_CALLBACKS` is `false`, or
minting fails, the job finishes by polling.

### Internal ONNX inference

`internal-inference-processor.ts` runs `audio-segment`, `audio-embed`, `text-segment` and
`audio-align` on digest-pinned container Lambdas through the `internal-lambda` transport. These
modes are async-only because the API Gateway limit, not the model latency, is the constraint, and
each finishes inside one worker invocation. ONNX artifact ARNs resolve through SSM parameters.

## Interfaces

| Route | Purpose |
|---|---|
| `GET` `/models/jobs` | List jobs of the tenant with cursor pagination and a status filter. |
| `GET` `/models/jobs/{jobId}` | Read one job, with optional `waitSeconds`. |
| `POST` `/models/jobs/{jobId}/save` | Save generated media. See [Invocation](invocation.md). |

## Errors

| Code | Meaning |
|---|---|
| `JOB_TIMEOUT` | The job passed its deadline and its worker was lost. Resubmit. |
| `JOB_ENQUEUE_FAILED` | The job record was written but the message could not be sent. |
| `WORKER_FAILED` | The worker did not complete the job after repeated attempts. |
| `MODEL_TIMEOUT` | The worker abandoned the call to stay alive long enough to record the outcome. Not retryable. |

## Limits

| Limit | Value |
|---|---|
| Worker concurrency | 500 |
| Worker timeout | 15 minutes |
| Sweep shards | 4 |
| Sweeper batch | 200 jobs |
| Job queue wait allowance | 6 hours |

## Related

- [Data model](data-model.md)
- [Invocation](invocation.md)
- [Providers](providers.md)
- [AudioShake](audioshake.md)
- [Events](events.md)
