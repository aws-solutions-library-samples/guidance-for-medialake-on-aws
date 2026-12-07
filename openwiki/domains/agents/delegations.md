---
type: Domain Topic
title: Agent delegations
description: How a running agent hands work to another agent as a child run, how the grant narrows, and how a child's pause reaches the person who can answer it.
status: draft
owners:
- media-platform
sources:
- id: agents-delegation
  title: backend/src/agents/domain/delegation.py
  resource: ../../../backend/src/agents/domain/delegation.py
- id: agents-delegation-routes
  title: backend/src/agents/api/routes/delegations.py
  resource: ../../../backend/src/agents/api/routes/delegations.py
- id: agents-delegation-worker
  title: backend/src/agents/workers/delegation_worker/handler.py
  resource: ../../../backend/src/agents/workers/delegation_worker/handler.py
- id: agents-delegation-ports
  title: backend/src/agents/infra/delegation_ports.py
  resource: ../../../backend/src/agents/infra/delegation_ports.py
---

# Agent delegations

## Overview

A running agent delegates a task by capability. The service creates a child run for the agent
that offers the capability, narrows what the child may do, and queues the child's start. The
parent reads the child's answer later through the delegation identifier. Delegation is a tool
that the gateway exposes to the model as `delegate_to_capability` and `get_delegation_result`.

## Rules and behaviour

### Who may call

Only a gateway's service principal calls the delegation routes, acting for a user. The two
principals are `agents-gateway` and `agents-external-gateway`. Any other caller, and a call with
no user, answers `403 FORBIDDEN`. The parent run is named by the header `X-ML-Run-Id`, which only
the gateway interceptor sets. It never comes from the tool input.

### Grant conditions

A delegation is refused with `DELEGATION_DENIED` unless all of these hold:

- the bound parent run exists in the caller's tenant;
- the parent is in `starting` or `running`;
- the parent's actor is the acting user;
- the user holds `agents:invoke`;
- an active agent offers the `capability` (a tenant-owned agent is preferred to a platform
  agent, then the agent whose default version was published first);
- when the parent is an external run, the agent is on the tenant's
  `externalClients.allowedAgentIds` list.

A request without a non-empty `task` answers `422 UNPROCESSABLE_ENTITY` with field `task`. A `deadlineSeconds` that is not an integer, or is below 1, answers `422 UNPROCESSABLE_ENTITY` with field `deadlineSeconds`. A parent with no remaining delegation depth answers `LIMIT_EXCEEDED`. A capability with no
usable deployment answers `NO_HEALTHY_DEPLOYMENT` before anything is written.

The routes answer a `DELEGATION_DENIED` or `LIMIT_EXCEEDED` refusal with status `200` and a body
of `{status: "refused", error: {code, message}}`. The gateway turns any 4xx from this target
into a generic error, so the interceptor lifts the body into an MCP error result.

### Narrowing

| Value | Rule of the child |
|---|---|
| Tools | The parent's tools, intersected with the requested `requestedToolIds` and with the child version's tools. |
| Delegation depth | The smaller of the parent's remaining depth minus 1 and the child version's `max_delegation_depth`. |
| Invocations | The child version's `max_invocations`, and no more than the parent's grant when the parent is a child. |
| Deadline | The earliest of the child version's duration, the requested `deadlineSeconds` (840 seconds when absent, and never above 840), and the parent's deadline. |
| Tenant, actor, cap, teams, trace | Copied from the parent. |
| Memory | Off. A child has no conversation to remember. |
| Deployment | The router picks an IAM-inbound deployment (see [registry](registry.md)). |

`maxTokens` and `maxCost` in the request are stored on the grant and reported, and they are
never enforced.

### Start and result

`POST /agents/delegations` is idempotent per `Idempotency-Key` and answers `201` with
`delegationId`, `childRunId` and `status: "started"`. The service writes the grant and the
child run in `starting`, then sends the child's run identifier to the delegation queue. The
delegation worker reads the queue and invokes the child's runtime on its `live` endpoint. The
invoke returns when the child ends, which the 840-second deadline bounds. A run that is no
longer `starting` is skipped. A failed invoke expires the run's start window, and the sweep ends
the run `failed` with reason `runtime-not-started`.

`GET /agents/delegations/{delegationId}` answers for the parent run only. Another run's
delegation answers a `200` refusal body with `DELEGATION_DENIED`, as the create route does, and an unknown identifier answers `404`. While the child is open, the
answer carries its status (`started`, or the run status) and its open interrupt, if any. After
the child ends, the answer carries the child's answer parts and its usage (`inputTokens`,
`outputTokens` and `cost` when it is priced). Only the parent run reads the result.

### A child's pause

An interrupt of a child run reaches the person through the parent's own pause. The parent mints
a relayed copy of the interrupt under its own identifier, with `relayedFrom` naming the
interrupt below. A relayed copy keeps the child's expiry and approver rule and opens no
action, because the child's action is the record. The service sends no second notification for
a copy.

- A decision on the interrupt at the bottom answers every copy above it in one pass, and the
  non-chat runs among them resume from the bottom up. A chat run at the top is resumed by its
  browser with its own copy's identifier.
- When a run that holds an open interrupt ends, each run above it that is paused on a relayed
  copy is cancelled with reason `cancelled`. A cancel of a run also cancels every open
  descendant with reason `parent-cancelled`.

## Interfaces

| Route | Caller | Purpose |
|---|---|---|
| `POST /agents/delegations` | A gateway, `agents:invoke` | Delegate a task to a capability. |
| `GET /agents/delegations/{delegationId}` | A gateway, `agents:invoke` | Read the child's status, answer and usage. |
| `GET /agents/runs/{runId}/children` | A signed-in user, `agents:read` | List the child runs of a run. |

## Errors

| Code | Status | Raised when |
|---|---|---|
| `DELEGATION_DENIED` | 200 with a refusal body | A grant condition fails, or another run reads the result. |
| `LIMIT_EXCEEDED` | 409, or 200 with a refusal body | The parent has no delegation depth left. |
| `UNPROCESSABLE_ENTITY` | 422 | The `task` is empty, or `deadlineSeconds` is not a positive integer. |
| `NO_HEALTHY_DEPLOYMENT` | 503 | No deployment serves the child. |
| `VALIDATION_ERROR` | 400 | The `Idempotency-Key` is missing, or is not 8 to 128 characters. |
| `IDEMPOTENCY_MISMATCH` | 409 | The same key arrives with a different body. |

## Limits

| Limit | Value |
|---|---|
| Delegation depth at the root run | 3 |
| Child deadline cap from the request | 840 seconds |

## Related

- [Runs](runs.md)
- [Approvals](approvals.md)
- [Gateway](gateway.md)
- [Registry](registry.md)
