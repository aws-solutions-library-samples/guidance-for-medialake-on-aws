---
type: Domain Topic
title: Run groups and batch settlement
description: How one manual launch on many subjects becomes a run group, the order of the creation checks,
  how the group settles into BatchSettled once, and how a batch-settled trigger reacts.
status: draft
owners:
- media-platform
sources:
- id: run-groups-route
  title: backend/src/pipelines/api/routes/run_groups.py
  resource: ../../../backend/src/pipelines/api/routes/run_groups.py
- id: runnable-pipelines
  title: backend/src/pipelines/api/routes/runnable_pipelines.py
  resource: ../../../backend/src/pipelines/api/routes/runnable_pipelines.py
- id: run-group-domain
  title: backend/src/pipelines/domain/run_group.py
  resource: ../../../backend/src/pipelines/domain/run_group.py
- id: run-group-repository
  title: backend/src/pipelines/infra/run_group_repository.py
  resource: ../../../backend/src/pipelines/infra/run_group_repository.py
- id: batch-settlement-domain
  title: backend/src/pipelines/domain/batch_settlement.py
  resource: ../../../backend/src/pipelines/domain/batch_settlement.py
- id: batch-settlement-worker
  title: backend/src/pipelines/workers/batch_settlement/handler.py
  resource: ../../../backend/src/pipelines/workers/batch_settlement/handler.py
- id: downstream-permissions
  title: backend/src/pipelines/domain/downstream_permissions.py
  resource: ../../../backend/src/pipelines/domain/downstream_permissions.py
- id: launch-subjects
  title: backend/src/pipelines/domain/launch_subjects.py
  resource: ../../../backend/src/pipelines/domain/launch_subjects.py
- id: trigger-form
  title: backend/src/pipelines/domain/trigger_form.py
  resource: ../../../backend/src/pipelines/domain/trigger_form.py
- id: assets-gateway
  title: backend/src/pipelines/infra/assets_gateway.py
  resource: ../../../backend/src/pipelines/infra/assets_gateway.py
- id: batch-settled-schema
  title: contracts/events/batch-settled.schema.json
  resource: ../../../contracts/events/batch-settled.schema.json
---

# Run groups and batch settlement

## Overview

A run group is the durable record of one launch that names several subjects. It holds a manifest with one
row per subject and the immutable run parameters. A start status per subject says whether each run started.
When every member has an outcome, the group settles and the service publishes one `BatchSettled` event.

## Rules and behaviour

**Subjects.** A run group launches on assets, asset segments and entities. `POST /pipelines/runnable` and
`POST /pipelines/run-groups` accept `subjects` (platform references), the typed form `resources:
[{resourceKind: "asset" | "entity", id, resourceType}]`, or the asset-only `assets[]`. All three normalize
to one list that is deduplicated by canonical reference key.

Compatibility comes from the trigger node's `configuration.accepts_subjects` declaration, a list of `{kind,
types}` with kinds `asset`, `asset_segment` and `entity`. An asset segment is type-checked against its
owning asset. Without the declaration, the `accepts` and `subjectKinds` readings apply. A trigger
that declares nothing runs on whole assets only, so no pipeline begins to accept entities or segments by
accident. A trigger of any node type that declares its subjects is launchable from the Bin.

Each subject is its own manifest row keyed by its reference key (`ASSET#...`, `ENTITY#...`), so an asset and
an entity with the same id are two rows. Every queued message carries its `subject_key`, and the run records
the reference in `input_subjects`. `involved_assets` takes the owning asset ids only, so a run on an entity
involves no asset.

**Runnable query.** `POST /pipelines/runnable` answers which pipelines can run on the given subjects for the
caller. It applies three gates: the alias resolves to a deployed version with a state machine, the graph has
a manual trigger or a trigger that declares subjects, and the caller's live grants allow `trigger`. Each
pipeline reports `accepts_subjects`, `compatible_subject_keys`, `compatible_resources`, `total_resources` and
the asset-only `compatible_asset_ids` and `total_assets`. A pipeline compatible with no subject is not
returned. The response carries the trigger-form declaration of the deployed definition, never of a draft.

**Creation order.** `POST /pipelines/run-groups` runs its checks in a fixed order, and every refusal happens
before the run group is written or anything is enqueued.

```mermaid
flowchart TD
    A[Normalize subjects] -->|none, over limit or malformed| R400[400]
    A --> B[Load pipeline]
    B -->|missing| R404[404]
    B --> C[Authorize trigger]
    C --> D[Deployed with a state machine]
    D -->|no| R400
    D --> E[Downstream batch-settled permissions]
    E -->|scope missing| R403[403]
    E --> F[Assets service resolves subjects]
    F -->|unresolved| R400
    F -->|unreachable| R503[503]
    F --> G[Per-subject eligibility]
    G -->|ineligible| R400
    G --> H[Trigger-form values]
    H -->|invalid| R400
    H --> I[Write run group and enqueue one start per subject]
```

The diagram shows the order of the gates. Only the last box writes anything.

- **Subject count.** An empty list and a list longer than `MAX_RUN_GROUP_SUBJECTS` (500) answer `400`.
- **Asset existence.** The route does not trust the client's `resourceType`. It resolves every
  asset-bearing subject through the Assets service's batch reference resolver (`POST /assets/resolve`,
  signed as the pipelines service, permission `assets:read`) and refuses with `400` when one does not
  resolve. A `denied` result reads the same as `no_match`, so the message never reveals whether an id that
  the caller may not read exists. The check fails closed: an unreachable Assets service answers `503`. The
  resolved type, not the client's, drives the eligibility check. Entity subjects pass through.
- **Eligibility.** The route checks the subjects against the declarations of the launch trigger node: the
  first manually runnable trigger, else the first node whose `category` is `trigger`. A subject outside the
  declarations answers `400` and lists up to five of them. When no node qualifies, the route skips the
  check.
- **Trigger form.** The values are validated against the declaration of the first node whose `category` is
  `trigger`. The declared defaults are then applied, secrets are masked and the values are frozen.
- **Write.** The run group records the alias-resolved `pipeline_version_id`, `environment_id`, the frozen
  `trigger_form_values` and `permissions_snapshot`, which is the creator's sorted scopes at creation time.
  A retry never re-resolves the alias.

**Trigger form.** The `manual-trigger` node declares `trigger_form[]` with the types `text`, `textarea`,
`json`, `number`, `boolean`, `select` and `multiselect`. At launch:

- required fields must be non-empty;
- undeclared keys are refused, but only when a declaration exists;
- a `select` value must be one of the options;
- a `multiselect` value must be a list of options without repeats, and a lone string is accepted;
- `number` and `boolean` values must have that type, and `text`, `textarea` and `json` accept any value.

`apply_trigger_form_defaults` fills omitted fields from the declared defaults and wraps a lone
`multiselect` string in a list. The Bin renders `multiselect` as a checkbox group and submits a list.

**Downstream permissions.** A run that starts from `BatchSettled` acts as the creator. The route therefore
loads every pipeline in the tenant and asks which would react to this pipeline's batches. A pipeline counts
as downstream when its status is `deployed` and one of its `batch-settled-trigger` nodes matches all of:

- `batch_kinds` is empty or includes `run_group`;
- `source_pipelines` is empty or names this pipeline;
- `produced_purposes` is empty, or the purposes that the source pipeline can register intersect it. The
  source's `register-renditions`, `representation-register` and `mediaconvert-submit` nodes define those
  purposes, and a `{{...}}` reference counts as any purpose.

`NODE_ACTOR_PERMISSIONS` maps a node type to the permission it uses on the initiator's behalf. The only
entry is `request-download` with `assets:download`. Any scope that the caller lacks, using the shared
`permission_granted` matcher so wildcards apply, answers `403` and names the pipeline and the permission.
The match ignores `states` and `min_members`, so a creation can be refused for a downstream pipeline whose
rule this batch would never match. At run time `request-download` asserts exactly the snapshot, and the
authorizer intersects it with the service ceiling.

**Start statuses.** The trigger worker is the only writer of the per-subject start status: `pending` to
`started` with the execution id, or `pending` to `failed_start` with an error class. A message whose subject
is not `pending` is dropped, so a duplicate delivery starts nothing twice. `POST
/pipelines/run-groups/{runGroupId}/retry-failed` resets each `failed_start` subject to `pending` with a
conditional write and re-enqueues only those from the frozen record. On a group that has not settled, it
also removes the outcome that was recorded for a reset member and lowers `terminal_count`, so the retried
run's terminal event counts. It needs the `trigger` grant.

**Settlement.** The consumer `pipeline-batch-settlement` receives the domain's own `ExecutionCompleted` and
`ExecutionFailed` events through a queue. A rule on the app bus passes only events whose `detail.run_group_id`
is set.

1. `outcome_from_event` maps `ExecutionCompleted` to `succeeded` and `ExecutionFailed` to `failed`. It
   ignores an event that lacks `run_group_id`, `execution_id` or `tenant_id`.
2. `record_outcome` finds the member by the `execution_id` that the start stamped on it and writes the
   outcome only if none is recorded. Only a winning write raises `terminal_count`, so a redelivered event
   counts once.
3. A `failed_start` member without an outcome is given one when the group is evaluated, so a group with one
   failed start still settles on its last real run's event.
4. When every member has an outcome, the worker waits in process until `BATCH_SETTLEMENT_GRACE_SECONDS`
   (20, at most 60 for one wait) have passed since the triggering event's own time. The wait lets
   `produced_asset_ingest` land what the runs made.
5. The worker claims settlement with a conditional write on `attribute_not_exists(settled_at)` that sets
   `settled_at` and `batch_state`, and publishes only if it won. The state is `settled` when every member
   succeeded and `settled_with_failures` otherwise. The claim also deletes the group's `BATCH#OPEN` index
   row, best effort.
6. It publishes `BatchSettled` (`contracts/events/batch-settled.schema.json`, `openwiki/contracts/batch-settled.md`).
   The event has the counts, per-member outcomes, the creator and the creator's `permissions_snapshot`, and
   `produced`, the deduplicated union of `produced_assets` of the succeeded member executions only. It also
   carries a `trigger-output/3` envelope with `origin.kind: batch`, every member reference as a subject, the
   creator as `triggered_by` and `params.batch`.

The same function runs every 5 minutes with no queue records. It sweeps the single-partition `BATCH#OPEN`
index for groups older than `BATCH_SETTLEMENT_SWEEP_MIN_AGE_SECONDS` (120) and settles those that are
complete. This closes a group whose every start failed, which never receives a terminal event. A record that
raises is a batch item failure and the queue redelivers it.

**Batch-settled trigger.** `batch-settled-trigger` starts one run from the event. Its selectors and the way
the worker reads the envelope are in [triggers](triggers.md). `params.batch` carries the outcomes, `produced[]`,
`trigger_form_values` and `permissions_snapshot`, because a node sees only the envelope.

**Listing.** `GET /pipelines/run-groups` lists the caller's run groups from the server. The header row
carries `GSI2PK = TENANT#{t}#USER#{created_by}#RUNGROUPS` and `GSI2SK = {created_at}#{run_group_id}` with the
time at fixed microsecond width. The index is shared with pipeline-name uniqueness
(`TENANT#{t}#NAME`) and the two partitions cannot collide. The query returns newest first and skips headers
still `writing`. The cursor holds only the last sort key and the start key is rebuilt from the caller's own
partition, so a cursor cannot page into another user's list. `limit` is 1 to 50 and defaults to 10. The
route leaves out a group whose pipeline the caller cannot view. `POST /pipelines/run-groups/{runGroupId}/dismiss`
removes the two index keys with a condition on `created_by`. The group then leaves the creator's list on
every device and stays readable by id. A group of another user, or none, answers `404`.

`GET /pipelines/run-groups/{runGroupId}` reports the manifest, `settlement` (`terminal_count`, `total`,
`state`, `settled_at`, `outcomes`) and execution status counts. The `kind` is `run_group`; `upload_batch` is
reserved.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> started : trigger worker starts the run
    pending --> failed_start : start refused or failed
    failed_start --> pending : retry-failed
    started --> [*]
```

The diagram shows the start status of one subject. The group itself is `open` until the settlement claim
sets `settled_at`, and then `settled` or `settled_with_failures`.

## Interfaces

| Route | Permission |
|---|---|
| `POST /pipelines/runnable` | `pipelines:read` |
| `POST /pipelines/run-groups` | `pipelines:execute` |
| `GET /pipelines/run-groups`, `GET /pipelines/run-groups/{runGroupId}` | `pipelines:read` |
| `POST /pipelines/run-groups/{runGroupId}/dismiss` | `pipelines:read` |
| `POST /pipelines/run-groups/{runGroupId}/retry-failed` | `pipelines:execute` |

## Errors

| Status | Cause |
|---|---|
| `400` | No subjects, too many subjects, a malformed subject, an unresolved asset, an ineligible subject, an invalid trigger-form value, or a pipeline that is not deployed. |
| `403` | The caller lacks a scope that a downstream pipeline would use. |
| `404` | The pipeline or the run group is not found. |
| `503` | The Assets service could not answer. |

## Limits

| Limit | Value |
|---|---|
| Subjects per run group | Default 500 (`MAX_RUN_GROUP_SUBJECTS`) |
| List page | 1 to 50, default 10 |
| Settlement grace | 20 s, one wait at most 60 s |
| Sweep period | 5 minutes, groups at least 120 s old |

## Related

- [Triggers](triggers.md)
- [Executions](executions.md)
- [Node behaviours](node-behaviours.md)
- [Assets](../assets/overview.md)
