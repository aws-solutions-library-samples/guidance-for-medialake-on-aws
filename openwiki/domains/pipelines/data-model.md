---
type: Domain Topic
title: Pipelines data model
description: The tables, key layouts and record families of the Pipelines service, and the indices and
  cold tier that project them.
status: draft
owners:
- media-platform
sources:
- id: repositories
  title: backend/src/pipelines/infra/repositories.py
  resource: ../../../backend/src/pipelines/infra/repositories.py
- id: run-group-repository
  title: backend/src/pipelines/infra/run_group_repository.py
  resource: ../../../backend/src/pipelines/infra/run_group_repository.py
- id: trigger-state-repository
  title: backend/src/pipelines/infra/trigger_state_repository.py
  resource: ../../../backend/src/pipelines/infra/trigger_state_repository.py
- id: replay-pointer-repository
  title: backend/src/pipelines/infra/replay_pointer_repository.py
  resource: ../../../backend/src/pipelines/infra/replay_pointer_repository.py
- id: models
  title: backend/src/pipelines/domain/models.py
  resource: ../../../backend/src/pipelines/domain/models.py
- id: pipelines-constants
  title: infra/constants/_services/pipelines.py
  resource: ../../../infra/constants/_services/pipelines.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
- id: name-history
  title: layers/shared-utilities/python/shared_utilities/name_history.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/name_history.py
---

# Pipelines data model

## Overview

The service stores its records in DynamoDB tables, projects them into OpenSearch indices, and archives
expired executions to a cold tier. Every key starts with the tenant, so no query crosses tenants.

## Rules and behaviour

**Tables.**

| Table | Holds |
|---|---|
| `pipelines` | Pipeline definitions, versions, drafts, aliases, name history and run groups. Its stream feeds `pipelines_search_indexer` and `name_history_relay`. |
| `pipeline-executions` | Executions, steps, model-cost rows, replay pointers and invalidations, node-run pointers and cold pointers. Its stream feeds the stream dispatcher and the archiver. Rows expire by time-to-live. |
| `pipeline-trigger-state` | One row per pipeline, trigger and asset for compound triggers. It has its own table because the stream consumers of the executions table accept only `EXEC#` keys, and the trigger worker's role must not be able to write execution rows. |
| `pending-jobs` | Pending asynchronous jobs. See [async jobs](async-jobs.md). |

**Pipelines table.**

| Partition key | Sort key | Record |
|---|---|---|
| `TENANT#{tenantId}` | `PIPELINE#{pipelineId}` | The pipeline. |
| `TENANT#{tenantId}` | `PIPELINE#{pipelineId}#VERSION#{n}` | A version snapshot. |
| `TENANT#{tenantId}` | `PIPELINE#{pipelineId}#DRAFT#{draftId}` | A draft snapshot. |
| `TENANT#{tenantId}` | `PIPELINE#{pipelineId}#ALIAS#{alias}` | An alias. |
| `TENANT#{tenantId}` | `NAMEREV#{kind}#{resourceId}#{revision}` | A name revision. |
| `TENANT#{tenantId}` | `TOMBSTONE#{kind}#{resourceId}` | The last name of a deleted pipeline. |
| `TENANT#{tenantId}` | `RUNGROUP#{runGroupId}` | A run-group header. |
| `TENANT#{tenantId}` | `RUNGROUP#{runGroupId}#SUBJECT#{refKey}` | One run-group subject. |
| `BATCH#OPEN` | `{createdAt}#{tenantId}#{runGroupId}` | An index row for each unsettled run group. |

The `DRAFT#` family is disjoint from `VERSION#`, so a `begins_with` query for versions cannot match a draft.
The index `GSI2` is shared. For a pipeline header, `GSI2PK` is `TENANT#{tenantId}#NAME` and `GSI2SK` is the
case-folded name, which enforces unique names. For a run-group header, `GSI2PK` is
`TENANT#{tenantId}#USER#{createdBy}#RUNGROUPS` and `GSI2SK` is `{createdAt}#{runGroupId}`. The table has no
index for listing pipelines. Listing and filtering go through the `ml-pipelines` index.

The pipeline record keeps `configuration` as a JSON string, `resource_manifest` as a JSON string, the ARNs
of the deployed resources, `version_token`, `deployment_error` and `error_history`. `edit_revision` and
`name_revision` count edits and renames, `previous_names` lists earlier names, and `tags` holds the
governance tags.

**Executions table.**

| Partition key | Sort key | Record |
|---|---|---|
| `TENANT#{tenantId}` | `EXEC#{executionId}` | The execution. |
| `TENANT#{tenantId}` | `EXEC#{executionId}#STEP#{step}#ATTEMPT#{n}` | A step attempt. |
| `TENANT#{tenantId}` | `EXEC#{executionId}#MODELCOST#{invocationId}` | A model-cost row. |
| `TENANT#{tenantId}` | `COLDPTR#{executionId}` | A pointer to the archived record. |
| `TENANT#{tenantId}#ENV#{environment}#ASSET#{assetId}` | `REPLAY#STEP#{identityHash}` | A step replay pointer. |
| `TENANT#{tenantId}#ENV#{environment}#INVALIDATION` | `{scope}#{target}#{issuedAt}` | An immutable invalidation record. |

A step row that carries a `node_run_id` also carries `GSI1PK = TENANT#{tenantId}#NODERUN#{nodeRunId}` and
`GSI1SK = EXEC#{executionId}`. That sparse index resolves a node run to its execution. The stack declares `GSI1`, `GSI2` and `GSI3` on
the executions table.

**Trigger-state table.** The key is `TENANT#{tenantId}` and `TS#{pipelineId}#{triggerInstanceId}#{assetId}`.
Rows live for 90 days and are written with an optimistic `revision`.

**Search indices.**

| Index or alias | Content |
|---|---|
| `ml-pipelines`, alias `ml-pipelines-active` | One document per pipeline, from the stream. Only `PIPELINE#` rows are indexed. |
| `ml-pipeline-execution-state-v1` and its read and write aliases | The current-state document of each execution. |
| `ml-pipeline-execution-events-000001` and its read and write aliases | The canonical event stream. |

The execution list reads the state alias. See [playback](playback.md).

**Cold tier.** The archiver merges expired execution records into an Iceberg table in S3 Tables, on the
natural key, and keeps them for `COLD_RETENTION_DAYS`. A `COLDPTR#` row makes the record retrievable by
direct reference.

**Execution record fields.** An execution has the status, the pipeline id, name and version, the state
machine, version and alias ARNs, the trigger source, the correlation id, the subject list `input_subjects`,
`involved_assets` and `produced_assets`, `run_group_id`, `re_driven_from`, `is_test`, `draft_id`, the
source Region and account for satellite runs, the times and duration, the error, and `ttl`. A step has the
node identity, the status and times, the attempt, the log group and stream, the references to the step
manifest and documents, the metered units, `failure_handled` and the step-DLQ disposition.

```mermaid
erDiagram
    PIPELINE ||--o{ VERSION : "VERSION#n"
    PIPELINE ||--o{ DRAFT : "DRAFT#id"
    PIPELINE ||--o{ ALIAS : "ALIAS#name"
    PIPELINE ||--o{ NAME_REVISION : "NAMEREV#"
    PIPELINE ||--o{ RUN_GROUP : "RUNGROUP#id"
    RUN_GROUP ||--|{ SUBJECT : "SUBJECT#refKey"
    PIPELINE ||--o{ EXECUTION : "EXEC#id"
    EXECUTION ||--o{ STEP : "STEP#name#ATTEMPT#n"
    EXECUTION ||--o{ MODEL_COST : "MODELCOST#id"
    EXECUTION ||--o| COLD_POINTER : "COLDPTR#id"
    PIPELINE {
        string partition_key PK "TENANT#id"
        string sort_key "PIPELINE#id"
        string status
        int current_version
        int deployed_version
        string version_token
    }
    EXECUTION {
        string partition_key PK "TENANT#id"
        string sort_key "EXEC#id"
        string status
        string pipeline_id
        int ttl
    }
    STEP {
        string partition_key PK "TENANT#id"
        string sort_key "EXEC#id#STEP#name#ATTEMPT#n"
        string status
        string node_run_id
    }
    RUN_GROUP {
        string partition_key PK "TENANT#id"
        string sort_key "RUNGROUP#id"
        string batch_state
        int terminal_count
    }
```

The diagram shows the record families of one tenant and the sort-key prefix of each. Pipelines, versions,
drafts, aliases, name revisions and run groups sit in the pipelines table, and executions, steps, model
costs and cold pointers sit in the executions table.

## Limits

| Limit | Value |
|---|---|
| Hot window of an execution | 90 days from the terminal time |
| Cold retention | Default 395 days (`COLD_RETENTION_DAYS`) |
| Trigger-state row lifetime | 90 days |
| Tags per pipeline | 20 |

## Related

- [Overview](overview.md)
- [Executions](executions.md)
- [Playback](playback.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
