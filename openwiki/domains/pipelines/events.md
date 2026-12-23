---
type: Domain Reference
title: Pipelines events
description: The events the Pipelines service publishes and consumes, how each is delivered, and a
  generated example.
status: draft
owners:
- media-platform
sources:
- id: pipelines-events
  title: backend/src/pipelines/domain/events.py
  resource: ../../../backend/src/pipelines/domain/events.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
- id: trigger-enqueue
  title: backend/src/pipelines/infra/trigger_enqueue.py
  resource: ../../../backend/src/pipelines/infra/trigger_enqueue.py
- id: execution-event-processor
  title: backend/src/pipelines/workers/execution_event_processor/handler.py
  resource: ../../../backend/src/pipelines/workers/execution_event_processor/handler.py
- id: batch-settlement-worker
  title: backend/src/pipelines/workers/batch_settlement/handler.py
  resource: ../../../backend/src/pipelines/workers/batch_settlement/handler.py
- id: realtime-domain
  title: backend/src/pipelines/domain/realtime.py
  resource: ../../../backend/src/pipelines/domain/realtime.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: batch-settled-schema
  title: contracts/events/batch-settled.schema.json
  resource: ../../../contracts/events/batch-settled.schema.json
- id: trigger-rejected-schema
  title: contracts/events/trigger-rejected.schema.json
  resource: ../../../contracts/events/trigger-rejected.schema.json
- id: step-failure-handled-schema
  title: contracts/events/step-failure-handled.schema.json
  resource: ../../../contracts/events/step-failure-handled.schema.json
- id: resource-renamed-schema
  title: contracts/events/resource-renamed.schema.json
  resource: ../../../contracts/events/resource-renamed.schema.json
- id: node-run-completed-schema
  title: contracts/events/node-run-completed.schema.json
  resource: ../../../contracts/events/node-run-completed.schema.json
---

# Pipelines events

## Published events

The event classes live in `backend/src/pipelines/domain/events.py`. Each carries the source
`media-lake.pipelines` unless the table says otherwise. Several routes and workers also publish an event
as a plain dictionary with the same source.

| Detail type | Published by | When |
|---|---|---|
| `PipelineCreated` | Create and clone routes | A pipeline is created without template lineage, or cloned. |
| `PipelineCreatedFromTemplate` | Create route | A pipeline is created with a template id. It replaces `PipelineCreated`. It carries `source_template_id` and `source_template_version`. |
| `PipelineUpdated` | Update and rollback routes | The definition or metadata changed. |
| `PipelineDeleted` | Delete route, deploy worker | A pipeline is removed. |
| `PipelineDeployed` | Deploy worker | A deploy finished and the manifest is stored. |
| `PipelineDeploymentFailed` | Deploy worker | A deploy, redeploy, test or undeploy failed. It carries the error code, stage and message. |
| `PipelineToggled` | Enable and disable routes | The `active` flag changed. |
| `PipelineAliasUpdated` | Alias route | An alias moved. It is the audit event of a promotion. |
| `ExecutionStarted` | `execution_event_processor` | An execution row is created. |
| `ExecutionCompleted` | `execution_event_processor` | An execution succeeded. |
| `ExecutionFailed` | `execution_event_processor` | An execution failed, timed out or was aborted. |
| `ExecutionRedriven` | Resume and retry routes | A Resume or a Re-run was requested. |
| `ExecutionAborted` | Abort route | An abort was requested. |
| `AgentTriggerRequested` | Agent-run route | The interface agent launches a pipeline. The rule of the pipeline's `agent-trigger` matches it. |
| `BatchSettled` | `batch_settlement` | A run group settled. Contract `openwiki/contracts/batch-settled.md`. |
| `NodeExternalJobCompleted` | Async webhook route, `execution_event_processor` | A job that a node waits on ended. The source is `media-lake.nodes`. |
| `TriggerRejected` | Trigger worker | A start was refused. The reasons are `envelope_invalid`, `hop_limit_exceeded` and `throttle_exhausted`. Schema `contracts/events/trigger-rejected.schema.json`. |
| `StepFailureHandled` | The compiled state machine | A failure was caught and the run continues. Schema `contracts/events/step-failure-handled.schema.json`. |
| `ReplayInvalidationIssued` | Replay invalidation route | An invalidation was made or denied. It is an audit event. |
| `ResourceRenamed`, `ResourceDeleted` | `name_history_relay` | A committed name revision or tombstone row. Schemas `contracts/events/resource-renamed.schema.json` and `contracts/events/resource-deleted.schema.json`. |
| `NodeRunStarted`, `NodeRunCompleted`, `NodeRunFailed` | The node middleware | A node attempt started or ended. Contracts `openwiki/contracts/node-run-started.md` and `openwiki/contracts/node-run-completed.md`. |
| `RealtimePublishRequested` | `execution_realtime_publisher` | One envelope per channel for an execution or node-run event. |

`PipelineTriggerRequested` is not published to the bus by the API. The API writes it directly to the
pipeline's trigger queue in the shape of an EventBridge message. See [triggers](triggers.md). The
reconciler's `TriggerReconcileRequested` is written to the same queue in the same way.

## Consumed events

| Consumer | Source and detail type | Effect |
|---|---|---|
| `execution_event_processor` | `aws.states` `Step Functions Execution Status Change` | Creates and closes execution rows. The satellite forwarding rule delivers events of other Regions. |
| `step_io_ingest` | `media-lake.pipelines` `NodeRunStarted`, `NodeRunCompleted`, `NodeRunSucceeded`, `NodeRunFailed` | Writes the I/O attributes of step rows. |
| `execution_realtime_publisher` | `media-lake.pipelines` `ExecutionStarted`, `ExecutionCompleted`, `ExecutionFailed` and the node-run types | Republishes as realtime envelopes. |
| `playback_coverage_reconciler` | `media-lake.pipelines` `ExecutionCompleted`, `ExecutionFailed` | Verifies coverage of a finished run. |
| `batch_settlement` | `media-lake.pipelines` `ExecutionCompleted`, `ExecutionFailed` with `run_group_id` | Records outcomes. |
| `step_failure_handled` | `media-lake.pipelines` `StepFailureHandled` | Stamps `failure_handled` on a step row. |
| `produced_asset_ingest` | `media-lake.assets` `RepresentationRegistered`, `RepresentationReaffirmed`, `RepresentationSuperseded`, `AssetCreated` | Fills `produced_assets`. |
| `model_cost_ingest` | `media-lake.models` `ModelInvoked` | Writes model-cost rows. |
| `adopt_node_patch` | The Nodes service `NodeCreated`, `NodeUpdated` | Adopts a patch version. |
| `async_job_router` | The sources of [async jobs](async-jobs.md) | Resumes a paused step. |
| Per-pipeline trigger rules | The events that each trigger node selects | Start executions. See [triggers](triggers.md). |

`contracts/consumers.json` registers the domain as a consumer of `node-run-completed`. The domain
consumes no asset or data-subject erasure event: the unwired `executions_erasure` worker was deleted.

## Delivery

The central bus delivers to queues with batch item failure reporting. Each consumer queue has a dead-letter
queue, and the queues use a visibility timeout of 330 seconds where the consumer's timeout is longer than
the default. The per-pipeline queues that the provisioner creates have a visibility timeout of 300 seconds and
keep messages for 14 days. A pipeline's own trigger queue is described in [deployment](deployment.md).

## Examples

<!-- generated:event-example:batch-settled:begin -->
### Emitted event example: `BatchSettled`

Schema-valid `detail` from the event contract (`openwiki/contracts/batch-settled.md`); published with `source: media-lake.pipelines`:

```json
{
  "tenant_id": "t-0a1b2c3d",
  "batch_id": "batch-123",
  "kind": "run_group",
  "state": "settled",
  "created_by": "<created_by>",
  "permissions_snapshot": [
    "<permissions_snapshot>"
  ],
  "batch_source": {},
  "counts": {
    "total": 1,
    "succeeded": 1,
    "failed": 1,
    "failed_start": 1
  },
  "members": [
    {
      "ref": {
        "kind": "asset",
        "assetId": "<assetId>"
      },
      "ref_key": "<ref_key>",
      "outcome": "succeeded"
    }
  ],
  "produced": [
    {
      "asset_id": "asset-01HZX4Y2K3",
      "kind": "asset",
      "purposes": [
        "<purposes>"
      ],
      "execution_id": "execution-123"
    }
  ],
  "settled_at": "2026-09-06T12:00:00Z",
  "envelope": {
    "schema": "trigger-output/3",
    "origin": {
      "kind": "batch"
    },
    "subjects": [
      {
        "kind": "asset"
      }
    ]
  }
}
```
<!-- generated:event-example:batch-settled:end -->

## Related

- [Overview](overview.md)
- [Triggers](triggers.md)
- [Run groups](run-groups.md)
- [Architecture](architecture.md)
