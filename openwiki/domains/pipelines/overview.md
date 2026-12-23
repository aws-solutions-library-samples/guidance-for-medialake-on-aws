---
type: Domain Overview
id: domain-pipelines
title: Pipelines
description: The Pipelines service stores pipeline definitions, deploys each one as a Step Functions state
  machine, starts and records executions, and groups manual launches into run groups that settle once.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-pipelines
sources:
- id: backend-src-pipelines
  title: backend/src/pipelines
  resource: ../../../backend/src/pipelines
- id: pipelines-api-handler
  title: backend/src/pipelines/api/handler.py
  resource: ../../../backend/src/pipelines/api/handler.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: pipelines-constants
  title: infra/constants/_services/pipelines.py
  resource: ../../../infra/constants/_services/pipelines.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: merged-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Pipelines

## Purpose

The Pipelines service lets a tenant describe media processing as a graph of nodes, deploy the graph, and
run it on assets. A deployed pipeline is a Step Functions state machine with its own Lambda functions,
IAM role, trigger rules and queues. The service creates those resources at deploy time and removes them
at undeploy time. It records every execution, step and produced asset, and it serves the views that
operators use to inspect, retry, resume and cost a run.

## Responsibilities

The service owns:

- pipeline definitions, versions, aliases, environments, variables, drafts and tags;
- validation of a definition against the Nodes catalog before it is saved or deployed;
- deployment: the per-pipeline state machine, node Lambda functions, IAM roles, trigger rules and queues;
- starting executions, from events, from a manual request, from a Re-run, or from a run group;
- execution records, step records, step artifacts and logs, per-step cost and model cost;
- retries: Resume, Re-run, batch retry, and the class-based step dead-letter queue with auto-redrive;
- run groups, their settlement, and the `BatchSettled` event;
- the Playback event journal and state index that describe each execution;
- asynchronous node jobs: correlating a completion event with the paused step and resuming it;
- the search indices `ml-pipelines` (definitions) and the execution state and event indices.

It does not own:

| Concern | Owner |
|---|---|
| The catalog of node types and versions | [Nodes](../nodes/overview.md) |
| Importing a pipeline from a template and upgrading it | [Templates](../templates/overview.md) |
| Assets, representations and metadata that runs read and write | [Assets](../assets/overview.md) |
| The permission sets that grant pipeline actions | [Permissions](../permissions/overview.md) |
| Delivering realtime envelopes to browsers | [WebSocket transport](../websocket_transport/overview.md) |
| Model invocation records | [Models](../models/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Pipeline | A tenant's graph of node instances and edges, with settings, variables and tags. |
| Node instance | One placement of a node type, pinned to one version, with its own configuration and alias. |
| Trigger node | A node of category `trigger` that declares what starts the pipeline. It compiles to no state. |
| Version | A numbered snapshot of the definition written at deploy time. |
| Alias | A named pointer to a version, one per environment, that promotes a version. |
| Draft | A snapshot of the canvas taken for a test run. It never uses a version number. |
| Execution | One run of a deployed pipeline. Its id is also the Step Functions execution name. |
| Step | The record of one state of a run, one row per attempt. |
| Resume | Continue the same execution from its failed step with `RedriveExecution`. |
| Re-run | Start a new execution that replays the original trigger event. |
| Run group | A set of subjects that one manual launch starts together, with a shared settlement. |
| Subject | An asset, an asset segment or an entity that a run acts on. |
| Step DLQ | A per-pipeline queue that receives one record per terminally failed step. |
| Playback | The journal-first record of canonical execution events and the current-state document. |

## Architecture

```mermaid
flowchart LR
    ui[Users, agents, services] --> api[Pipelines API]
    api --> ptable[(pipelines table)]
    api -- invoke --> deploy[Deploy worker]
    deploy --> sm[Per-pipeline state machine and Lambdas]
    bus{{Event bus}} --> tq[Trigger queue per pipeline]
    api -- PipelineTriggerRequested --> tq
    tq --> trig[Trigger worker]
    trig --> sm
    sm -- status and logs --> ingest[Execution workers]
    ingest --> etable[(executions table)]
    etable -- stream --> proj[Indexer, dispatcher, archiver]
    proj --> os[(Search indices)]
    ingest --> bus
    bus --> settle[Batch settlement]
    settle --> bus
```

The diagram shows the API writing definitions and asking the deploy worker to build resources, the trigger
worker starting runs from events and requests, and the execution workers turning state-machine activity
into rows, indices and events. See [architecture](architecture.md) for the full worker map.

The API runs in one Lambda function. The worker directories hold the remaining Lambda handlers. The
state machines, node Lambda functions, roles and queues of each pipeline are created at runtime and are
not CDK resources.

## Data model

The service keeps definitions and run-group records in the `pipelines` table and execution records in the
`pipeline-executions` table. A third table, `pipeline-trigger-state`, holds compound-trigger state. See
[data model](data-model.md).

```mermaid
erDiagram
    PIPELINE ||--o{ VERSION : snapshots
    PIPELINE ||--o{ ALIAS : points
    PIPELINE ||--o{ DRAFT : tests
    PIPELINE ||--o{ RUN_GROUP : launches
    PIPELINE ||--o{ EXECUTION : runs
    RUN_GROUP ||--|{ RUN_GROUP_SUBJECT : holds
    EXECUTION ||--o{ STEP : records
    EXECUTION ||--o{ MODEL_COST : prices
    PIPELINE {
        string partition_key PK "TENANT#id"
        string sort_key "PIPELINE#id"
        string status
        int current_version
    }
    EXECUTION {
        string partition_key PK "TENANT#id"
        string sort_key "EXEC#id"
        string status
        string pipeline_id
    }
```

The diagram shows the records a pipeline owns and the records that belong to one execution.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/pipelines` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Pipeline authoring, versions, environments | [Authoring](authoring.md) |
| Validation rules and error codes | [Validation](validation.md) |
| Deployment and the per-pipeline resources | [Deployment](deployment.md) |
| Triggers and execution starts | [Triggers](triggers.md) |
| Execution records, retries and abort | [Executions](executions.md) |
| Step failures, the step DLQ and auto-redrive | [Step failures](step-failures.md) |
| Run groups and batch settlement | [Run groups](run-groups.md) |
| Asynchronous node jobs | [Async jobs](async-jobs.md) |
| Playback journal and state | [Playback](playback.md) |
| Node behaviours that shape pipelines | [Node behaviours](node-behaviours.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The permissions the routes require are `pipelines:list`, `pipelines:read`, `pipelines:create`,
`pipelines:update`, `pipelines:delete`, `pipelines:execute`, `pipelines:read_logs`,
`pipelines.executions:list` and `pipelines.costs:read`. `GET` `/pipelines/health` requires
`platform.observability:read`. Beyond the edge permission, a route that acts on one pipeline asks the
single decision point `authorize(action, pipeline)`; see [authoring](authoring.md).

## Configuration

| Key or variable | Default | Effect |
|---|---|---|
| `pipelines.step_log_retention_days` | `30` | Retention in days of the log groups of node and trigger functions. `0` never expires. The deploy worker applies it and the step-logs route reports it. Only `0` and CloudWatch retention values are accepted. |
| `pipelines.sfn_logging_enabled` | `true` | Whether each state machine writes its history to a vended log group that `sfn_events_ingest` reads. When `false`, step lifecycle arrives only from `execution_event_processor` at status change. |
| `MAX_CONCURRENT_EXECUTIONS` | `40` | Concurrency ceiling of one pipeline. The deploy worker sets it from the pipeline setting `max_concurrent_executions` (1 to 1000, default 40), lowered by the tightest positive `max_concurrent_executions` of a trigger node. The trigger worker enforces it. |
| `MAX_RUN_GROUP_SUBJECTS` | `500` | Most subjects in one run group. |
| `BATCH_SETTLEMENT_GRACE_SECONDS` | `20` | Wait after the last terminal run before settlement reads what the runs produced. |
| `BATCH_SETTLEMENT_SWEEP_MIN_AGE_SECONDS` | `120` | Minimum age of an open run group before the sweep settles it. |
| `HOT_WINDOW_DAYS` | `90` | Days a terminal execution row stays in the table before its time-to-live removes it. |
| `COLD_RETENTION_DAYS` | `395` | Retention of archived executions in the cold tier. |
| `DRAFT_RETENTION_SECONDS` | `604800` | Retention of a draft snapshot, set by the stack to seven days. |
| `STALE_THRESHOLD_MINUTES` | `20` | Age after which a pipeline stuck in a provisioning status is marked failed. |

Deploy-time constants live in `infra/constants/_services/pipelines.py`; the limits are in
[Limits](#limits).

## Dependencies

| Service | Use |
|---|---|
| [Nodes](../nodes/overview.md) | The catalog client resolves node types, versions, artifacts and compute tiers at validation and deploy. |
| [Assets](../assets/overview.md) | Resolves launch subjects, reads assets for compound-trigger conditions, and emits the events that populate `produced_assets`. |
| [Integrations](../integrations/overview.md) | Resolves per-node secret bindings at deploy. |
| [Permissions](../permissions/overview.md) | Supplies the permission sets that `authorize` evaluates. |
| [Models](../models/overview.md) | Emits `ModelInvoked`, which the service projects as model-cost rows. |
| [Connectors](../connectors/overview.md) | Emits `ObjectIngested`, `ObjectIngestStarted`, `ObjectIngestCompleted` and `ObjectIngestAborted`. |
| [Templates](../templates/overview.md) | Calls `PATCH` `/pipelines/{pipelineId}` with `templateVersion` when it upgrades an imported pipeline. |
| [Downloads](../assets/downloads.md) | The `request-download` node asks the downloads service on the initiator's behalf. |

AWS services: Step Functions, Lambda, IAM, EventBridge, SQS, DynamoDB, S3, CloudWatch Logs, OpenSearch,
ECS, Batch, Amazon Verified Permissions (optional) and the S3 Tables cold tier.

## Security and tenancy

Every row is keyed by tenant, and every route reads the tenant from the request context. A pipeline
outside the caller's tenant is denied before any grant is loaded.

The edge authorizer decides on the permission in the table above. The handler then calls
`authorize(action, pipeline)` for the actions view, edit, deploy, test, trigger, promote, abort or redrive,
and delete. The decision loads the caller's active permission sets live, matches them against the
pipeline's tags and id, and denies by default. When Verified Permissions evaluation is enabled, decisions
go to `BatchIsAuthorized` in chunks of 30, and any error denies.

A service caller takes a shorter path. The Templates service and the Collections service may name a user with
`X-On-Behalf-Of-User` (`ON_BEHALF_OF_SERVICES`), and the effective permissions are the service's ceiling
intersected with the permissions the call names for that user. For a service principal `authorize` maps the actions
view, edit, deploy, delete and trigger to `pipelines:read`, `pipelines:update`, `pipelines:execute`,
`pipelines:delete` and `pipelines:execute`, and denies every other action. Per-pipeline grants are not read on this
path. The team-scope boundary still applies: a team-scoped pipeline is refused unless the call relays the
owning team in `X-On-Behalf-Of-Teams` (see [strategies](../auth/strategies.md)), which a call without that header
does not. Collections uses `trigger` to run a collection type's pipeline action as the caller
(`POST /collections/<id>/actions/<actionId>/run`) and relays the caller's team ids, so a team member can run an
action whose pipeline belongs to their team. The admin flag is not relayed on this call.

### Who a run acts as on collections

A node's call to a Collections route is decided as one actor. The custom authorizer resolves it for
each call, in this order (see [strategies](../auth/strategies.md)):

1. The person who started the run. The trigger worker writes `started_by_user_id` on the execution
   row before it calls `StartExecution` (`record_run_starter`, written once with `if_not_exists`).
   A test run records the person who deployed. When the write fails, the run does not start.
2. The pipeline's run-as, one user or one team, held as `run_as_kind` and `run_as_id` on the
   pipeline's row and nowhere else. The authorizer reads the row on every such call.
3. The pipeline itself, when nobody started the run and it has no run-as.

Only Collections routes resolve an actor. Every other call a node makes keeps the full
`pipeline-node` ceiling.

`PATCH /pipelines/{id}` takes `runAs` (`{kind, id}`, or null to clear) and `GET /pipelines/{id}`
returns it. A user may name themselves, a team's admin may name the team, and a tenant admin may
name anyone (`authorize_run_as`). The team answer comes from a signed call to
`GET /teams/{id}/admin-check` as `pipelines-api`; when Teams does not answer, the change is refused.
A caller with no person behind it may set no run-as. A refusal is `PIPE_RUN_AS_DENIED` (403) and a
malformed value is `PIPE_RUN_AS_INVALID` (400).

While a run-as is set, the same rule guards a change of steps, a change of variables, a rollback, an
alias change and a deploy, so that editing the pipeline cannot borrow the named actor's access. A
change of name, description or tags is not guarded. Anyone who may edit the pipeline may clear the
run-as, and clearing it in the same request lifts the guard. A clone does not copy the run-as.

A set or cleared run-as applies as soon as the save commits. The row is its only home: nothing
copies it to the node role, and no deploy or sync carries it. The authorizer reads it from the row
with a consistent read on every collections call a node makes and does not cache it, so the next
call sees the change, in runs already under way too. A clear removes the attributes from the row.

`POST /pipelines/runnable` marks a pipeline `changesCollections` when it holds a node that writes
collections or their items (`COLLECTION_WRITE_NODE_TYPES`). The bin launch step shows a note for such
a pipeline, because the run acts as the person who starts it.

The asset nodes (`search-assets`, `set-asset-state`, `add-asset-comment`, `send-notification` and the
others listed in [node behaviours](node-behaviours.md#asset-service-nodes)) call the platform services as
the `pipeline-node` service identity, not as the run's starter. They reach the whole tenant: a pipeline
author can read every asset through `search-assets`, trash assets, remove representation files for good,
and comment or notify as the pipeline. The two tenant limits and each node's `dry_run` bound this; run-as for
these routes is not built.

Execution reads use two lenses. A viewer who can read the pipeline gets the full lens. A viewer who can
read only a subject asset gets a restricted projection with no step timeline and no graph. A viewer who
can read neither does not see the execution.

Every pipeline role carries the permissions boundary `PipelineRuntimePermsBoundary`. The per-tenant
trigger role is shared by the tenant's pipelines. Node Lambda functions read integration secrets only when
the secret's `tenant_id` tag equals the role's `IntegrationTenantId` tag. See [deployment](deployment.md).

Previews are served only from the execution's own S3 prefix and only through signed URLs that last 300
seconds. Log reads are scoped to the log groups that the execution's own step rows recorded.

## Limits

| Limit | Value |
|---|---|
| Nodes per pipeline | 100 |
| Edges per pipeline | 200 |
| Pipeline name length | 1 to 128 characters |
| Tags per pipeline | 20, each at most 64 characters |
| Compiled state machine definition | 256 KiB |
| Concurrent executions per pipeline | 1 to 1000, default 40 |
| Subjects per run group | Default 500 |
| Executions in one batch retry | 100 |
| Page size of the execution list | 1 to 100, default 20 |
| Values in one execution filter | 200 |
| Auto-redrives per execution | 3 |
| Step Functions redrive window | 14 days |
| Node preview URL lifetime | 300 seconds |
| Node preview inline size | 64 KiB |
| Test run timeout | 600 seconds by default |
| Hop depth of an event-chained start | 8 |
| Assets one `set-asset-state` or `add-asset-comment` step may touch | Tenant setting `pipelineMaxItemsPerStateChange`, 1 to 500, default 100 |
| People one `send-notification` step may reach | Tenant setting `pipelineMaxNotificationRecipients`, 1 to 200, default 50 |

## Operations

Alarms cover the step DLQ redrive volume, the busiest single pipeline's redrive volume, the
`GetExecutionHistory` page count, the Playback queues and each worker's dead-letter queue. See
[architecture](architecture.md) and [step failures](step-failures.md).

Recovery tools are Lambda functions without an event source: `playback_journal_replay` and
`playback_state_rebuild` rebuild the Playback indices, and `fleet_revalidation` re-validates every stored
pipeline against the live catalog and reports the invalid ones. See [playback](playback.md).

Scheduled workers repair or clean up: `stale_detector` marks stuck deployments failed, `test_cleanup`
removes expired test resources, `draft_sweep` removes expired drafts, `trigger_reconciler` finishes stuck
compound-trigger rows, `playback_coverage_reconciler` verifies Playback coverage, and
`stale_job_sweeper` fails or heartbeats pending asynchronous jobs.

A pause on a pipeline disables the event-source mapping of its trigger queue. The queue keeps buffering
events for 14 days, so a paused pipeline loses nothing within that period.

The [live-hour failure injection runbook](../../runbooks/runbook-live-hour-failure-injection.md) lists the
faults a validation deployment can inject into a live hour and what each must converge to.

## Related

- [Authoring](authoring.md)
- [Validation](validation.md)
- [Deployment](deployment.md)
- [Triggers](triggers.md)
- [Executions](executions.md)
- [Step failures](step-failures.md)
- [Run groups](run-groups.md)
- [Async jobs](async-jobs.md)
- [Playback](playback.md)
- [Node behaviours](node-behaviours.md)
- [Data model](data-model.md)
- [API](api.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Error classes](../../concepts/error-classes.md)
- [Provenance](../../concepts/provenance.md)
