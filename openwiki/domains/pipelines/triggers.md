---
type: Domain Topic
title: Pipeline triggers and execution starts
description: How events, manual requests, Re-runs and run groups become executions, how compound triggers
  decide a start, and how the trigger worker limits concurrency and chains.
status: draft
owners:
- media-platform
sources:
- id: trigger-handler
  title: backend/src/pipelines/workers/trigger/handler.py
  resource: ../../../backend/src/pipelines/workers/trigger/handler.py
- id: trigger-provisioner
  title: backend/src/pipelines/domain/trigger_provisioner.py
  resource: ../../../backend/src/pipelines/domain/trigger_provisioner.py
- id: trigger-conditions
  title: backend/src/pipelines/domain/trigger_conditions.py
  resource: ../../../backend/src/pipelines/domain/trigger_conditions.py
- id: trigger-loops
  title: backend/src/pipelines/domain/trigger_loops.py
  resource: ../../../backend/src/pipelines/domain/trigger_loops.py
- id: trigger-reconciler
  title: backend/src/pipelines/workers/trigger_reconciler/handler.py
  resource: ../../../backend/src/pipelines/workers/trigger_reconciler/handler.py
- id: trigger-state-repository
  title: backend/src/pipelines/infra/trigger_state_repository.py
  resource: ../../../backend/src/pipelines/infra/trigger_state_repository.py
- id: trigger-enqueue
  title: backend/src/pipelines/infra/trigger_enqueue.py
  resource: ../../../backend/src/pipelines/infra/trigger_enqueue.py
- id: trigger-pipeline-route
  title: backend/src/pipelines/api/routes/trigger_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/trigger_pipeline.py
- id: launch-subjects
  title: backend/src/pipelines/domain/launch_subjects.py
  resource: ../../../backend/src/pipelines/domain/launch_subjects.py
- id: trigger-envelope
  title: layers/shared-utilities/python/shared_utilities/trigger_envelope.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/trigger_envelope.py
- id: trigger-rejected-schema
  title: contracts/events/trigger-rejected.schema.json
  resource: ../../../contracts/events/trigger-rejected.schema.json
---

# Pipeline triggers and execution starts

## Overview

Every execution of a deployed pipeline starts in the trigger worker. The API never calls
`sfn:StartExecution`. A manual start, a Re-run, a batch retry and a run-group launch all enqueue a
`PipelineTriggerRequested` message, so subject stamping, run-group identity and variable resolution cannot
differ between the manual and the event path.

Each pipeline has one trigger queue and one trigger function. The deploy worker creates one EventBridge
rule per trigger node, and all of the rules feed the same queue.

## Rules and behaviour

**Trigger types.** The deploy worker builds each rule's event pattern from the trigger node's
configuration, and every pattern is scoped to the tenant.

| Trigger node | Event the rule matches |
|---|---|
| `manual-trigger` | `PipelineTriggerRequested` of one pipeline, source `media-lake.pipelines`. |
| `agent-trigger` | `AgentTriggerRequested` of one pipeline. |
| `connector-ingest-trigger` | Connector events selected by `ingest_events`. |
| `connector-event-trigger` | Events of the connectors service. |
| `representation-registered-trigger` | `RepresentationRegistered` with the configured representation types. |
| `asset-conditions-trigger` and `metadata-trigger` | Asset events that bear on the declared conditions. See compound triggers below. |
| `service-event-trigger` | Events of the configured service. |
| `pipeline-event-trigger` | Events of other pipelines. |
| `batch-settled-trigger` | `BatchSettled`, narrowed by the selectors below. |
| `webhook-trigger` | The webhook event of the webhooks service. |
| `schedule-trigger` | No event pattern. It uses a schedule expression, and a scheduler entry enqueues a message at the configured time. |

A pipeline with several trigger nodes keeps one rule per trigger in the same queue. Whichever rule
matched, the worker writes the same `trigger-output/3` envelope as the first trigger's `output.json` and
seeds every entry node with it. An event that carries no envelope gets one synthesized from
`detail.asset_id`. The pipeline body does not name its triggers.

**Connector ingest events.** `ingest_events` selects any of `ObjectIngested` (the default),
`ObjectIngestStarted` (the first part of a multipart upload registered the asset) and
`ObjectIngestCompleted`. An unknown value is an error. When Started and Ingested are both selected, the
rule adds a `detail.$or` on `ingest_phase` (`started`, `ingested`, or absent for a whole-object ingest), so
the `ObjectIngested` that finalizes an upload that already started (`ingest_phase: finalized`) does not
start a second run. `decodable_from_start` takes `any`, `only` or `exclude`. `only` adds `[true]`.
`exclude` adds a `$or` of `[false]` and `exists: false`, because EventBridge rejects `anything-but` with a
boolean, so events without the flag still match. The filter is combined with the once-per-object `$or` as
a cross product.

**Batch-settled selectors.** The pattern always matches `BatchSettled` from `media-lake.pipelines` for the
tenant. It narrows on `kind` (`batch_kinds`), `state` (`states`), `batch_source.pipeline_id`
(`source_pipelines`) and `produced.purposes` (`produced_purposes`, true when any produced representation
has one of them). An empty selector is left out, which means any. `counts.total >= min_members` is added
only when `min_members` is greater than 1. The event already carries a `trigger-output/3` envelope, so the
worker starts the run without synthesizing one, and the run acts on every member. The initiator is read from
`initiator_user_id` and falls back to `triggered_by`.

**Start path.** For each message the worker:

1. parses the envelope and resolves the subjects, correlation id, cause and trigger depth;
2. refuses a start deeper than `TRIGGER_MAX_HOP_DEPTH` (default 8), acks it and publishes `TriggerRejected`
   with reason `hop_limit_exceeded`;
3. admits the start against the pipeline's concurrency ceiling (`MAX_CONCURRENT_EXECUTIONS`, default 40)
   through a reservation ledger, because a burst that is counted only by listing overshoots the ceiling;
4. writes the trigger payload to S3 under the execution prefix and seeds each entry node's `input.json`;
5. starts the state machine with only the execution context, under a deterministic execution name.

The start directives that only this worker honours are `execution_name`, `state_machine_arn_override`
(a frozen version or alias ARN that is never re-resolved), `run_group_id`, `test_input_source` and
`re_driven_from`.

**Concurrency back-pressure.** A pipeline at its ceiling is the normal result of a burst. The worker
re-queues a throttled message with a delay and does not fail it. The delay starts at
`TRIGGER_RETRY_BASE_SECONDS` (20) and doubles, up to `TRIGGER_RETRY_MAX_SECONDS` (900, the SQS maximum).
The worker counts the retries in its own message attribute `TriggerRetryAttempt` and not in the SQS
receive count, because re-queueing creates a new message and the receive count would reset. After
`TRIGGER_MAX_RETRY_ATTEMPTS` (50) attempts the message is dead-lettered and `TriggerRejected` is published
with reason `throttle_exhausted`. The reservation lasts `TRIGGER_RESERVATION_SECONDS` (120), longer than the
function's 60 s timeout, so a crashed starter's reservation outlives the start it guarded. An unavailable
concurrency check takes the same re-queue path.

**Subjects.** A start carries subjects as platform references. Trigger subjects accept an entity reference
as well as an asset; assets are probed first. A domain event with a `ref` (`CollectionItemAdded`,
`ReviewSubjectDecided`) is honoured: the worker keeps an asset segment when the pipeline's trigger declares
`asset_segment` among its subject kinds (the deploy forwards `TRIGGER_SUBJECT_KINDS`) and collapses to the
owning asset otherwise. An entity `ref` is ignored when the declared kinds do not include `entity`.

A Collections event that names no asset or entity (`CollectionCreated`, `CollectionUpdated`,
`CollectionRuleStateChanged`, source `media-lake.collections`) starts a run on the collection: the envelope has no
subject, its params carry `collectionId`, and the trigger output exposes it as `collectionId`. Another source that
carries a `collection_id` is still refused.

A trigger that opts into `segment_rows` starts one execution per row of a published segment version, up to
`MAX_SEGMENT_ROW_FANOUT` (500), each with an asset-segment subject.

**Compound triggers.** `asset-conditions-trigger` starts a run for an asset exactly once when all of its
declared conditions hold on that asset, in any arrival order. A condition is `representation` (a purpose
is registered) or `metadata` (a namespace is at the `production` alias). A metadata condition may carry
`where` predicates with the operators `eq`, `ne`, `in`, `not_in`, `gt`, `gte`, `lt`, `lte`, `exists` and
`absent`. `metadata-trigger` is the same machine with one metadata condition, `watchFields`, and a `rerun`
policy: `once` starts one run per asset, and `on_change` starts again on a write that changes a watched
field or newly satisfies `where`. Each observation records the watched values, so the consumer is told what
changed.

The state of each asset is one row of the `pipeline-trigger-state` table. The generation is the digest of
every condition's current observation and the trigger's configuration fingerprint. The start name derives
from the generation, so Step Functions' own uniqueness is a second backstop. Writes use an optimistic
`revision`, so two concurrent deliveries serialize on a conditional put.

**Explicit starts on compound triggers.** A start is explicit when it carries `re_driven_from` or
`run_group_id`, or is a `PipelineTriggerRequested`. The reconciler's `TriggerReconcileRequested` is not
explicit. Folding an explicit start into the row would start nothing: a run-group or manual start matches
none of the conditions, and a Re-run replays an event that the row has already consumed. The worker
therefore decides an explicit start without touching the row.

- A Re-run reads the trigger node's `output.json` that the original run wrote and replays its `conditions`
  and `generation`. It pins the representation and metadata versions that the original decided on.
- Every other explicit start, and a Re-run whose original wrote no snapshot, reads the asset over the
  platform API, only the reads that its condition kinds need. `evaluate_explicit_start` then requires every
  condition, the `where` of every metadata condition and `requireSharedSource` to hold. The `rerun` policy
  does not apply, because it governs which writes start the pipeline by themselves.
- The row gets no lease and no started generation. The automatic path still starts by itself when a newer
  fact arrives.
- When a condition fails or the asset read answers 404, nothing starts, the metric
  `TriggerExplicitStartRefused` is counted and the unmet conditions are logged. A run-group member moves to
  `failed_start` with `error_class: ConditionsNotSatisfied`, so `retry-failed` can start it once the asset
  is ready. Any other read failure is retried with the throttle back-off (`ConditionsReadPending`) and the
  member stays `pending`. No `TriggerRejected` is published for a refusal, because its `reason` enum has no
  matching value.

**Reconciler.** Delivery of the constituent events is not guaranteed, so `trigger_reconciler` runs every 15
minutes and repairs rows that are stuck for longer than `TRIGGER_RECONCILE_GRACE_MINUTES` (20). It repairs
at most `TRIGGER_RECONCILE_MAX_REPAIRS` (200) rows per run, in two ways.

- A row that is `eligible` and never leased, or `pending_start` with an expired lease, is re-driven by a
  `TriggerReconcileRequested` message on the pipeline's trigger queue.
- A row that misses exactly one condition has that condition read from the Assets service and recorded as
  an observation. If the row becomes eligible, it is re-driven in the same pass. A row that misses every
  condition has seen nothing, and the reconciler leaves it, so it does not poll every asset of the tenant.

**Self-loops.** At deploy, `trigger_loops` compares the facts a pipeline listens to with the facts its body
writes: the namespaces of `update-asset-metadata` (`namespace`, `segmentsNamespace`) and the purposes of
`representation-register` (`addPurposes`, `outputPurposes`). A match is `PIPE_SELF_LOOP`. A loop that spans
pipelines cannot be decided from one body, so the runtime hop limit catches it.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> eligible : all conditions observed
    eligible --> pending_start : lease taken
    pending_start --> started : execution started
    pending_start --> pending_start : start fails, lease expires
    started --> eligible : newer observation, new generation
```

The diagram shows the state of one asset's row in the trigger-state table. A start failure leaves
`pending_start` with an expiring lease, so the next delivery or the reconciler resumes the same start.

## Interfaces

| Route | Behaviour |
|---|---|
| `POST /pipelines/{pipelineId}/executions` | Validates that the pipeline exists, the caller may trigger it, the status is `deployed` and a state machine exists, then enqueues `PipelineTriggerRequested` and answers `202`. |
| `POST /pipelines/executions/{executionId}/retry` | Re-run. See [executions](executions.md). |
| `POST /pipelines/run-groups` | See [run groups](run-groups.md). |
| `POST /pipelines/{pipelineId}/agent-run` | Publishes `AgentTriggerRequested`. See [authoring](authoring.md). |

## Errors

| Outcome | Meaning |
|---|---|
| `TriggerRejected` with `envelope_invalid` | The message carries an envelope that cannot be parsed. |
| `TriggerRejected` with `hop_limit_exceeded` | The chain of event-caused starts is deeper than the limit. |
| `TriggerRejected` with `throttle_exhausted` | The message waited through the maximum number of retries. |
| `ExecutionThrottled` | The pipeline is at its ceiling. The message is re-queued. |
| `ConditionsNotSatisfied` | A compound trigger's conditions do not hold for an explicit start. |

## Limits

| Limit | Value |
|---|---|
| Concurrent executions per pipeline | Default 40, from the pipeline setting `max_concurrent_executions` |
| Hop depth | Default 8 (`TRIGGER_MAX_HOP_DEPTH`) |
| Retry attempts under back-pressure | 50 |
| Retry delay | 20 s, doubling, at most 900 s |
| Reservation lifetime | Default 120 s (`TRIGGER_RESERVATION_SECONDS`) |
| Row fan-out of a segment version | 500 |

## Related

- [Run groups](run-groups.md)
- [Executions](executions.md)
- [Deployment](deployment.md)
- [Events](events.md)
