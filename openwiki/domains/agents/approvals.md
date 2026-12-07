---
type: Domain Topic
title: Agent interrupts, actions and approvals
description: How a run pauses for approval, input or authorization, how a person decides, and how interrupts and actions expire and end.
status: draft
owners:
- media-platform
sources:
- id: agents-interrupts
  title: backend/src/agents/domain/interrupts.py
  resource: ../../../backend/src/agents/domain/interrupts.py
- id: agents-actions
  title: backend/src/agents/domain/actions.py
  resource: ../../../backend/src/agents/domain/actions.py
- id: agents-state-machines
  title: backend/src/agents/domain/state_machines.py
  resource: ../../../backend/src/agents/domain/state_machines.py
- id: agents-ingest-effects
  title: backend/src/agents/domain/ingest_effects.py
  resource: ../../../backend/src/agents/domain/ingest_effects.py
- id: agents-interrupt-routes
  title: backend/src/agents/api/routes/interrupts_actions.py
  resource: ../../../backend/src/agents/api/routes/interrupts_actions.py
- id: agents-expiry-job
  title: backend/src/agents/workers/expiry_job/logic.py
  resource: ../../../backend/src/agents/workers/expiry_job/logic.py
- id: agents-resume-worker
  title: backend/src/agents/workers/resume_worker/logic.py
  resource: ../../../backend/src/agents/workers/resume_worker/logic.py
---

# Agent interrupts, actions and approvals

## Overview

A run pauses when it needs a person. The pause is a run interrupt. An interrupt has one of
three kinds:

| Kind | Opened by the runtime event | Run status while open |
|---|---|---|
| `approval` | `ApprovalRequested` | `awaiting-approval` |
| `authorization` | `AuthorizationRequired` | `awaiting-authorization` |
| `input` | `InputRequired` | `awaiting-input` |

An approval interrupt belongs to an action, the record of one side effect. The interrupt
identifier of an approval equals its action identifier. A person decides the action. The
decision answers the interrupt, and the run resumes.

## Rules and behaviour

### Opening an interrupt

When an accepted ingest batch carries one of the three events, the service opens the interrupt
once. A redelivered event for an interrupt that already exists changes nothing. The interrupt
records its run, the root run, the message, an optional response schema, the tool call, the
approver rule, the page address `{ui}/interrupts/{interruptId}` and its expiry. The address
carries no token. The run moves to the matching `awaiting-*` status and records the interrupt
as its open interrupt.

An approval interrupt on a run that is not a relayed copy also opens an action in
`awaiting-approval` with a pending approval request. The action records the tool name, a
digest of the arguments, the effect class from the event (default `write`) and an idempotency
key built from the run and the tool call. Its `requested_by` is the agent.

### Expiry

| Run root | Expiry of an interrupt |
|---|---|
| `chat` or `external` | 24 hours after it opens |
| `task` | 72 hours after it opens |

The expiry job (see [workers](workers.md)) expires an open interrupt that is past its expiry
and cancels its run with the reason for the kind: `approval-expired`, `input-expired` or
`authorization-expired`. On an external run, a direct call that is gated expires only its
action and leaves the run alone. A chat run whose interrupt was answered but which was never
resumed is cancelled with reason `resume-expired` when the interrupt's expiry passes.

### The approver rule

Each interrupt carries an approver rule.

| Run kind | Rule | Who satisfies it |
|---|---|---|
| `chat`, `external` | `actor` | The run's actor. |
| `child` | `root-approver` | The root run's approver, through relayed copies. |
| `task` | `task-approver` | The triggering user when the service can confirm that user may approve, otherwise a member of a team in the tenant's `unattendedApproverTeamIds`. |

The ingest path opens each interrupt through `InterruptService.open_interrupt` without the
triggering user and without the tenant's team list. The stored rule of a `task` or `child`
run therefore names no user and no team, and only a `chat` or `external` run stores the
actor. The routes decide the rule as follows: the caller satisfies it when the caller is the
named user, or when one of the caller's teams is in the rule's team list. A caller who does not satisfy the rule answers `403 NOT_APPROVER`. Because a `task` or `child` rule names nobody, every approver check on those interrupts answers `403 NOT_APPROVER`. An
unknown interrupt, or one in another tenant, answers `404`.

### Deciding an action

`POST /agents/actions/{actionId}/decision` takes `decision` (`approve` or `reject`) and an
optional `comment`. Only a signed-in person decides. A request context from either gateway is
refused with `403 FORBIDDEN`.

1. The caller must satisfy the interrupt's approver rule, otherwise `403 NOT_APPROVER`. An action
   with the effect class `oauth-scope` is decided only by the user who started the sign-in.
2. The action must be `awaiting-approval` and not expired, otherwise the answer is
   `409 INTERRUPT_NOT_OPEN` or `409 APPROVAL_EXPIRED`.
3. An approval returns the action to `authorized` with the approval `approved`. A rejection ends
   the action `cancelled` with the approval `rejected`, and the model sees `APPROVAL_REJECTED`.
4. The route answers the interrupt (`approved` or `rejected`) and answers every relayed copy
   above it (see [delegations](delegations.md)).
5. A chat run resumes when the browser calls `POST /agents/runs/{runId}/input`. A run of any
   other kind is resumed by the resume worker, which the route dispatches. The answer carries
   `resume: "run-input"` or `resume: "resume-worker"`.

`GET /agents/actions` lists the pending actions that the caller may decide, following the
approver rule. An action with no interrupt, such as an OAuth scope approval, is listed only for
its requester. Only `status=pending` is served, and any other value answers `400`.
`GET /agents/actions/{actionId}` reads one action.

### One approved retry

An approval is bound to one call. After approval, the action accepts one retry, and only when
the retry matches the action's run, actor, tool and argument digest and the approval is
unused. A reuse or a mismatch answers `403 POLICY_DENIED`. Accepting the retry marks the
approval used and moves the action to `executing`.

### Whether an action needs approval

The tool's approval need decides first: `always` needs approval and `never` does not. The
`policy` need follows the tenant's `approvalRequiredActions` list. The default list holds
`destructive`, `external-publish`, `permission-change`, `protected-export`, `external-message`,
`oauth-scope` and `high-cost-run`.

### Unattended runs

The tenant policy holds `pauseOnUnattended`, which defaults to on, and a run pins it at start.
`InterruptService.unattended_answer` defines the answers for a `task` or `child` run when the
flag is off: an approval need answers `APPROVAL_REQUIRED` to the model, an authorization need
answers `AUTHORIZATION_REQUIRED`, and an input need ends the run `partial`. A high-cost child
answers `APPROVAL_REQUIRED` and is not created. A `chat` run is never affected. No route or
worker calls these answers, so the flag does not change how a deployed run pauses.

### Run end

When a run ends, each of its actions that is not yet executing ends `cancelled`, with the run's
reason as its outcome detail and, for an action that awaited approval, the approval `expired`.
An open interrupt is abandoned. An action that is `executing` waits for its own outcome. The
expiry job ends an action that is still `executing` 15 minutes after its run ended as
`outcome-unknown` with the detail `no-outcome-after-run-end`.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> proposed
    proposed --> authorized: policy allows
    proposed --> cancelled: run ended
    authorized --> executing: no approval needed
    authorized --> awaiting_approval: approval needed
    authorized --> cancelled: run ended
    awaiting_approval --> authorized: approved
    awaiting_approval --> cancelled: rejected, expired or run ended
    executing --> completed
    executing --> failed
    executing --> partial
    executing --> outcome_unknown
    completed --> [*]
    failed --> [*]
    partial --> [*]
    cancelled --> [*]
    outcome_unknown --> [*]
```

The diagram shows the action states. An executing action never ends `cancelled`, because its
call is in flight. A second terminal write is refused with `409 CONFLICT`.

An interrupt has the states `open`, `answered`, `expired` and `abandoned`. Only an open
interrupt resolves, to exactly one of the other three. Any other move answers
`409 INTERRUPT_NOT_OPEN`.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /agents/interrupts/{interruptId}` | `agents:invoke` | Read one interrupt, for anyone who satisfies its approver rule. |
| `GET /agents/runs/{runId}/interrupts` | `agents:invoke` | List a run's interrupts, newest first. |
| `GET /agents/actions` | `agents:invoke` | List the caller's pending decisions. |
| `GET /agents/actions/{actionId}` | `agents:invoke` | Read one action. |
| `POST /agents/actions/{actionId}/decision` | `agents:invoke` | Approve or reject. |

## Errors

| Code | Status | Raised when |
|---|---|---|
| `NOT_APPROVER` | 403 | The caller does not satisfy the approver rule. |
| `INTERRUPT_NOT_OPEN` | 409 | The interrupt or action is not pending, or has no approval. |
| `APPROVAL_EXPIRED` | 409 | The approval is past its expiry. |
| `APPROVAL_REJECTED` | 409 | The model's view of a rejected action. |
| `APPROVAL_REQUIRED` | 409 | An unattended run needs approval. |
| `AUTHORIZATION_REQUIRED` | 409 | A tool needs the user's authorization. |
| `POLICY_DENIED` | 403 | An approved retry does not match, or is used again. |

## Limits

| Limit | Value |
|---|---|
| Interrupt wait under a chat or external root | 24 hours |
| Interrupt wait under a task root | 72 hours |
| Grace before an executing action of an ended run is swept | 15 minutes |

## Related

- [Runs](runs.md)
- [Delegations](delegations.md)
- [Policy](policy.md)
- [Workers](workers.md)
