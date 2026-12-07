---
type: Domain Topic
title: Agent runs
description: How a run starts, what a runtime ingests while it executes, how the run ends, and the timers and limits that bound it.
status: draft
owners:
- media-platform
sources:
- id: agents-runs-domain
  title: backend/src/agents/domain/runs.py
  resource: ../../../backend/src/agents/domain/runs.py
- id: agents-state-machines
  title: backend/src/agents/domain/state_machines.py
  resource: ../../../backend/src/agents/domain/state_machines.py
- id: agents-ingest-effects
  title: backend/src/agents/domain/ingest_effects.py
  resource: ../../../backend/src/agents/domain/ingest_effects.py
- id: agents-run-routes
  title: backend/src/agents/api/routes/runs.py
  resource: ../../../backend/src/agents/api/routes/runs.py
- id: agents-service-routes
  title: backend/src/agents/api/routes/service_routes.py
  resource: ../../../backend/src/agents/api/routes/service_routes.py
- id: agents-run-catalog
  title: backend/src/agents/infra/run_catalog.py
  resource: ../../../backend/src/agents/infra/run_catalog.py
- id: agents-fabric-repositories
  title: backend/src/agents/infra/fabric_repositories.py
  resource: ../../../backend/src/agents/infra/fabric_repositories.py
- id: agents-expiry-job
  title: backend/src/agents/workers/expiry_job/logic.py
  resource: ../../../backend/src/agents/workers/expiry_job/logic.py
---

# Agent runs

## Overview

A run is one unit of agent execution. The service creates the run row, pins everything the run
may use, and then waits for a runtime to fetch the run's context and report its progress in
ordered batches. The service does not execute the model. It records, bounds and gates what the
runtime reports.

A run has one of four kinds:

| Kind | Started by | Approver | Cap on permissions |
|---|---|---|---|
| `chat` | `POST /agents/runs`, by a signed-in user in a chat session | The user who started it | None; the user's own permissions apply. |
| `task` | `POST /agents/tasks`, by the pipeline agent-task node | Intended: the triggering user when the service can confirm that user may approve, otherwise the tenant's unattended approver teams. In practice no user and no team is named, so every approver check answers `NOT_APPROVER` (see [approvals](approvals.md)) | `agents:invoke` only. |
| `child` | A delegation granted through the gateway | The root run's approver, through a relayed interrupt | The parent run's cap. |
| `external` | A run started on behalf of an external client | The run's actor | The external cap, else `agents:invoke` only. |

Every run records its root run, its depth and the delegation depth that remains. A run starts
with a delegation depth of 3.

## Rules and behaviour

### Start of a chat run

`POST /agents/runs` resolves the agent in this order: `agentRef.agentId`, then
`agentRef.capability` resolved to one active agent, then the agent bound to the session. A
missing agent answers `404`. A capability that no active agent offers answers `422`.

The start-time catalog assembler reads the agent's default version, the tenant policy, a
healthy deployment, the model profile, the model rates and the caller's team snapshot. The run
then pins these values in a registry snapshot:

- the agent version and its digest;
- the skill versions, at most 24, as `{skill_id, version, digest, source}`;
- the effective tools of the chat, with the chat's tool selection version;
- the model profile and its provider model identifier;
- the deployment and its runtime.

The start is refused, and no run row is written, in these cases:

| Case | Code | Status |
|---|---|---|
| The agent is unknown, inactive or has no default version | `NO_HEALTHY_DEPLOYMENT` | 422 |
| No deployment with a usable health tier serves the run kind and Region | `NO_HEALTHY_DEPLOYMENT` | 503, retryable |
| The chosen model profile is not on the tenant's allowed list | `MODEL_NOT_ALLOWED` | 422 |
| The team lookup fails | `SERVICE_UNAVAILABLE` | 503, retryable |

A refused start writes an audit record that names the agent and the code.

A started chat run answers `201` with a stream descriptor. A run whose worst-case cost exceeds
the tenant's high-cost threshold is created in `awaiting-approval` with its approval interrupt
open, and answers `202` with the approval action identifier and no stream. The estimate is
`maxInvocations × (8000 × inputRate + 1000 × outputRate) ÷ 1,000,000`. The default threshold
is `5.00`. A null threshold never makes a run high cost. A model with no rate always makes the
run high cost. When the request carries `input`, its parts are appended to the chat history
before the runtime reads the context.

The model of a chat run resolves in this order: `modelProfileId` in the request, the model
chosen on the session, the caller's saved default for the agent, and the agent version's
default. The profile must be active, on the tenant's allowed list and in the version's
supported list. A profile that fails is cleared from the session and from the saved default,
and the start answers `422 MODEL_NOT_ALLOWED`, so the client can retry on the default.

The active-time budget of a chat run is the agent version's `limits.max_duration_seconds`,
and its deadline is the start time plus that budget. The runtime must send its first batch
within 120 seconds of the start, and within 120 seconds of each resume.

### Start of a task run

`POST /agents/tasks` is called only by the pipeline agent-task node, authenticated with the
node's role (see [deployment](deployment.md)). The tenant in the body must equal the caller's
tenant, otherwise the answer is `403 ACTOR_MISMATCH`. The route resolves the agent in the same
way as a chat run and starts the run through the task catalog.

| Aspect | Rule |
|---|---|
| Actor | The triggering user when the body names one, otherwise the pipeline. |
| Tool grant | The body's `toolsAllowed` intersected with the agent's effective tools. |
| Active-time budget | The body's `timeoutSeconds`, or 300 seconds when it is 0. |
| Callback deadline | The start time plus the budget plus 72 hours. The run's `expires_at` is the callback deadline. |
| Team snapshot | The triggering user's groups, filtered to the tenant's teams; empty when the pipeline triggered the run. |
| Model | The default model profile of the agent version. |
| Response | `201` with `runId`, `status`, the runtime ARN, the qualifier (`live`) and a runtime session identifier of at least 33 characters. An approval-gated start also carries `approvalActionId`. |

The task content and instructions are stored in the run row and handed to the runtime only
through the context fetch. An unavailable agent answers `422`.

### Context fetch

`POST /agents/runs/{runId}/context` returns the run context: the pinned agent version, skills,
model, tools, history, limits and the ingest cursors. Only the `agents-run-contract` service
may call it, bound to the run (see [deployment](deployment.md)). A run that the caller's lookup
does not find yet answers `503` with `Retry-After`.

### Ingest

`POST /agents/runs/{runId}/events` accepts one batch with `batchSequence`, `events`, `messages`,
`usage` and an optional `terminal`. The service answers `202` with `acceptedThroughSequence`
and `runStatus`.

| Rule | Behaviour |
|---|---|
| Replay | A repeated batch does not get its earlier result back. The service keeps the last answer only as an in-memory mark on the run object, and each request loads the run fresh, so the mark is absent. A repeated batch with events fails the contiguity check and answers `409 SEQUENCE_GAP`. A repeat after the terminal batch answers `409 RUN_NOT_OPEN`. Side effects are not applied twice. The runtime resumes from `expectedSequence`. |
| Terminal run | A batch for a terminal run answers `409 RUN_NOT_OPEN`. |
| Contiguity | The first event of a batch must carry the next expected `sequence`, otherwise the answer is `409 SEQUENCE_GAP` with `expectedSequence`. |
| First batch | A first event of type `RunStarted` moves a run from `starting` to `running`, clears the start watchdog and records a successful start for the deployment's health. |
| Terminal batch | A `terminal` object moves the run to its one terminal status and records the first reason only. |

After a batch is accepted, once, the service applies its effects:

1. Stores every event in the run's partition, for `GET /agents/runs/{runId}/events`.
2. Appends the batch's `assistant` and `tool` messages to the chat session. A run with no
   session, such as a task, appends nothing.
3. Records usage as cost facts (see [cost](cost.md)).
4. Opens an interrupt for each `ApprovalRequested`, `AuthorizationRequired` and `InputRequired`
   event, and pauses the run (see [approvals](approvals.md)).
5. For a terminal `task` run, stores the answer and writes an `AgentTaskCompleted` outbox row,
   which the task callback worker turns into a Step Functions answer.
6. For a terminal `child` run, keeps the child's answer parts and usage on its delegation grant
   (see [delegations](delegations.md)).

### Cancel, deadline and expiry

- `POST /agents/runs/{runId}/cancel` ends an open run `cancelled` with reason `cancelled`.
  A terminal run answers `409 RUN_NOT_OPEN`. Every open descendant ends `cancelled` with reason
  `parent-cancelled`. Actions that are not yet executing are cancelled, and an open interrupt is
  abandoned. An executing action is left to report its own outcome.
- `RunService.check_deadline` ends a run past its deadline `failed` with reason
  `deadline-exceeded`. No route or worker calls it; the deadline is recorded on the run and the
  runtime enforces it.
- A resume does not move the deadline. `RunService.resume_run` extends it only when the run object carries an in-memory pause mark, which `RunService.pause_run` sets and no route or worker calls. A pause from the ingest path stores the status and the open interrupt only, so a resume re-arms the 120 second start window and leaves the deadline as it was.
- The expiry job ends a run that never delivered its first batch with reason
  `runtime-not-started`, and a resumed run that never came back with reason
  `runtime-not-resumed`. Both end `failed`, and the descendants are cancelled.

### Reads and content

| Route | Rule |
|---|---|
| `GET /agents/runs` | Lists the caller's own runs, newest first. `scope=tenant` lists every run of the tenant and needs `agents:manage`. Filters: `agentId`, `kind`, `status`, `from`, `to`. `pageSize` defaults to 20 and is clamped to 100. |
| `GET /agents/runs/{runId}` | One run in the caller's tenant. An unknown run and another tenant's run both answer `404`. A task run's view carries `pipelineRef`, but the view reads snake_case keys from the stored task and the task is stored in camelCase, so its `pipelineId`, `executionId` and `nodeRunId` are null. |
| `GET /agents/runs/{runId}/children` | The run's delegated child runs, oldest first. |
| `GET /agents/runs/{runId}/events` | Events from `fromSequence`, for reconnection. `pageSize` defaults to 100 and is clamped to 100. Another user's run needs `agents:read_run_content` and writes a `run_content_read` audit record. |
| `GET /agents/runs/{runId}/steps/{stepId}/documents` | The arguments and result of one tool call. The run's own actor reads them. Another user's run needs `agents:read_run_content` (`403 ACTOR_MISMATCH` without it) and writes an audit record. A run past retention answers `retained: false`. |
| `POST /agents/runs/{runId}/client-timings` | The browser reports its first-token time and stall count. Only the run's own actor may call it; another caller answers `404`. The route validates the body and answers `204`. |

### Resume

`POST /agents/runs/{runId}/input` resumes a paused run. The run must be in `awaiting-input`,
`awaiting-approval` or `awaiting-authorization`, otherwise the answer is `409 RUN_NOT_OPEN`.

| `kind` | Requirement |
|---|---|
| `approval` or `authorization` | `interruptId` names an interrupt of this run that is already `answered`. An interrupt that is still open answers `409 INTERRUPT_NOT_OPEN`. |
| `message` | `parts` is non-empty, and the run waits on an open `input` interrupt. The service answers the interrupt, appends the parts to the chat history and resumes the run. |

A chat run answers with a new stream descriptor, and the browser reconnects. Any other run is
resumed by the resume worker, and the route answers `{runId, status: "running", resume:
"resume-worker"}`. A caller that is the internal gateway is refused with `403`. The external
gateway may send `message` input only.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> starting
    [*] --> awaiting_approval: high-cost start
    [*] --> running: external run
    starting --> running: first batch
    starting --> awaiting_approval: pause before first batch
    starting --> awaiting_authorization
    starting --> awaiting_input
    running --> awaiting_approval
    running --> awaiting_authorization
    running --> awaiting_input
    awaiting_approval --> running: answered
    awaiting_approval --> starting: high-cost start approved
    awaiting_authorization --> running
    awaiting_input --> running
    starting --> failed: runtime never started
    starting --> outcome_unknown
    running --> completed
    running --> failed
    running --> partial
    running --> outcome_unknown
    starting --> cancelled
    running --> cancelled
    awaiting_approval --> cancelled
    awaiting_authorization --> cancelled
    awaiting_input --> cancelled
    completed --> [*]
    failed --> [*]
    partial --> [*]
    cancelled --> [*]
    outcome_unknown --> [*]
```

The diagram shows every legal move of a run; a paused run can only resume or be cancelled, and
each terminal status is written once.

An external run never enters an `awaiting-*` status. A move that is not an edge in the diagram,
or any move out of a terminal status, is refused with `409 RUN_NOT_OPEN`.

## Interfaces

| Route | Caller | Reference |
|---|---|---|
| `POST /agents/runs`, `POST /agents/runs/{runId}/input`, `POST /agents/runs/{runId}/cancel` | A signed-in user, `agents:invoke` | [API](api.md) |
| `GET /agents/runs/{runId}` and `GET /agents/runs/{runId}/children` | A signed-in user, `agents:read` | [API](api.md) |
| `POST /agents/runs/{runId}/context` and `POST /agents/runs/{runId}/events` | The `agents-run-contract` service, `agents.runs:write` | [API](api.md) |
| `POST /agents/tasks` | The `pipeline-node` service, `agents.tasks:create` | [API](api.md) |

## Errors

| Code | Status | Raised when |
|---|---|---|
| `RUN_NOT_OPEN` | 409 | A move leaves a terminal status, an input arrives for a run that is not paused, or a batch arrives for a terminal run. |
| `SEQUENCE_GAP` | 409 | A batch does not start at the next event sequence. |
| `NO_HEALTHY_DEPLOYMENT` | 503 or 422 | No usable deployment, or an unavailable agent. |
| `MODEL_NOT_ALLOWED` | 422 | The model profile is not on the tenant's allowed list. |
| `ACTOR_MISMATCH` | 403 | A task start from another principal or tenant, or a content read without permission. |
| `INTERRUPT_NOT_OPEN` | 409 | The interrupt named by a resume is not answered, or the run is not waiting for input. |

## Limits

| Limit | Value |
|---|---|
| Runtime start window | 120 seconds, at start and at each resume |
| Chat active-time budget | The agent version's `limits.max_duration_seconds` |
| Task active-time budget | The body's `timeoutSeconds`, or 300 seconds |
| Task callback window | Budget plus 72 hours |
| Skills pinned per run | 24 |
| Effective tools per run | 128 |
| Delegation depth at start | 3 |
| Run list page size | 20 by default, 100 at most |
| Run event page size | 100 |

## Related

- [Approvals](approvals.md)
- [Delegations](delegations.md)
- [Cost](cost.md)
- [Workers](workers.md)
- [Deployment](deployment.md)
