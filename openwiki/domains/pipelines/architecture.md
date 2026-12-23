---
type: Domain Reference
title: Pipelines architecture
description: The components of the Pipelines service, what triggers each worker, the stores it uses, and
  code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-pipelines
sources:
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
- id: pipeline-trigger-build
  title: infra/constructs/content/pipeline_trigger_build.py
  resource: ../../../infra/constructs/content/pipeline_trigger_build.py
- id: pipelines-api-handler
  title: backend/src/pipelines/api/handler.py
  resource: ../../../backend/src/pipelines/api/handler.py
- id: pipelines-workers
  title: backend/src/pipelines/workers
  resource: ../../../backend/src/pipelines/workers
- id: pipelines-domain
  title: backend/src/pipelines/domain
  resource: ../../../backend/src/pipelines/domain
- id: pipelines-infra
  title: backend/src/pipelines/infra
  resource: ../../../backend/src/pipelines/infra
provenance:
  extracted:
  - '70 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '15 event class(es) defined in domain/events.py; 13 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, private_publish_helper, boto3_put_events, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: AssetCreated, ExecutionCompleted, ExecutionFailed, ExecutionStarted, ModelInvoked, NodeCreated, NodeRunCompleted, NodeRunFailed, NodeRunStarted, NodeRunSucceeded, NodeUpdated, RepresentationReaffirmed, RepresentationRegistered, RepresentationSuperseded, Step Functions Execution Status Change, StepFailureHandled, TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: ColdTier.EXECUTIONS_TABLE.'
  - '29 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Pipelines service.
---

# Pipelines architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Pipelines API function]
    api --> ptable[(pipelines table)]
    api -- invoke --> deploy[Deploy worker]
    api -- enqueue --> tqueue[Trigger queue per pipeline]
    deploy --> sfn[State machine and node functions]
    bus{{Event bus}} --> tqueue
    tqueue --> trig[Trigger worker]
    trig --> sfn
    sfn --> sfnbus[Step Functions status events]
    sfnbus --> proc[Execution event processor]
    sfn -- logs --> ingest[SFN events ingest]
    sfn -- NodeRun events --> bus
    proc --> etable[(executions table)]
    ingest --> etable
    etable -- stream --> stream[Indexer, dispatcher, archiver]
    stream --> os[(Search indices)]
    stream --> cold[(Cold tier)]
    stream --> journal[(Playback journal in S3)]
    proc --> bus
    bus --> settle[Batch settlement]
```

The diagram shows the API, the deploy worker that builds each pipeline's resources, the trigger path from
events to the state machine, and the execution workers that turn status and logs into rows, indices and
events.

## Runtime-created resources

Each deployed pipeline owns a state machine, node functions or container task definitions, a role, a trigger
queue and dead-letter queue, a trigger function, EventBridge rules and a step DLQ. The deploy worker creates
them and records them in the pipeline's resource manifest. They are not CDK resources. See
[deployment](deployment.md).

## Worker trigger map

Each directory under `backend/src/pipelines/workers` holds a `handler.py`. The table shows what
invokes each one. The trigger type is taken from the CDK event source, and not from the worker's name.

| Worker | Invoked by |
|---|---|
| `pipelines_search_indexer` | Stream of the pipelines table. Batch 25, 3 retries, dead-letter queue. |
| `name_history_relay` | Stream of the pipelines table. |
| `execution_stream_dispatcher` | Stream of the executions table. Batch 25, 3 retries, dead-letter queue. |
| `execution_archiver` | Stream of the executions table. Batch 25, 3 retries, dead-letter queue. |
| `execution_event_processor` | Queue of Step Functions status changes, from the central bus and from the default bus. Batch 10. |
| `step_io_ingest` | Queue of `NodeRun*` events. Batch 10. |
| `produced_asset_ingest` | Queue of Assets events. Batch 10. |
| `model_cost_ingest` | Queue of `ModelInvoked` events. Batch 10. |
| `step_failure_handled` | Queue of `StepFailureHandled` events. Batch 10. |
| `step_dlq_redrive` | The step DLQ of each pipeline, through a per-pipeline event-source mapping. |
| `execution_realtime_publisher` | Rule on execution and node-run events, invoked directly. |
| `playback_event_writer` | The queue `pipe-playback-events`. Batch 10. |
| `playback_coverage_reconciler` | Queue of `ExecutionCompleted` and `ExecutionFailed`, and a rule every 10 minutes. |
| `batch_settlement` | Queue of `ExecutionCompleted` and `ExecutionFailed`, and a rule every 5 minutes. |
| `adopt_node_patch` | Queue of `NodeCreated` and `NodeUpdated`. Batch 1. |
| `trigger_reconciler` | Rule every 15 minutes. |
| `stale_detector` | Rule every 5 minutes. |
| `test_cleanup` | Rule every 5 minutes. |
| `draft_sweep` | Rule every hour. |
| `sfn_events_ingest` | CloudWatch Logs subscription filter on each vended state-machine log group. |
| `async_job_router` | Queue of external job completion events. Batch 10. |
| `stale_job_sweeper` | Rule every 15 minutes. |
| `trigger` | Queue of each pipeline. The function is compiled by a CodeBuild project and created per pipeline at deploy. |
| `deploy_pipeline` | Asynchronous invoke from the API routes. |
| `ecs_dispatcher` | Step Functions `waitForTaskToken` task of a container node. |
| `fleet_revalidation` | Direct invoke by an operator. |
| `playback_journal_replay`, `playback_state_rebuild` | Direct invoke by an operator. |

The batch-retry code lives in the API, in `routes/batch_retry.py`, and is not a worker.

## Stores

| Store | Used for |
|---|---|
| `pipelines`, `pipeline-executions`, `pipeline-trigger-state`, `pending-jobs` tables | See [data model](data-model.md). |
| Runtime-data bucket | Shared by the services that write while they run. Pipelines own `executions/{tenant}/{pipeline}/{execution}/`, `completion-buffer/`, `pipeline-state/` and `tenants/{tenant}/runs/`. Agents own `agent-runs/`, Models own `models/`, Prompts own `prompts/` (payloads of oversized executions) and Webhooks own `webhooks/`. A per-pipeline role reaches only its own tenant's pipeline prefixes, never the other four. |
| Derived bucket | Outputs that nodes register as media. |
| Playback journal bucket | The immutable event journal. |
| OpenSearch | Pipeline, execution state and event indices. |
| S3 Tables | The cold tier for archived executions. |

## Deployment configuration

| Setting | Effect |
|---|---|
| `pipelines.step_log_retention_days` | Log retention of node and trigger functions. |
| `pipelines.sfn_logging_enabled` | Whether a state machine writes to a vended log group. |
| `HOT_WINDOW_DAYS`, `COLD_RETENTION_DAYS` | Retention of executions in the hot and cold tiers. |

The service stack deploys before the Nodes stack seeds node versions, so the deploy worker that resolves
compute tiers is current before the catalog changes.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (70 routes, verified from decorators)

- **GET** (39): `/pipelines`, `/pipelines/<pipelineId>`, `/pipelines/<pipelineId>/alerts`, `/pipelines/<pipelineId>/aliases`, `/pipelines/<pipelineId>/drafts`, `/pipelines/<pipelineId>/drafts/<draftId>`, `/pipelines/<pipelineId>/environments`, `/pipelines/<pipelineId>/environments/<envId>/promotion-preview`, `/pipelines/<pipelineId>/executions/<executionId>/logs/search`, `/pipelines/<pipelineId>/executions/<executionId>/nodes/<instanceId>/preview`, `/pipelines/<pipelineId>/executions/<executionId>/steps/<stepId>/artifacts`, `/pipelines/<pipelineId>/executions/<executionId>/steps/<stepId>/logs`, `/pipelines/<pipelineId>/export`, `/pipelines/<pipelineId>/name-history`, `/pipelines/<pipelineId>/state`, `/pipelines/<pipelineId>/state/document`, `/pipelines/<pipelineId>/variables`, `/pipelines/<pipelineId>/versions`, `/pipelines/<pipelineId>/versions/compare`, `/pipelines/circuits`, `/pipelines/executions`, `/pipelines/executions/<executionId>`, `/pipelines/executions/<executionId>/cost`, `/pipelines/executions/<executionId>/playback/events`, `/pipelines/executions/<executionId>/playback/state`, `/pipelines/executions/<executionId>/snapshot`, `/pipelines/executions/<executionId>/steps`, `/pipelines/executions/<executionId>/timeline`, `/pipelines/executions/by-asset/<assetId>/correlations`, `/pipelines/executions/correlations/<correlationId>`, `/pipelines/executions/correlations/<correlationId>/cost`, `/pipelines/executions/dlq/analytics`, `/pipelines/executions/facets`, `/pipelines/metrics`, `/pipelines/node-runs/<nodeRunId>/verification`, `/pipelines/prompt-references/<promptId>`, `/pipelines/replay-invalidations`, `/pipelines/run-groups`, `/pipelines/run-groups/<runGroupId>`
- **POST** (26): `/pipelines`, `/pipelines/<pipelineId>/agent-run`, `/pipelines/<pipelineId>/alerts/<alertId>/acknowledge`, `/pipelines/<pipelineId>/clone`, `/pipelines/<pipelineId>/deploy`, `/pipelines/<pipelineId>/disable`, `/pipelines/<pipelineId>/drafts`, `/pipelines/<pipelineId>/drafts/<draftId>/test`, `/pipelines/<pipelineId>/enable`, `/pipelines/<pipelineId>/executions`, `/pipelines/<pipelineId>/rollback`, `/pipelines/<pipelineId>/test`, `/pipelines/<pipelineId>/variables/resolve`, `/pipelines/async-jobs/<event_source>/<job_id>/complete`, `/pipelines/circuits/<circuit_id>/close`, `/pipelines/executions/<executionId>/abort`, `/pipelines/executions/<executionId>/resume`, `/pipelines/executions/<executionId>/retry`, `/pipelines/executions/batch-retry`, `/pipelines/import`, `/pipelines/replay-invalidations`, `/pipelines/run-groups`, `/pipelines/run-groups/<runGroupId>/dismiss`, `/pipelines/run-groups/<runGroupId>/retry-failed`, `/pipelines/runnable`, `/pipelines/validate`
- **PUT** (3): `/pipelines/<pipelineId>/aliases/<alias>`, `/pipelines/<pipelineId>/environments/<env>`, `/pipelines/<pipelineId>/variables`
- **PATCH** (1): `/pipelines/<pipelineId>`
- **DELETE** (1): `/pipelines/<pipelineId>`

## Events

Defined in `domain/events.py` (15): `PipelineCreated`, `PipelineCreatedFromTemplate`, `PipelineUpdated`, `PipelinePromptBindingsChanged`, `PipelineDeleted`, `PipelineDeployed`, `PipelineToggled`, `PipelineDeploymentFailed`, `ExecutionStarted`, `AgentTriggerRequested`, `ExecutionCompleted`, `ExecutionFailed`, `BatchSettled`, `NodeExternalJobCompleted`, `PipelineStateTenantErased`.

Confirmed emitted via direct `publish_event(Class(...))` (13): `AgentTriggerRequested`, `BatchSettled`, `ExecutionCompleted`, `ExecutionFailed`, `ExecutionStarted`, `NodeExternalJobCompleted`, `PipelineAliasUpdatedEvent`, `PipelineCreated`, `PipelineCreatedFromTemplate`, `PipelineDeleted`, `PipelinePromptBindingsChanged`, `PipelineToggled`, `PipelineUpdated`.

> Emission also uses indirection (private_publish_helper, boto3_put_events, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `collection-created`, `collection-item-added`, `collection-item-removed`, `collection-rule-state-changed`, `collection-updated`, `node-run-completed`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`AssetCreated`, `ExecutionCompleted`, `ExecutionFailed`, `ExecutionStarted`, `ModelInvoked`, `NodeCreated`, `NodeRunCompleted`, `NodeRunFailed`, `NodeRunStarted`, `NodeRunSucceeded`, `NodeUpdated`, `RepresentationReaffirmed`, `RepresentationRegistered`, `RepresentationSuperseded`, `Step Functions Execution Status Change`, `StepFailureHandled`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (29)

`adopt_node_patch`, `async_job_router`, `batch_settlement`, `deploy_pipeline`, `draft_sweep`, `ecs_dispatcher`, `execution_archiver`, `execution_event_processor`, `execution_realtime_publisher`, `execution_stream_dispatcher`, `fleet_revalidation`, `model_cost_ingest`, `name_history_relay`, `pipeline_state_erasure`, `pipelines_search_indexer`, `playback_coverage_reconciler`, `playback_event_writer`, `playback_journal_replay`, `playback_state_rebuild`, `produced_asset_ingest`, `sfn_events_ingest`, `stale_detector`, `stale_job_sweeper`, `step_dlq_redrive`, `step_failure_handled`, `step_io_ingest`, `test_cleanup`, `trigger`, `trigger_reconciler`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (81)

`authorization`, `batch_settlement`, `canonical_json`, `compiler_manifest`, `conditional_branch`, `correlation`, `derived_params`, `digests`, `downstream_permissions`, `drafts`, `entry_nodes`, `environment`, `error_classes`, `event_params`, `events`, `exclusive_outputs`, `execution_ids`, `failure_handled`, `failure_routes`, `graph`, `identity_gates`, `incremental`, `join_policies`, `launch_subjects`, `lifecycle`, `map_config`, `map_identity`, `media_kinds`, `model_cost`, `models`, `native_controls`, `node_ranges`, `node_settings`, `parameter_defaults`, `permissions`, `pipeline_lineage`, `pipeline_name`, `pipeline_tags`, `playback_coverage`, `playback_events`, `playback_state`, `port_firing`, `price_book`, `produced_ref`, `projections`, `promotion`, `prompt_bindings`, `realtime`, `redrive`, `resilience`, `resource_manifest`, `retry_taxonomy`, `run_as`, `run_concurrency`, `run_group`, `runtime_config`, `runtime_facts`, `satellite_validation`, `sequential_plan`, `services`, `single_flight`, `state_group`, `state_keys`, `state_settings`, `step_dlq`, `step_reuse`, `step_settings`, `sub_pipeline`, `template_bundling`, `testing`, `transform_expressions`, `trigger_conditions`, `trigger_cycle_detection`, `trigger_form`, `trigger_loops`, `trigger_provisioner`, `validation`, `variable_resolver`, `version_graph`, `wait_until`, `waves`

## DynamoDB tables (declared in service stack)

`ColdTier.EXECUTIONS_TABLE`

## shared_utilities imports (AST)

`(root)`, `activity`, `api_helpers`, `archival`, `cold_store`, `compute_sizing`, `config_utils`, `custom_tags`, `dynamo_utils`, `event_constants`, `event_routing`, `events`, `exceptions`, `fan_out_events`, `health_route`, `identity_features`, `models`, `name_history_relay`, `node_conditions`, `pagination`, `permissions`, `pipeline_grants`, `refs`, `request_context`, `resilience`, `resource_naming`, `runtime_network`, `runtime_registry`, `sdk_retry`, `service_signing`, `service_urls`, `sqs_send`, `time_utils`, `trigger_envelope`, `web_search_features`
<!-- generated:facts:end -->

## Related

- [Overview](overview.md)
- [Deployment](deployment.md)
- [Events](events.md)
- [Data model](data-model.md)
