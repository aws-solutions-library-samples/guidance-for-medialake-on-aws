---
type: Domain Topic
title: Step failures, the step DLQ and auto-redrive
description: How the compiled state machine retries failures by error class and ends the run at the failed
  node, how a failed step becomes a dead-letter record, and how the redrive worker resumes or escalates it.
status: draft
owners:
- media-platform
sources:
- id: retry-taxonomy
  title: backend/src/pipelines/domain/retry_taxonomy.py
  resource: ../../../backend/src/pipelines/domain/retry_taxonomy.py
- id: error-classes-contract
  title: contracts/errors/error-classes.json
  resource: ../../../contracts/errors/error-classes.json
- id: step-dlq-domain
  title: backend/src/pipelines/domain/step_dlq.py
  resource: ../../../backend/src/pipelines/domain/step_dlq.py
- id: step-dlq-infra
  title: backend/src/pipelines/infra/step_dlq.py
  resource: ../../../backend/src/pipelines/infra/step_dlq.py
- id: step-dlq-redrive
  title: backend/src/pipelines/workers/step_dlq_redrive/handler.py
  resource: ../../../backend/src/pipelines/workers/step_dlq_redrive/handler.py
- id: sfn-history
  title: backend/src/pipelines/infra/sfn_history.py
  resource: ../../../backend/src/pipelines/infra/sfn_history.py
- id: execution-event-processor
  title: backend/src/pipelines/workers/execution_event_processor/handler.py
  resource: ../../../backend/src/pipelines/workers/execution_event_processor/handler.py
- id: step-failure-handled
  title: backend/src/pipelines/workers/step_failure_handled/handler.py
  resource: ../../../backend/src/pipelines/workers/step_failure_handled/handler.py
- id: failure-handled-domain
  title: backend/src/pipelines/domain/failure_handled.py
  resource: ../../../backend/src/pipelines/domain/failure_handled.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: step-failure-handled-schema
  title: contracts/events/step-failure-handled.schema.json
  resource: ../../../contracts/events/step-failure-handled.schema.json
---

# Step failures, the step DLQ and auto-redrive

## Overview

A node reports a failure with one of six error classes. The compiler maps each class to a Step Functions
`Retry` entry, so each class has its own retry shape. When a run ends failed, the service writes one
dead-letter record per failed step to that pipeline's own step DLQ. A worker then redrives the execution
automatically for the classes where a retry can help, and marks the others for human review. The classes
are described in [error classes](../../concepts/error-classes.md).

## Rules and behaviour

**Retry taxonomy.** The module `domain/retry_taxonomy.py` embeds the values of
`contracts/errors/error-classes.json`, because the deploy worker cannot read the contracts tree at run
time. A parity test keeps both copies equal.

| Error name | Class | Interval | Attempts | Backoff | Maximum delay |
|---|---|---|---|---|---|
| `NodeThrottledError` | throttled | 5 s | 6 | 2.0 | 300 s |
| `NodeTimeoutError` | timeout | 10 s | 3 | 2.0 | 120 s |
| `NodeTransientError` | transient | 2 s | 5 | 2.0 | 120 s |
| `NodePermanentError` | permanent | none | 0 | none | none |
| `NodeContractError` | contract | none | 0 | none | none |
| `NodeCredentialError` | credential | none | 0 | none | none |

The generator emits the non-retryable classes first with `MaxAttempts` 0, then one entry per retryable
class, most specific first, and the node's own generic retrier last. Each retryable entry also lists
Lambda-native aliases, such as `Lambda.TooManyRequestsException` for throttling, so a failure that happens
before the middleware runs gets the same back-off. `NodeTimeoutError` has no `States.Timeout` alias,
because a retry of a raw timeout on a `waitForTaskToken` state would register a wait against a dead job.
A node's task has no `Catch`. When its retries are spent, the run fails at that task. A redrive restarts at
the state that failed last, so Resume re-runs the failed node and the nodes after it and keeps the results
of the nodes that passed. A `Catch` into a `Fail` state would make that `Fail` state the last failed state,
and every redrive would fail there again. Only a wired failure output, `on_failure: continue` and a tolerant
join add a `Catch`, and a run that ends in the `Fail` state of a failure output cannot be resumed (see
[executions](executions.md)).

**Tolerated failures.** A step that continues after failure publishes `StepFailureHandled` right after the
`Catch`. The `step_failure_handled` worker consumes it through a queue and stamps `failure_handled` on the
failed step row. The state machine publishes the event before the history ingest has written the row, so
the row may be missing. That message is returned as a batch item failure and its visibility is cut to 20
seconds, so it returns quickly and not after the queue's 330 s visibility timeout. After the queue's maximum
receive count it goes to the queue's dead-letter queue, which alarms. A malformed event is logged and
dropped. The event contract is `contracts/events/step-failure-handled.schema.json`.

**Dead-letter records.** When a run ends failed, `execution_event_processor` writes one structured record
per failed step row to the pipeline's own step DLQ. The queue URL comes from the pipeline's resource
manifest, and a pipeline without a queue gets nothing. The record carries a disposition derived from the
step's error class.

| Class | Disposition |
|---|---|
| `throttled`, `transient` | `auto_redrive` |
| `timeout`, `permanent`, `contract`, `credential`, unknown or none | `human_review`, with a durable marker on the step row |

Two kinds of failed row are skipped. An intentional stop (`fail-execution`) is skipped before any record
is built. A synthetic failure row is skipped when its owner is itself among the failed rows. The synthetic
name is `{state}__failed`, the `Fail` state of a wired failure output. One whose owner
did not fail is kept and dead-lettered, because nothing else records that failure. Enqueueing is best
effort: errors are logged and swallowed, because the step rows already hold the failure.

**Auto-redrive decision.** `decide_auto_redrive` returns `HUMAN_REVIEW` unless the disposition is
`auto_redrive`, the execution's redrive count is below `MAX_AUTO_REDRIVES` (3), and the execution is within
`SFN_REDRIVE_WINDOW_SECONDS` (14 days). It returns `WAIT` while the cooldown has not elapsed. The cooldown
before redrive number n is 120 s times 2 to the power n, so 120, 240 and 480 s, capped at 3,600 s. It is
measured from the `stopDate` of `DescribeExecution`. The message's `failed_at` is only a fallback. It comes
from the epoch-0 step row, so it holds the first failure's time, and used alone it would let a redrive that
fails again immediately be redriven immediately. A message still cooling down is redelivered after the
queue's visibility timeout of 300 s.

**Redrive worker.** `step_dlq_redrive` is an SQS consumer. The provisioner wires each pipeline's step DLQ to
this one function with a per-pipeline event-source mapping, created and removed with the pipeline.

- A `human_review` message marks the step for human review without reading the execution.
- An `auto_redrive` message whose execution row is absent, or whose execution has no ARN, is marked for human
  review and acknowledged.
- For an `auto_redrive` message the worker calls `DescribeExecution`. `ExecutionDoesNotExist` and
  `InvalidArn` mark human review. Other errors redeliver. A `RUNNING` or `PENDING_REDRIVE` execution is
  redelivered, and a `SUCCEEDED` one is acknowledged with no action. The response's `redriveCount` is the
  count passed to `decide_auto_redrive`.
- The cap uses the execution's own `redriveCount`, which includes manual Resumes. The SQS receive count
  cannot serve as the cap, because every redrive that fails again dead-letters new messages whose receive
  count starts at 1.
- `redrive_execution` catches only `ClientError`. `ExecutionNotRedrivable`, `ExecutionDoesNotExist`,
  `InvalidArn` and `ValidationException` mark human review and acknowledge. Any other code (throttling,
  limits, access denied, server errors) re-raises and the record is a batch item failure.
- `_mark_human_review` writes the step's marker without catching errors. A transient Step Functions error
  re-raises for redelivery.

A plain node failure ends the run at the node's own task, so an auto-redrive re-runs that node. A run that
ended in a `{state}__failed` state restarts only that `Fail` state on a redrive, so the redrive does
nothing; the cap bounds it to three.

**Bounded history reads.** On a terminal status change, `execution_event_processor` reads the execution
history to complete the step timeline (`SfnGetHistorySource.get_step_states`). It passes the event's
`redriveCount` as `since_epoch`, or `LATEST_EPOCH` when absent.

- The read goes newest first and stops at the `ExecutionRedriven` or `ExecutionStarted` event that opens that
  epoch, so a terminal event costs about one call however often the execution was redriven. Earlier epochs
  are filled by their own terminal events.
- Every read uses pages of 1,000 events, where the API default is 100, and stops after
  `MAX_HISTORY_PAGES` (25).
- An incremental slice that never reaches an epoch opener returns nothing, and does not guess epoch 0.
- The processor emits the number of pages read as the metric `SfnHistoryPages`.

**Alarms.** The stack creates three alarms in `_create_step_dlq_redrive_monitoring`.

| Alarm | Condition |
|---|---|
| `step-dlq-auto-redrive-volume` | `StepDlqAutoRedriven` sum above 30 per 5 minutes. |
| `step-dlq-pipeline-redrive-volume` | The top series of `StepDlqAutoRedrivenByPipeline`, by `pipeline_id`, above 10 per 5 minutes. |
| `sfn-history-pages` | `SfnHistoryPages` above 1,500 per 5 minutes. The account publishes no Step Functions usage metric. |

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> recorded : failed step enqueued
    recorded --> waiting : auto_redrive, cooldown not elapsed
    waiting --> redriven : cooldown elapsed, count below 3
    redriven --> recorded : fails again
    recorded --> human_review : other class, cap reached or window passed
    waiting --> human_review : cap reached or window passed
    redriven --> [*] : execution succeeds
    human_review --> [*]
```

The diagram shows the path of one dead-letter record. A redrive that fails again creates a new record for
the same execution, and the execution's own redrive count decides when the cap stops the loop.

## Interfaces

| Route | Behaviour |
|---|---|
| `POST /pipelines/executions/{executionId}/resume` | Manual redrive. Counts toward the cap. See [executions](executions.md). |

## Errors

| Outcome | Meaning |
|---|---|
| Marked for human review | A definitive refusal, a disposition that is not `auto_redrive`, the cap, or an expired window. |
| Redelivered | A transient Step Functions error, a running execution, or a cooldown that has not elapsed. |

## Limits

| Limit | Value |
|---|---|
| Auto-redrives per execution | 3, counted with manual Resumes |
| Cooldown | 120 s doubling per redrive, at most 3,600 s |
| Redrive window | 14 days |
| History page size | 1,000 events |
| History pages per read | 25 |
| Step DLQ visibility timeout | 300 s |

## Related

- [Executions](executions.md)
- [Deployment](deployment.md)
- [Error classes](../../concepts/error-classes.md)
- [Events](events.md)
