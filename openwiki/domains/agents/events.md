---
type: Domain Reference
title: Agents events
description: The events the agents service publishes and consumes, how they are delivered, and which events have no emitter.
status: draft
owners:
- media-platform
sources:
- id: agents-outbox-relay
  title: backend/src/agents/workers/outbox_relay/logic.py
  resource: ../../../backend/src/agents/workers/outbox_relay/logic.py
- id: agents-audit
  title: backend/src/agents/domain/audit.py
  resource: ../../../backend/src/agents/domain/audit.py
- id: agents-audit-records
  title: backend/src/agents/domain/audit_records.py
  resource: ../../../backend/src/agents/domain/audit_records.py
- id: agents-registry-routes
  title: backend/src/agents/api/routes/registry.py
  resource: ../../../backend/src/agents/api/routes/registry.py
- id: agents-mcp-routes
  title: backend/src/agents/api/routes/mcp_servers.py
  resource: ../../../backend/src/agents/api/routes/mcp_servers.py
- id: agents-ingest-effects
  title: backend/src/agents/domain/ingest_effects.py
  resource: ../../../backend/src/agents/domain/ingest_effects.py
- id: agents-stack-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: events-contracts
  title: contracts/events
  resource: ../../../contracts/events
---

# Agents events

## Overview

The agents service publishes its events with the source `media-lake.agents`. Every event
follows one shape: a PascalCase past-tense detail type, and snake_case detail fields with
`tenant_id` (`SYSTEM` for a platform change), `event_id`, `correlation_id`, `performed_by`,
`schema_version` and `occurred_at`. The real actor and the acting service are recorded
separately, and the service never overwrites `performed_by`. Where an event has a schema, the
schema in `contracts/events/` is the contract.

## Delivery

A state change and its event are written to the agents table in one transaction, the event as
an outbox row. The table stream delivers each outbox insert to the stream dispatcher, which
sends it to the relay queue. The relay publishes it to the deployment event bus and stamps
`publishedAt` on the row. Delivery is at least once, and a consumer drops a duplicate by
`event_id`. See [workers](workers.md).

Event identifiers that are derived from what the event is about, such as the audit record of a
state row, make a rewrite land on the same outbox key. The stream reports that as a `MODIFY`,
which the dispatcher never relays, so the event publishes once.

## Published events

| Detail type | Emitted when | Schema |
|---|---|---|
| `AgentCreated` | An agent is created. | `contracts/events/agent-created.schema.json` |
| `AgentDeleted` | An agent is retired. | `contracts/events/agent-deleted.schema.json` |
| `AgentVersionPublished` | An agent version is published. | `contracts/events/agent-version-published.schema.json` |
| `AgentDeploymentChanged` | An operator adds or changes a deployment, or the health worker changes its health. One event per kind of change. | `contracts/events/agent-deployment-changed.schema.json` |
| `SkillCreated` | A skill is created. | `contracts/events/skill-created.schema.json` |
| `SkillVersionPublished` | A skill version is published. | `contracts/events/skill-version-published.schema.json` |
| `SkillDeleted` | A skill is retired. | `contracts/events/skill-deleted.schema.json` |
| `ModelProfileChanged` | An operator adds, changes or retires a model profile. Tenant `SYSTEM`. | `contracts/events/model-profile-changed.schema.json` |
| `TenantAgentPolicyUpdated` | A tenant saves its agent policy. The detail names the changed fields. | `contracts/events/tenant-agent-policy-updated.schema.json` |
| `McpServerRegistered` | An MCP server is registered. | `contracts/events/mcp-server-registered.schema.json` |
| `McpServerApproved` | A server is approved or rejected. | `contracts/events/mcp-server-approved.schema.json` |
| `McpServerSuspended` | A server is suspended. | `contracts/events/mcp-server-suspended.schema.json` |
| `McpServerRetired` | A server is retired. | `contracts/events/mcp-server-retired.schema.json` |
| `ToolQuarantined` | A re-sync finds a tool whose digest changed. | `contracts/events/tool-quarantined.schema.json` |
| `AgentTaskCompleted` | A task run ends. The event identifier is derived from the run. | `contracts/events/agent-task-completed.schema.json` |
| `AgentAuditRecorded` | Every piece of agent work that the audit derives from a row the service writes. | `contracts/events/agent-audit-recorded.schema.json` |
| `TenantDataErased` | The tenant's agents data is erased, with `domain` set to `agents`. | `contracts/events/tenant-data-erased.schema.json` |

### The audit record

`AgentAuditRecorded` is the one envelope of the unsampled audit trail. Its `audit_type` is one
of `run_started`, `run_start_refused`, `run_ended`, `delegation_started`, `delegation_ended`,
`model_invoked`, `tool_discovered`, `tool_called`, `skill_resolved`, `skill_activated`,
`policy_decided`, `approval_requested`, `approval_decided`, `interrupt_opened`,
`interrupt_resolved`, `action_started`, `action_ended`, `data_changed`, `registry_changed`,
`oauth_attempt_started`, `oauth_attempt_completed`, `oauth_connection_revoked` and
`run_content_read`. A record carries identifiers, codes and references, never content, tokens
or secrets, and large detail goes by reference. The repository adds each record to the same
transaction as the row that implies it. A registry change also becomes a `registry_changed`
record, except for the events that are audited directly.

## Consumed events

| Detail type | Source | Consumer in this service |
|---|---|---|
| `PromptVersionPublished`, `PromptVersionDeprecated`, `PromptArchived`, `PromptRestored` | `media-lake.prompts` | The prompt projection worker, through a buffered subscription. |
| `TenantDeletionRequested` | `media-lake.tenants` | The tenant deprovision worker, through a buffered subscription. |
| `AgentTaskCompleted` | `media-lake.agents` | The task callback worker. |
| `AgentCreated`, `AgentUpdated`, `AgentDeleted` | `media-lake.agents` | The sync worker. |

## Events with no emitter

These detail types have a contract, and other services consume them, but no code in the agents
service publishes them:

- `AgentInterruptOpened`, which the notifications bridge consumes. The service records an
  interrupt as an `AgentAuditRecorded` record of type `interrupt_opened`. The notifier that
  the interrupt service calls on opening does nothing.
- `AgentInterruptResolved`.
- `AgentHumanReviewNeeded`, which the reviews service consumes.
- `AgentUpdated`, which the sync worker's rule listens for.

## Consumers elsewhere

| Event | Consumer |
|---|---|
| `AgentDeleted`, `SkillDeleted` | The templates lineage table. |
| `AgentTaskCompleted` | The agents task callback worker. |
| `AgentAuditRecorded` | The audit service, which drops events with no `tenant_id`. |
| `AgentInterruptOpened` | The notifications bridge, which turns it into notification requests for the approvers. |
| `AgentHumanReviewNeeded` | The reviews service. |

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Workers](workers.md)
