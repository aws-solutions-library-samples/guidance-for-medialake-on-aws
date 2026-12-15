---
type: Domain Topic
title: Agent workers
description: What each agents worker does, what triggers it, and how events, queues, tiering and tenant erasure fit together.
status: draft
owners:
- media-platform
sources:
- id: agents-workers
  title: backend/src/agents/workers
  resource: ../../../backend/src/agents/workers
- id: agents-fabric-workers-construct
  title: infra/constructs/domain/agents_fabric_workers.py
  resource: ../../../infra/constructs/domain/agents_fabric_workers.py
- id: agents-service-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
- id: agents-stream-dispatcher
  title: backend/src/agents/workers/stream_dispatcher/logic.py
  resource: ../../../backend/src/agents/workers/stream_dispatcher/logic.py
- id: agents-outbox-relay
  title: backend/src/agents/workers/outbox_relay/logic.py
  resource: ../../../backend/src/agents/workers/outbox_relay/logic.py
- id: agents-expiry-job
  title: backend/src/agents/workers/expiry_job/handler.py
  resource: ../../../backend/src/agents/workers/expiry_job/handler.py
- id: agents-tenant-deprovision
  title: backend/src/agents/workers/tenant_deprovision/logic.py
  resource: ../../../backend/src/agents/workers/tenant_deprovision/logic.py
- id: agents-run-archiver
  title: backend/src/agents/workers/run_archiver/logic.py
  resource: ../../../backend/src/agents/workers/run_archiver/logic.py
---

# Agent workers

## Overview

The service runs one API function and a set of workers. Most workers read one queue that the
stream dispatcher fills from the agents table stream. Others run on a schedule or react to an
event rule. Every queue has a dead-letter queue, a retention of 14 days and a visibility timeout
of six times its consumer's timeout.

## Rules and behaviour

### Worker map

| Worker | Trigger | What it does |
|---|---|---|
| `stream_dispatcher` | Agents table stream, filtered to outbox inserts, time-to-live removals and run-row writes. Batch 100, partial batch response. | Routes each record, unchanged, to the consumer queues below. Reads no table. |
| `outbox_relay` | Outbox relay queue, batch 10 | Publishes each outbox row to the event bus and stamps `publishedAt` on the row. |
| `index_agents` | Agents table stream, batch 100, bisect on error, three retries, dead-letter queue | Projects agent rows into the `agents` search index. An insert or modify upserts and a remove deletes. |
| `cost_fact_archiver` | Cost-fact queue | Merges an expired cost fact into the cold tier (see [cost](cost.md)). |
| `run_archiver` | Run-archiver queue, batch 25, concurrency 2, partial batch response | Writes the run tombstone and deletes the run store prefix of an expired run. |
| `invocations_projector`, `invocations_indexer` | Queues fed by the dispatcher | Map a run to the conformed invocation fact and write it to the search index (see [cost](cost.md)). |
| `invocations_archiver` | The buffer queue that the projector fills | Drains the queue into one idempotent merge into the cold export (see [cost](cost.md)). The stack builds the projector, the buffer queue and this worker only when an invocations cold tier is configured. The queue keeps messages 14 days, with a visibility timeout of 6 minutes. The worker reads batches of up to 1,000 messages with a 60 second window, answers partial batch failures, and runs with a reserved concurrency of 1 so that only one commit reaches the table at a time. |
| `expiry_job` | Schedule, every minute | Five sweeps over the due pointers (see below). |
| `pricing_worker` | Schedule, every hour | Reprices unpriced cost facts (see [cost](cost.md)). |
| `deployment_health` | Schedule, every 5 minutes | Checks deployment and MCP server health (see [registry](registry.md) and [MCP servers](mcp-servers.md)). It also runs for one server when a route invokes it. |
| `resume_worker` | Resume queue, batch 10 | Re-invokes a non-chat run's runtime after its interrupt is answered. |
| `delegation_worker` | Delegation queue, batch 1 | Starts a delegated child run (see [delegations](delegations.md)). |
| `task_callback` | Event rule on `AgentTaskCompleted` from `media-lake.agents` | Answers the Step Functions task token of a pipeline agent-task node. |
| `prompt_projection` | Buffered subscription to the prompts events | Folds prompt events into the projection (see [registry](registry.md)). |
| `sync_to_agentcore` | Event rule on `AgentCreated`, `AgentUpdated` and `AgentDeleted` | Logs the event and answers `accepted`. It makes no AgentCore call. |
| `tenant_deprovision` | Buffered subscription to `TenantDeletionRequested` from `media-lake.tenants`, and the deprovision final-pass queue | Erases the tenant's agents data. |
| `gateway_interceptor` | The AgentCore Gateway, on every MCP request and response | Applies the tool policy (see [gateway](gateway.md)). |
| `live_check_mcp` | A function URL, only when `agents.live_check_fixtures_enabled` is on | A fixture MCP server for live checks. |

### Stream dispatch

The dispatcher applies three rules and nothing else:

1. An `INSERT` of an outbox row goes to the outbox relay queue.
2. A time-to-live `REMOVE`, recognised by the principal `dynamodb.amazonaws.com`, goes to the
   cost-fact, run-archiver and deprovision final-pass queues. Each consumer filters again.
3. An `INSERT` or `MODIFY` of a run row that names an agent goes to the invocation projector and
   indexer queues.

A user write, a user delete and any other modification go nowhere. A record that fails to send
is reported by its sequence number, so the batch bisects and retries and then dead-letters.

### Outbox and events

A state change and its event are written in the same transaction as an outbox row. The relay
turns the row into an event with source `media-lake.agents`, the row's detail type and a copy
of its detail, publishes it and stamps `publishedAt`. Delivery is at least once, and a consumer
drops a duplicate by `event_id`. A record that fails to publish is reported so the queue
redelivers it, and a record that keeps failing lands in the dead-letter queue. A row that is
rewritten with the same event identifier is a `MODIFY`, which the dispatcher does not relay, so
each event publishes once.

The relay also projects the audit records of a server into the server's activity partition,
kept for 30 days (see [MCP servers](mcp-servers.md)).

### Expiry job

Each run of the job reads the due pointers in the `FABRIC#DUE#*` partitions with a query of
`SK <= now` and never scans the table. The pointers are written and cleared in the same
transaction as the state change that opens or clears the thing they point at.

| Sweep | Due pointer | Action |
|---|---|---|
| Open interrupts past `expiresAt` | `FABRIC#DUE#INTERRUPT` | Expires the interrupt and cancels its run with the kind's reason. |
| Runs past `runtimeExpectedBy` | `FABRIC#DUE#RUNTIME` | Ends the run `failed` with `runtime-not-started` or `runtime-not-resumed`. |
| Executing actions of an ended run | `FABRIC#DUE#ACTION` | Ends an action still executing 15 minutes after its run ended as `outcome-unknown`. |
| Answered chat interrupts not resumed | `FABRIC#DUE#ANSWERED` | Cancels the run with `resume-expired`. |
| Runs and actions with no terminal record | `FABRIC#DUE#RECONCILE` | Ends a run or action that has no terminal record 24 hours after it was due. It counts them in `MissingTerminalRecords` and, for actions ended `outcome-unknown`, in `OutcomeUnknownActions`. |

The pricing worker reads a further pointer for unpriced cost facts (`FABRIC#DUE#UNPRICED`).

### Task callback

The worker reads the Step Functions token from the run row. A completed status answers
`SendTaskSuccess` with `payload_uri`, `status`, `runId`, `outputRef` and `verdict`. Any other
status answers `SendTaskFailure` with the error code and a cause of at most 256 characters. A
run with no token is skipped. A token that Step Functions rejects as expired or already used is skipped as stale,
which keeps a repeated event harmless. Any other error is raised so the rule's retry and
dead-letter queue engage.

### Run archiving

When a terminal run's row expires, the dispatcher forwards the removal. The archiver first drops
the record when the tenant's `ERASED#` marker stands. It then writes the run's tombstone, so the
documents route keeps answering `retained: false`, and last deletes `agent-runs/{tenantId}/{runId}/`
from the run store. A crash between the steps leaves content behind and never a run without a
tombstone. No cold write happens here, because the run reached the invocation export while it
ran.

### Tenant erasure

The tenant deprovision worker runs two triggers: `TenantDeletionRequested`, and the removal of
the tenant's `ERASED#` marker, which the dispatcher forwards to the final-pass queue. It erases
in this order, and each step is idempotent:

1. Writes the `ERASED#` marker, which stops the run archiver from accepting the tenant's runs.
2. Deletes the tenant's partitions in the agents table.
3. Deletes the run store objects under `agent-runs/{tenantId}/`.
4. Deletes the tenant's rows in the invocation cold export.
5. Deletes the tenant's rows in the cost cold tier.
6. Deletes the tenant's AgentCore Memory events and records.

It then publishes exactly one `TenantDataErased` event with `domain` set to `agents`, through
`shared_utilities.events.publish_detail` so it reaches the EventsV2 bus audit listens on. A bus
that does not accept the event fails the record, which retries. A cold store with no workgroup
configured is skipped.

## Interfaces

| Interface | Reference |
|---|---|
| Events the workers publish and consume | [Events](events.md) |
| Deployment of each worker | [Architecture](architecture.md) |

## Limits

| Limit | Value |
|---|---|
| Expiry job period | 1 minute |
| Deployment health period | 5 minutes |
| Pricing period | 1 hour |
| Queue retention | 14 days |
| Run archiver batch | 25, with a concurrency of 2 |
| Stream dispatcher batch | 100 |

## Related

- [Runs](runs.md)
- [Approvals](approvals.md)
- [Cost](cost.md)
- [Deployment](deployment.md)
