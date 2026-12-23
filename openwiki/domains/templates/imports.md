---
type: Domain Topic
title: Templates imports
description: How an import is previewed, planned, executed by the state machines through the destination services, and recovered by retry, cancel, reactivation and rollback.
status: draft
owners:
- media-platform
sources:
- id: imports-routes
  title: backend/src/templates/api/routes/imports.py
  resource: ../../../backend/src/templates/api/routes/imports.py
- id: import-job
  title: backend/src/templates/domain/import_job.py
  resource: ../../../backend/src/templates/domain/import_job.py
- id: import-state
  title: backend/src/templates/domain/import_state.py
  resource: ../../../backend/src/templates/domain/import_state.py
- id: import-plan
  title: backend/src/templates/domain/import_plan.py
  resource: ../../../backend/src/templates/domain/import_plan.py
- id: substitution
  title: backend/src/templates/domain/substitution.py
  resource: ../../../backend/src/templates/domain/substitution.py
- id: model-requirements
  title: backend/src/templates/domain/model_requirements.py
  resource: ../../../backend/src/templates/domain/model_requirements.py
- id: bindings
  title: backend/src/templates/domain/bindings.py
  resource: ../../../backend/src/templates/domain/bindings.py
- id: rollback-domain
  title: backend/src/templates/domain/rollback.py
  resource: ../../../backend/src/templates/domain/rollback.py
- id: plan-loader
  title: backend/src/templates/infra/plan_loader.py
  resource: ../../../backend/src/templates/infra/plan_loader.py
- id: destinations
  title: backend/src/templates/infra/destinations.py
  resource: ../../../backend/src/templates/infra/destinations.py
- id: imports-repository
  title: backend/src/templates/infra/imports_repository.py
  resource: ../../../backend/src/templates/infra/imports_repository.py
- id: import-task
  title: backend/src/templates/workers/import_task/handler.py
  resource: ../../../backend/src/templates/workers/import_task/handler.py
- id: rollback-task
  title: backend/src/templates/workers/rollback_task/handler.py
  resource: ../../../backend/src/templates/workers/rollback_task/handler.py
- id: templates-stack
  title: infra/stacks/templates_service_stack.py
  resource: ../../../infra/stacks/templates_service_stack.py
---

# Templates imports

## Overview

An import installs one catalog entry into one tenant. The API plans the import, freezes the plan
onto a durable job and starts a Step Functions execution. A task worker creates each resource
through the owning service, level by level, in dependency order. The job item in the
`template-imports` table is the only record of what the import did. No read path asks Step
Functions for the execution status.

The same machinery runs three kinds of job: `import`, `update` (an upgrade) and `uninstall`.
Upgrade and uninstall are described in [installations](installations.md).

## Rules and behaviour

### Preview and submit

Each plane has a preview route and a submit route, and they share the planner and the record
loader:

| Plane | Preview | Submit |
|---|---|---|
| Package | `POST /templates/packages/{packageId}/releases/{version}/preview` | `POST /templates/packages/{packageId}/releases/{version}/import` |
| Standalone resource | `POST /templates/resources/{resourceId}/releases/{version}/preview` | `POST /templates/resources/{resourceId}/releases/{version}/import` |
| Internal template | `POST /templates/{templateId}/versions/{version}/preview` | `POST /templates/{templateId}/versions/{version}/import` |

All need `templates:import`. A preview persists nothing and returns the job-shaped envelope a
submitted job starts as, with `preview: true`, the `eligibility` block, the plan, binding
requirements matched against the actor's integrations, and an `installation` block that states per
resource whether the install will create, adopt, upgrade or be blocked. Integrations are read only
when the plan declares bindings; a failed read yields no matches, not an empty list.

A submit performs these checks before any job exists:

1. The entry must be visible (`TEMPLATE-001`) and pass its environment gates. The refusal names the
   gate: `TEMPLATE-011` for a region, capability or integration gate, `TEMPLATE-012` for a platform
   version gate and `TEMPLATE-025` for an entry whose importability is `blocked`. A `warning_only`
   entry proceeds and records the gap as a warning.
2. Variable values must not contain credentials (`TEMPLATE-004`).
3. A package is imported whole. A `resources` list that is a strict subset is refused
   (`TEMPLATE-016`), and an unknown logical id is `TEMPLATE-001`.
4. The installation plan must have no blocker (`TEMPLATE-033`). Upgrading a shared resource that the
   tenant has edited needs a decision in `choices` for each such resource (`keep_mine`, `take_theirs`
   or `merge`); a missing decision is `TEMPLATE-023`.
5. Leases on the shared resources the job creates or upgrades are taken under the new job id
   (`TEMPLATE-034` when another job holds one). A job that cannot be created releases its leases.
6. The job is created with a conditional counter increment, so at most 10 jobs are unsettled per
   tenant (`TEMPLATE-020`, status 429).

The route answers `202` with the job and its `location`, `/templates/imports/{jobId}`.

### Plan

The plan is computed once at submission and written to the job's `run_parameters`, which are never
rewritten. Later tasks read the frozen plan and do not replan, so the creation order the user saw is
the order that runs.

- **Resources and order.** The plan lists the resources of the entry in dependency order, grouped
  into topological levels. A resource that depends on another through an ordering edge is in a later
  level than its dependency.
- **Dependencies.** For a package or a standalone resource, a `depends_on` or `references` dependency that is not in
  the plan is added under its `ref`, or its target id when it has none, at the newest published
  release that satisfies its `version_range` (`TEMPLATE-007` when none does, `TEMPLATE-002` when the
  target has no release). A dependency on a resource already in the plan becomes an edge to it. An internal
  template import is a single resource and expands no dependencies. The expansion is transitive. A logical id that would name two resources, two
  resources that share a display-name variable, or more than 100 resources is `TEMPLATE-004`. The
  node requirements of every pulled-in release join the plan's. A dependency of another type
  (`composes`, `compatible_with`, `triggers`) on a target outside the plan is a plan warning.
- **Models.** A package and a standalone resource can declare `model_requirements`: the self-hosted models their
  content calls, each a `model_id` and a `version_range`. The plan gathers the package's list, each member's list
  and the list of every pulled-in dependency, and merges them to one row per model with `required_by`. The ranges
  for one model are joined as an AND; when no version satisfies all of them, the row is `conflict`, the plan has a
  `model_blockers` entry naming the ranges and the resources, and a submit is refused with `TEMPLATE-036` before a
  job exists. Each planned resource carries `models`: its own, its package's when it is a pipeline the package
  names, and those of every resource it depends on through an ordering edge. A preview asks the Models Service,
  as the importing user and as a dry run, what the import would do about each model: `met`, `install`, `upgrade`,
  `pending`, `admin_required`, `unavailable`, `waiting` or `refused`, or `unknown` when it could not be asked.
  `admin_required`, `unavailable`, `waiting` and `refused` are plan blockers too, and refuse the submit with
  `TEMPLATE-036`. What a running job does with the models is under [Models](#models) below.
- **References.** A body refers to another plan resource as `{{ref:<logical id>}}`. The import
  replaces it with the runtime id of the resource with that logical id, whether the job created the
  resource or adopted the tenant's copy.
- **Variables.** `${name}` placeholders are replaced everywhere in a body: values, keys and display
  names. Substitution is total: an unresolved placeholder fails the plan before a destination is
  called. A string that is exactly `${name}` takes the value's type; an embedded placeholder is
  interpolated as text. A variable has a type, a default, an `enum` and a `validation` rule, and
  `substituteInto` is `body` or `display_name`. A variable with no default is required, and a missing
  required variable parks the job (`TEMPLATE-013` on retry).
- **Bindings.** A node's integration requirement is one decision per node and requirement, keyed
  `{logicalNodeRef}::{ref}`. The plan carries the requirements, the job's `run_parameters.bindings`
  carries the answers, and resolution is computed when a job is read. A required requirement with no
  answer parks the job (`TEMPLATE-014` when submitted incompletely). A chosen integration that lacks
  a required scope leaves the resources of that graph created but inactive.
- **Rendering.** One function renders a release body into a destination payload. The import task
  and the upgrade planner both call it, so a past payload can be rebuilt exactly. The bytes are checked
  against the release's `checksum_sha256` first; a mismatch is `TEMPLATE-030` and is recorded on the
  resource.

### Execution

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> validating
    pending --> failed
    validating --> awaiting_bindings
    validating --> awaiting_conflict_resolution
    validating --> in_progress
    validating --> failed
    awaiting_bindings --> in_progress
    awaiting_bindings --> cancelled
    awaiting_bindings --> failed
    awaiting_bindings --> partial_failed
    awaiting_conflict_resolution --> in_progress
    awaiting_conflict_resolution --> cancelled
    awaiting_conflict_resolution --> failed
    awaiting_conflict_resolution --> partial_failed
    in_progress --> completed
    in_progress --> partial_failed
    in_progress --> failed
    in_progress --> cancelled
    completed --> in_progress
    failed --> in_progress
    partial_failed --> in_progress
    partial_failed --> rolled_back
    partial_failed --> partial_rolled_back
    cancelled --> in_progress
    cancelled --> rolled_back
    cancelled --> partial_rolled_back
```

The diagram shows every legal job state change. `rolled_back` and `partial_rolled_back` are final.
`completed` returns to `in_progress` only for reactivation. A job's `settled` flag is true when its state
is terminal and `in_flight_tasks` is 0; a terminal job can still receive a late write from a task that
was already dispatched.

The import machine runs one task function with these actions:

| Action | Behaviour |
|---|---|
| `plan` | Checks that the frozen plan is still executable and returns its levels and whether the job parks. |
| `park` | Stores the callback token on the job and does not finish. The token is never returned or logged. |
| `create` | Creates, adopts or upgrades one resource. |
| `ensure_models` | Asks the Models Service for every model the frozen plan needs, in one call as the importing user, and records each as `ready`, `waiting` or `failed`. |
| `ensure_models_failed` | Records every model `failed` (`unreachable`) when `ensure_models` ran out of retries. |
| `activate` | Activates each created resource, level by level, holding back one whose models are not ready. |
| `check_models` | Asks again, as a dry run, about the models still `waiting`. |
| `park_expired` | Ends a park that timed out. |
| `finalize` | Derives and writes the terminal state, releases leases and writes the installation, with the model states. |

The machine plans, asks for the models, then either parks or proceeds, runs the levels one at a
time with up to 10 resources concurrently within a level, activates every created resource, and
finalizes. A job submitted with `mode: reactivate` skips creation and activates only. A job whose
plan needs a model takes the model loop between activation and finalize.

Retries sit on the inner tasks, not on the Map: a retrier on a Map reruns every iteration, which would repeat creations that succeeded.
The execution times out after 30 days. A parked execution waits for a callback for at most 7 days. A
timeout or failure of the wait ends in `park_expired`.

| Retrier | Errors | First retry, retries, backoff |
|---|---|---|
| Destination | `TransientDestinationError` | 3 seconds, up to 5 retries, factor 2 (about 93 seconds of waiting in all) |
| Lambda | Service, AWS Lambda, SDK client and `TooManyRequestsException` | 2 seconds, up to 3 retries, factor 2 |

A parked job resumes through `POST /templates/imports/{jobId}/bindings` with answers keyed
`{logicalNodeRef}::{ref}`. The answers are merged first and checked second, so a partial submission is
kept. The job moves to `in_progress` and then the waiting execution receives its callback, so the
same execution continues. A park that has ended, because the callback is dead or the deadline passed,
settles the job from what it created (`TEMPLATE-026`). An update park resumes through
`POST /templates/imports/{jobId}/conflicts`; see [installations](installations.md).

### Models

A job asks for the models before it creates anything, so a model installs while the levels run.
An uninstall asks for none. The Models Service answers for the importing user: an importer may
install a missing model on its per-call driver; an upgrade of an installed model, or an install of
a model whose package has no per-call driver, needs `platform.models:manage` on the user and is
`admin_required` otherwise.

| Answer | Model state |
|---|---|
| `met` | `ready` |
| `install`, `upgrade`, `pending` | `waiting` |
| `admin_required`, `unavailable`, `waiting` (an installation that needs repair), `refused` | `failed` |

A resource whose models are all ready is activated as before. One whose model is `waiting` is created
and held off: its row is `created_inactive` with `waiting_for_models`. One whose model has `failed`
stays `created_inactive` with `TEMPLATE-037`. On an upgrade, a resource the tenant already runs is not
updated while its new release's model is waiting; its row stays `pending` with `waiting_for_models`,
and the running version stays.

After activation the machine calls `check_models`, and while a model is `waiting` waits 30 seconds and
checks again. A check that cannot reach the Models Service keeps the model waiting. A model still
`waiting` 60 minutes after the first check, or one whose installation went away, has `failed`. When
nothing waits, a second pass in `models` mode runs only the rows with `waiting_for_models`: the deferred
upgrades, then the held-back activations. A failed model makes the job `partial_failed` (or `failed`
when nothing landed); its resources stay off, and Retry asks for the model again and turns them on.
Cancel stops the wait; the model keeps installing and the held-back rows can be retried or reactivated.
Nothing in an import removes a model.

### Destination calls

Templates never invokes another service's function. Every create, activate, update, observe and
delete is a SigV4-signed HTTPS call to the owning service's public route through API Gateway, with
the header `X-Source-Service: templates-service`, which selects the service's capability ceiling. The acting
user's tenant, user and permissions travel in signed headers, and the destination authorizes as that
actor. The import worker waits up to 30 seconds for a call, longer than the 29-second API Gateway
integration limit, so the worker sees the gateway's answer. The API uses a 20-second default.

| Destination | Create | Activate |
|---|---|---|
| `pipelines` | `POST /pipelines` | `POST /pipelines/{id}/deploy` |
| `prompts` | `POST /prompts` | `POST /prompts/{id}/versions` |
| `nodes` | `POST /nodes` | None |
| `agents` | `POST /agents` | `PUT /agents/{id}/default-version` |
| `schemas` | `POST /schemas/blocks` | `POST` `/schemas/blocks/{id}/versions/1/publish` |
| `entity-views` | `POST /entity-views` | `POST /entity-views/{id}/publish` |
| `skills` | `POST /agents/skills` | `PATCH /agents/skills/{id}` |

Every create carries an idempotency key derived from the job id and the resource's logical id, so a
retry does not create a second copy. The adapter classifies each response into one outcome:
`created`, `already_created`, `identity_taken`, `refused`, `transient`, `ambiguous`, `activated`,
`deleted`, `already_deleted`, `updated`, `precondition_failed` or `gone`. A duplicate response with no
id is `ambiguous`: the row is marked `possibly_created`, excluded from retry and included in rollback.

`identity_taken` means the destination holds the identity the body carries. The resource's shared
record was leased before the create, so no template-managed resource holds it. The worker then
distinguishes three cases:

- An earlier attempt of the same create was sent. That attempt may have created the resource, so the
  row is `failed` with `possibly_created` and `TEMPLATE-024`. It is excluded from retry and included in
  rollback.
- The holder is this installation's own copy from an earlier job whose installed-resource record is missing. The worker
  records it as installed and sends no destination call. That requires exactly one live lineage row
  for the resource that belongs to this installation, whose job is still on record, whose row reached
  `created` and `activated`, and whose version is the version being planned.
- Otherwise a resource that no template manages holds the identity. The row is `failed` with
  `TEMPLATE-033`, and the user renames or removes that resource before installing again.

### Per-resource state

A job row has independent axes: `create_status`, `rollback_status` and, on an update, `update_status`.
The presentation `status` is the rollback value when set, then the update value, then the creation value.

| Axis | Values |
|---|---|
| `create_status` | `pending`, `created`, `created_inactive`, `reused`, `failed`, `skipped` |
| `rollback_status` | `none`, `deleted`, `retained_modified_since_import`, `refused`, `not_deleted_never_created`, `not_deleted_never_attempted`, `superseded`, `retained_shared` |
| `update_status` | `pending`, `updated`, `added`, `unchanged`, `skipped_kept_mine`, `orphaned`, `removed`, `adopted`, `conflict`, `refused`, `failed` |

A row held back for a model also carries `waiting_for_models`, the models it waits for.

The terminal state of an import comes from the creation axis and the model states. A failed row, or a
failed model, with a satisfied row gives `partial_failed`; with none it gives `failed`; otherwise
`completed`.
`created_inactive` is a resource status and never a job outcome, and `reused` counts as satisfied. An
update job derives its outcome from the update axis, where `unchanged`, `skipped_kept_mine` and
`orphaned` also count as satisfied and `pending` does not.

### Actions

The server computes `available_actions` for every job read and re-derives them when an action
arrives. An action not on the list is refused with `TEMPLATE-023`. A job holds one `active_action` lock
(`none`, `import`, `retry`, `rollback`, `reactivate`, `update` or `uninstall`), claimed in the same
conditional write as the transition that starts work. Every transition is conditional on the expected
state and the item's `version`.

| Action | Route | Offered when |
|---|---|---|
| Cancel | `POST /templates/imports/{jobId}/cancel` | State is `awaiting_bindings`, `awaiting_conflict_resolution` or `in_progress`. Cancel stops scheduling; a task already dispatched finishes. |
| Retry | `POST /templates/imports/{jobId}/retry` | The job is settled in `partial_failed`, `failed` or `cancelled` and has retry candidates. |
| Rollback | `POST /templates/imports/{jobId}/rollback` | The job is settled in `partial_failed` or `cancelled` and has rollback candidates. The job state does not change while rows are deleted. |
| Reactivate | `POST /templates/imports/{jobId}/reactivate` | The job is `completed` or `partial_failed` and has a `created_inactive` row with a runtime id that never activated. |
| Resolve conflicts | `POST /templates/imports/{jobId}/conflicts` | An update or uninstall job is in `awaiting_conflict_resolution`. |

A retry starts a new execution over the same record. Its candidates are the rows that are not
satisfied and not `possibly_created`. It reads the creation axis only, so a resource the tenant
deleted after the import is not created again. An upgrade's retry candidates are the rows that are
`failed` or `pending`; a `conflict` or `refused` row is not retried, because the remedy for a conflict is
to preview again. A job made by the deploy installer needs `templates:admin` to retry, reactivate or
roll back.

A rollback removes exactly what the job created, from the job's own rows. It runs in the reverse of
the job's dependency order, one level at a time. The rollback candidates are the landed rows
(`created` or `created_inactive`) with a runtime id and the `possibly_created` rows; `reused` rows are
not candidates, because the job did not create them. Before a delete the task reads the resource and
decides whether the tenant changed it since import. The decision uses the destination's edit counter
when it has one and a timestamp otherwise; both are parsed, never compared as text. A resource the
tenant changed, or whose state cannot be read, is retained and reported. A refused delete is recorded
and not retried. A resource still used by another installation is retained as shared. The rollback machine
retries transient delete errors up to 3 times at 2 seconds with factor 2, deletes up to 10 resources per
level, and times out after 1 day. The outcome is judged over the candidate set only.

### Lists and reads

`GET /templates/imports` lists the tenant's jobs newest first from a base-table query, with `state`
(comma-separated, validated against the job states), `cursor` and `page_size` (1 to 100, default 20). A
malformed cursor restarts the listing. The response `summary` has `running`, `awaiting_input`,
`needs_recovery`, `concurrency_used` and `concurrency_limit`. The three state counts read the tenant's whole
job history on every call, so the cost grows with the 90-day retention window. `GET /templates/imports/{jobId}` returns
the job with its `version`, plan, rows, counts, warnings, `available_actions`, binding requirements and
`location`. The task token is never returned.

`GET /templates/imports/{jobId}/mappings` returns each runtime resource the job created and what it was
made from, read from the job's rows.

## Errors

| Code | Status | Cause |
|---|---|---|
| `TEMPLATE-011` | 409 | A region, capability or integration gate failed. |
| `TEMPLATE-012` | 422 | The entry needs a newer platform version. |
| `TEMPLATE-013` | 422 | A required variable has no value. |
| `TEMPLATE-014` | 422 or Row | A required integration binding is unresolved. On a submit it is a 422. After a create, a resource whose selected integration is missing is recorded `created_inactive` with this code on its row. |
| `TEMPLATE-016` | 409 | A subset of a package was requested. |
| `TEMPLATE-017` | Row | A destination refused a create or an update, or an update body could not be built. Recorded on the resource row. |
| `TEMPLATE-020` | 429 | The tenant has 10 unsettled jobs. |
| `TEMPLATE-021` | 404 | The job does not exist. |
| `TEMPLATE-022` | 409 | Another action holds the job, or its version moved. |
| `TEMPLATE-023` | 409 or Row | The action is not available in the job's state. On an update, a resource row that is `conflict` or `refused` carries it: the resource is not in the approved plan, the destination cannot be updated, or the plan has no action for its disposition. |
| `TEMPLATE-024` | Row | A create may have succeeded and needs reconciliation. Recorded on the resource row. |
| `TEMPLATE-025` | 409 | Importing the entry is disabled. |
| `TEMPLATE-026` | 409 | The park has ended. |
| `TEMPLATE-027` | Row | A resource was not attempted because a dependency failed. Recorded on the resource row. |
| `TEMPLATE-030` | Row | A body does not match its release checksum. Recorded on the resource row. |
| `TEMPLATE-033` | 409 | The installation has blockers. |
| `TEMPLATE-034` | 409 | Another job holds the lease of a shared resource. |
| `TEMPLATE-036` | 409 | The import needs a self-hosted model it cannot install: a platform administrator is needed, no release is in range, an installation needs repair, or two resources need it at ranges no version satisfies. |
| `TEMPLATE-037` | Row | A self-hosted model the resource needs did not become ready, so the resource stays inactive (or, on an upgrade, on its old version). Recorded on the resource row with the model and the reason. |

A status of `Row` means the code is never an HTTP response status. The service records it on a resource row of the job.

## Limits

| Limit | Value |
|---|---|
| Unsettled jobs per tenant | 10 |
| Resources per import with its dependencies | 100 |
| Resources run concurrently within one level | 10 |
| Park, waiting for an answer | 7 days |
| Check of a model being installed | every 30 seconds |
| Wait for a model, from the first check | 60 minutes |
| Models in one Models Service call | 50 |
| Import execution | 30 days |
| Rollback execution | 1 day |
| Retention of a terminal job | 90 days |
| Destination call timeout, worker | 30 seconds |
| Destination call timeout, API | 20 seconds |
| Choices in one submit or conflict answer | 100 |

## Related

- [Installations](installations.md)
- [Catalog](catalog.md)
- [Hydration](hydration.md)
- [Overview](overview.md)
