---
type: Domain Topic
title: Pipeline authoring
description: How a pipeline is created, edited, versioned, promoted, renamed, cloned, paused and deleted,
  and how access to one pipeline is decided.
status: draft
owners:
- media-platform
sources:
- id: create-pipeline
  title: backend/src/pipelines/api/routes/create_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/create_pipeline.py
- id: update-pipeline
  title: backend/src/pipelines/api/routes/update_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/update_pipeline.py
- id: manage-versions
  title: backend/src/pipelines/api/routes/manage_versions.py
  resource: ../../../backend/src/pipelines/api/routes/manage_versions.py
- id: manage-aliases
  title: backend/src/pipelines/api/routes/manage_aliases.py
  resource: ../../../backend/src/pipelines/api/routes/manage_aliases.py
- id: manage-variables
  title: backend/src/pipelines/api/routes/manage_variables.py
  resource: ../../../backend/src/pipelines/api/routes/manage_variables.py
- id: manage-drafts
  title: backend/src/pipelines/api/routes/manage_drafts.py
  resource: ../../../backend/src/pipelines/api/routes/manage_drafts.py
- id: promotion
  title: backend/src/pipelines/domain/promotion.py
  resource: ../../../backend/src/pipelines/domain/promotion.py
- id: toggle-pipeline
  title: backend/src/pipelines/api/routes/toggle_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/toggle_pipeline.py
- id: delete-pipeline
  title: backend/src/pipelines/api/routes/delete_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/delete_pipeline.py
- id: pipeline-authorization
  title: backend/src/pipelines/infra/authorization.py
  resource: ../../../backend/src/pipelines/infra/authorization.py
- id: pipeline-lifecycle
  title: backend/src/pipelines/domain/lifecycle.py
  resource: ../../../backend/src/pipelines/domain/lifecycle.py
- id: pipeline-repositories
  title: backend/src/pipelines/infra/repositories.py
  resource: ../../../backend/src/pipelines/infra/repositories.py
---

# Pipeline authoring

## Overview

A pipeline row holds the definition (`configuration`), the deployment status, the deployed version and the
ARNs of the resources the deploy worker created. The routes in this page change that row. Deployment
itself runs in the deploy worker; see [deployment](deployment.md).

## Rules and behaviour

**Creation.** `POST /pipelines` validates the name and the graph, resolves node version ranges to one
pinned version per node type, and checks the optional team scope. It then takes one of two paths.

| `deploy` | Result |
|---|---|
| `false` (default) | The row is written with status `draft` and the route answers `201`. No Lambda is invoked. |
| `true` | The row is written with status `initializing`, a fresh `version_token` is minted, the deploy worker is invoked asynchronously, and the route answers `202` with the token. |

A creation that names a template publishes `PipelineCreatedFromTemplate` instead of `PipelineCreated`.
A request may set `execution_region` and `execution_account_id` to deploy into a satellite Region; any
other target answers `400` with `INVALID_SATELLITE_TARGET` and the list of active satellites.

**Names.** A name is 1 to 128 characters. Uniqueness is per tenant and case-insensitive, and deleted
pipelines do not hold their name. Create, rename and clone all answer `409` with `PIPE_003` on a clash.
Each rename commits a `NAMEREV#` history row in the same transaction. Deleting a pipeline leaves a
`TOMBSTONE#` row that keeps its last name. `GET /pipelines/{pipelineId}/name-history` lists the revisions.
The `name_history_relay` worker announces committed rows as `ResourceRenamed` and `ResourceDeleted`
(`contracts/events/resource-renamed.schema.json`, `contracts/events/resource-deleted.schema.json`). The
pipeline row keeps the earlier names in `previous_names`, so search finds a pipeline by any earlier
name.

**Editing.** `PATCH /pipelines/{pipelineId}` needs the `edit` grant. It changes the name, description,
configuration, tags, team scope, `auto_adopt_patches` and `templateVersion`.

- A write that carries a stale `version_token` answers `409` with `PIPE_022`.
- A team scope change requires membership in the new team (`PIPE_TEAM_001`) and in the current owning
  team (`PIPE_TEAM_002`). Sending `null` clears the scope to the tenant.
- Tags are normalized to lowercase. A tag list that breaks the tag limits answers `400` with `PIPE_TAG_001`.
- `templateVersion` is accepted only on a pipeline with template lineage; otherwise the route answers
  `400` with `PIPE_TEMPLATE_001`. It sets `source_template_version` and mints no pipeline version. The
  templates service sends it when it upgrades an imported pipeline in place. `templateId` is fixed at
  creation.
- A save that changes the definition or its presentation raises `edit_revision`. A layout-only save does
  not. The templates service reads `edit_revision` to tell whether a tenant edited the pipeline.

**Versions.** A deploy writes the snapshot `PIPELINE#{id}#VERSION#{n}`. `GET /pipelines/{pipelineId}/versions`
lists them and `GET /pipelines/{pipelineId}/versions/compare` returns the difference of two. `POST
/pipelines/{pipelineId}/rollback` needs the `promote` grant. It makes the configuration of an earlier
version the current configuration and records it as version N+1; the history keeps every version. The
target must be lower than the current version, must exist, and must hold a recorded graph.

**Aliases and promotion.** An alias points to a version and serves one environment. `PUT
/pipelines/{pipelineId}/aliases/{alias}` moves it and needs the `promote` grant on the operation itself,
so no caller bypasses it. The route derives the source environment as the one that serves the
candidate version, and it evaluates the promotion guard on the server: the target environment's
`promotion_source` must include the source. The guard answers `ENV_001` for an unknown environment,
`ENV_002` when the source is not an allowed promotion source, and `ENV_003` when no environment serves the
candidate. Every successful move publishes `PipelineAliasUpdated`. `GET
/pipelines/{pipelineId}/environments/{envId}/promotion-preview` composes the guard result, the definition
diff, the variable overrides before and after, and the blast radius, behind the same `promote` check.

**Variables and environments.** A pipeline holds variable definitions with a type (`string`, `number`,
`boolean` and others), optional validations and per-environment overrides. `PUT
/pipelines/{pipelineId}/variables` replaces the definitions, `PUT
/pipelines/{pipelineId}/environments/{env}` sets one environment's overrides, and `POST
/pipelines/{pipelineId}/variables/resolve` is a design-time dry run. An unknown environment answers
`ENV_001`.

**Drafts.** `POST /pipelines/{pipelineId}/drafts` snapshots the current canvas into a `DRAFT#` row and
`POST /pipelines/{pipelineId}/drafts/{draftId}/test` runs a test from it. A draft never consumes a version
number, so version history, compare and promotion candidates cannot see it. The `draft_sweep` worker
deletes drafts older than `DRAFT_RETENTION_SECONDS` counted from the last test run, or from creation when
there was none. It never deletes a draft that any hot-window execution references.

**Pause and resume.** `POST /pipelines/{pipelineId}/disable` disables the event-source mapping of the
pipeline's trigger queue. The rule keeps delivering events to the queue, which retains them for 14 days,
so ingest is buffered and `POST /pipelines/{pipelineId}/enable` drains the backlog in order. The `active`
flag records the intended state even when no mapping exists yet. A mapping in transition answers `409` with
`PIPE_TRIGGER_PENDING`. Both routes rotate `version_token` in the same conditional write, which invalidates any
in-flight deploy, and they publish `PipelineToggled`. After repeated write conflicts both answer `409` with
`PIPE_022`.

**Clone, export and import.** `POST /pipelines/{pipelineId}/clone` copies the definition under a new name
as a `draft`. `GET /pipelines/{pipelineId}/export` returns the definition as JSON. `POST /pipelines/import`
needs `pipelines:create`, but it only echoes the name with the status `imported` and the message "Full
import validation is not implemented yet". It creates no pipeline.

**Stub routes.** `GET /pipelines/{pipelineId}/alerts` returns an empty list, `POST
/pipelines/{pipelineId}/alerts/{alertId}/acknowledge` echoes the acknowledgement without storing it, `GET
/pipelines/executions/dlq/analytics` returns zero messages and no patterns, and `GET /pipelines/metrics`
returns zero for every count and a success rate of 100. The alert, import and analytics responses state
in their payload that the feature is not implemented.

**Delete.** A pipeline with no state machine and no Lambda functions is deleted synchronously and the
route answers `204`. Otherwise the row moves to `deleting` with a fresh `version_token`, the deploy worker
is invoked with `undeploy`, and the route answers `202`. A pipeline already deleting answers `409` with
`PIPE_LOCK_CONFLICT`.

**Authorization of one pipeline.** `authorize(action, pipeline)` is the single decision point for view,
edit, deploy, test, trigger, promote, abort or redrive, and delete. It denies by default. A grant matches
through `shared_utilities.pipeline_grants` against the pipeline's tags and id, and the list filter is
compiled from the same matcher, so a pipeline that the list shows is a pipeline that `authorize` allows.
`POST /pipelines/{pipelineId}/agent-run` launches a workflow for the interface agent. It requires an
`agent-trigger` node, checks the node's `allowedTeams` and `allowedUsers` list or the tenant's
`pipelines:execute`, evaluated for the real user, and publishes `AgentTriggerRequested` with the user as
the initiator.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> initializing : deploy
    initializing --> provisioning
    provisioning --> deployed : finalized
    deployed --> initializing : redeploy
    failed --> initializing : redeploy
    draft --> deleting : delete
    deployed --> deleting : delete
    failed --> deleting : delete
    provisioning --> failed : error or stale
    deleting --> [*]
```

The diagram shows the statuses visible to a caller. Disable and enable change the `active` flag and the
queue mapping, not the status. The deploy worker moves a deploying pipeline through
finer sub-stages (`creating_resources`, `processing_nodes`, `building_asl`, `creating_state_machine`,
`creating_event_rules`, `finalizing`), and `get_pipeline` reports them as `current_stage`.

A redeploy is accepted only from `draft`, `deployed` or `failed`. Any other status answers `409` with
`PIPE_LOCK_CONFLICT`. The `version_token` is the optimistic lock: the API rotates it before it invokes the
deploy worker, and a worker invocation with a stale token exits without effect.

## Interfaces

| Route | Permission |
|---|---|
| `GET /pipelines` | `pipelines:list` |
| `POST /pipelines`, `POST /pipelines/{pipelineId}/clone`, `POST /pipelines/import` | `pipelines:create` |
| `GET /pipelines/{pipelineId}` and sub-resource reads | `pipelines:read` |
| `POST /pipelines/{pipelineId}/variables/resolve`, `POST /pipelines/{pipelineId}/agent-run`, `POST /pipelines/validate` | `pipelines:read` |
| `GET` `/pipelines/executions` | `pipelines.executions:list` |
| `PATCH /pipelines/{pipelineId}`, `PUT` of aliases, environments and variables, `POST` of `enable`, `disable`, `rollback` and drafts | `pipelines:update` |
| `POST /pipelines/{pipelineId}/drafts/{draftId}/test` | `pipelines:execute` |
| `POST /pipelines/{pipelineId}/deploy`, `POST /pipelines/{pipelineId}/test`, `POST /pipelines/{pipelineId}/executions` | `pipelines:execute` |
| `DELETE /pipelines/{pipelineId}` | `pipelines:delete` |

## Errors

| Code | Status | Cause |
|---|---|---|
| `PIPE_003` | 409 | The name is already used in the tenant. |
| `PIPE_022` | 409 | The pipeline changed after the request read it. |
| `PIPE_LOCK_CONFLICT` | 409 | The pipeline is in a status that does not allow the operation, or a lock race was lost. |
| `PIPE_TRIGGER_PENDING` | 409 | The trigger queue mapping is still changing. |
| `PIPE_TEAM_001`, `PIPE_TEAM_002` | 400 | The caller is not a member of the new or the owning team. |
| `PIPE_TAG_001` | 400 | The tag list is invalid. |
| `PIPE_TEMPLATE_001` | 400 | `templateVersion` was sent for a pipeline without template lineage. |
| `ENV_001`, `ENV_002`, `ENV_003` | 4xx | Environment unknown, promotion not allowed, no source environment. |
| `INVALID_SATELLITE_TARGET` | 400 | The requested Region and account are not an active satellite. |

## Limits

A pipeline has at most 20 tags of at most 64 characters, 100 nodes and 200 edges.

## Related

- [Validation](validation.md)
- [Deployment](deployment.md)
- [Overview](overview.md)
- [Templates](../templates/overview.md)
