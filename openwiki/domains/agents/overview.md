---
type: Domain Overview
id: domain-agents
title: Agents
description: The Agents service holds the registries and the run records of Media Lake's agents, and gates, bounds and records what an agent runtime does.
status: draft
owners:
- media-platform
resource_refs:
- stack:AgentsServiceStack
- domain-layer:domain-agents
sources:
- id: backend-src-agents
  title: backend/src/agents
  resource: ../../../backend/src/agents
- id: agents-stack
  title: infra/stacks/agents_service_stack.py
  resource: ../../../infra/stacks/agents_service_stack.py
- id: agents-service-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: interface-agent
  title: extensions/agents/interface-agent
  resource: ../../../extensions/agents/interface-agent
---

# Agents

## Purpose

The Agents service is the system of record for the agents of Media Lake. It stores which agents
exist and what each version of an agent may do, which skills, tools, MCP servers and models they
may use, and every run that an agent makes. It does not run a model itself. A runtime on AgentCore
does that, fetches its context from the service and reports its progress back in ordered batches.
The service pins what a run may use, checks every tool call, pauses a run for a person when the
policy asks for it, and records usage and cost.

## Responsibilities

The service owns:

- agents, their immutable versions, their deployments and the runtime profiles (see [registry](registry.md));
- skills and their versions (see [skills](skills.md));
- MCP servers, their tools, their credentials and each user's own connections (see [MCP servers](mcp-servers.md));
- model profiles, the tenant agent policy, entitlement restrictions and assignments (see [policy](policy.md));
- chat sessions, their canonical history, model choice and memory (see [sessions](sessions.md));
- runs of four kinds, their ingest, deadlines and end (see [runs](runs.md));
- interrupts, actions and approvals (see [approvals](approvals.md));
- delegation of work to child runs (see [delegations](delegations.md));
- the gateway interceptor, tool results for MCP clients and external runs (see [gateway](gateway.md));
- cost facts, invocation reads and the tiering of both (see [cost](cost.md));
- the outbox, the audit trail and the workers (see [workers](workers.md));
- the interface agent runtime (see [interface agent](interface-agent.md)).

It does not own:

| Concern | Owner |
|---|---|
| Model invocation, model pricing and model jobs | [Models](../models/overview.md) |
| Prompt content that agent versions copy | [Prompts](../prompts/overview.md) |
| The pipeline that starts a task run, and its nodes | [Pipelines](../pipelines/overview.md) |
| The teams that approvals and restrictions name | [Teams](../teams/overview.md) |
| Notifications to approvers | [Notifications](../notifications/overview.md) |
| The audit trail that receives the audit records | [Audit](../audit/overview.md) |
| Reviews that an agent asks for | [Reviews](../reviews/overview.md) |
| Tenant lifecycle, which triggers erasure | [Tenants](../tenants/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Agent | A logical agent with an owner, capabilities and a default version. |
| Agent version | An immutable published definition of an agent. |
| Deployment | One place where a version runs, on a runtime profile. |
| Capability | A string that an agent offers, which callers use instead of an agent identifier. |
| Skill | A named body of instructions with immutable versions, loaded on demand. |
| MCP server | An external tool server, registered as a gateway target. |
| Effective tools | The tools that every entitlement, assignment, deny and switch leaves for one run. |
| Session | One chat between one user and one agent. |
| Run | One unit of agent execution: `chat`, `task`, `child` or `external`. |
| Registry snapshot | The versions, models and tools that a run pinned at start. |
| Ingest batch | An ordered set of events, messages and usage that a runtime reports. |
| Interrupt | A pause of a run for approval, input or authorization. |
| Action | One side effect of a run, with its approval and one outcome. |
| Delegation grant | The narrowed rights of a child run, and its answer. |
| Cost fact | One model call's usage, priced from the models service rates. |
| Outbox row | An event that is written in the same transaction as its state change. |

## Architecture

```mermaid
flowchart LR
    users[Users and chat] --> api[Agents API]
    nodes[Pipeline agent-task node] --> api
    rt[AgentCore runtimes] -- context and ingest --> api
    rt --> gw[AgentCore Gateway]
    gw --> intc[Interceptor]
    intc --> mlapi[Media Lake API]
    gw --> mcp[MCP servers]
    api --> table[(Agents table)]
    api --> store[(Run store)]
    table --> workers[Workers]
    workers --> bus{{Event bus}}
    workers --> cold[(Cold tiers)]
    bus --> others[Audit, notifications, reviews, templates]
```

The diagram shows the callers of the API, the table and run store that hold every record, the
gateway through which every tool call passes, and the workers that publish events and move
records to the cold tiers.

One Lambda function serves `/agents`. Workers react to the table stream, to queues, to
schedules and to events (see [architecture](architecture.md)).

## Data model

The service keeps its records in one DynamoDB table. Each key starts with the tenant, or with
`TENANT#platform` for a platform record. A run row is the base of a run's partition, and its
events, snapshot, interrupts, actions and delegations sit in the same partition. A sparse index
on the run identifier lets the custom authorizer find a run without knowing the tenant.

```mermaid
erDiagram
    AGENT ||--o{ AGENT_VERSION : publishes
    AGENT_VERSION ||--o{ DEPLOYMENT : "runs on"
    AGENT ||--o{ ASSIGNMENT : has
    SESSION ||--o{ MESSAGE : holds
    SESSION ||--o{ RUN : starts
    RUN ||--|| REGISTRY_SNAPSHOT : pins
    RUN ||--o{ RUN_EVENT : records
    RUN ||--o{ INTERRUPT : opens
    RUN ||--o{ ACTION : performs
    ACTION ||--o| APPROVAL_REQUEST : needs
    RUN ||--o{ DELEGATION_GRANT : delegates
    RUN ||--o{ COST_FACT : incurs
    MCP_SERVER ||--o{ TOOL : offers
    SKILL ||--o{ SKILL_VERSION : publishes
    AGENT {
        string agent_id
        string owner_scope
        string status
        string default_version
    }
    RUN {
        string run_id
        string kind
        string status
        string root_run_id
        string expires_at
    }
    INTERRUPT {
        string interrupt_id
        string kind
        string status
        string expires_at
    }
    ACTION {
        string action_id
        string effect_class
        string status
        string approval_status
    }
    COST_FACT {
        string fact_id
        string provider_model_id
        string price_status
        number ttl
    }
```

The diagram shows the main records and how they relate: an agent has versions that run on
deployments, a session starts runs, and a run pins a snapshot and records events, interrupts,
actions, delegations and cost facts.

| Record | Key (partition, sort) |
|---|---|
| Run | `TENANT#{tenantId}#RUN#{runId}`, `META` |
| Run event | The run partition, `EVENT#{sequence}` |
| Registry snapshot | The run partition, `SNAPSHOT#{snapshotId}` |
| Child pointer | The run partition, `CHILD#{runId}` |
| Interrupt, action | The run partition, one sort key per record |
| Delegation grant | The parent run's partition, `DELEGATION#{delegationId}` |
| Cost fact | `COSTFACT#{factId}` |
| Registry rows | `TENANT#{tenantId}#REG#{registry}`, or the platform tenant for platform rows |
| Outbox row | `TENANT#{tenantId}`, `OUTBOX#{eventId}` |
| Due pointer | `FABRIC#DUE#{kind}`, the due time with the tenant and item |
| Erased marker | `TENANT#{tenantId}`, `ERASED#agents` |
| Run tombstone | The run partition |

The run lists use two overloaded index entries per run: one per tenant and actor, and one per
tenant, both sorted by start time and run identifier. Interrupts and actions carry an index
entry by their own identifier, so a read by identifier needs no run. Sessions and registry rows
carry a tenant-wide index entry, so the tenant eraser lists a tenant's rows without a scan.
Large content lives in the run store, the `agent-runs/{tenantId}/{runId}/` prefix of the shared runtime-data bucket.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/agents` | [API](api.md) |
| Run, interrupt and approval routes | [Runs](runs.md) and [approvals](approvals.md) |
| Registry, skill, server and policy routes | [Registry](registry.md), [skills](skills.md), [MCP servers](mcp-servers.md) and [policy](policy.md) |
| Runtime contract: context fetch and ingest | [Runs](runs.md); `contracts/agent-runtime/` |
| Message parts rendered by the chat | `contracts/agent-message-parts/` |
| Gateway and MCP | [Gateway](gateway.md) |
| Events | [Events](events.md) |
| Error codes | The error tables of each topic page, and `backend/src/agents/domain/errors.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The permissions of the service are `agents:read`, `agents:invoke`, `agents:create`,
`agents:edit`, `agents:delete`, `agents:deploy` and `agents:manage`. The operator permission is
`platform.agents:manage`. Skills use `skills:create`, `skills:edit` and `skills:delete`, and
MCP servers use `agents.servers:create`, `agents.servers:edit` and `agents.servers:delete`.
Reading another user's run content needs `agents:read_run_content`. The service capabilities
`agents.runs:write` and `agents.tasks:create` belong only to the run-contract service and the
agent-task node.

Error codes of the agent vocabulary include `MODEL_NOT_ALLOWED`, `RUN_NOT_OPEN`,
`SELECTION_CONFLICT`, `POLICY_CONFLICT`, `APPROVAL_REQUIRED`, `APPROVAL_REJECTED`,
`APPROVAL_EXPIRED`, `INTERRUPT_NOT_OPEN`, `NOT_APPROVER`, `AUTHORIZATION_REQUIRED`,
`TOOL_QUARANTINED`, `POLICY_DENIED`, `DELEGATION_DENIED`, `LIMIT_EXCEEDED`, `SEQUENCE_GAP`,
`IDEMPOTENCY_MISMATCH`, `ACTOR_MISMATCH`, `METHOD_NOT_ALLOWED` and `NO_HEALTHY_DEPLOYMENT`. They
mirror `contracts/agent-fabric/vocabulary.schema.json`. The service also returns the shared
codes `VALIDATION_ERROR`, `FORBIDDEN`, `NOT_FOUND`, `CONFLICT`, `PAYLOAD_TOO_LARGE`,
`UNPROCESSABLE_ENTITY`, `RATE_LIMITED` and `SERVICE_UNAVAILABLE`.

Every POST that creates a record takes an `Idempotency-Key` of 8 to 128 characters. A repeat
with the same body answers the stored result. A repeat with another body answers
`409 IDEMPOTENCY_MISMATCH`. A repeat while the first request runs answers a retryable `503`. A
refused request releases the key.

## Configuration

The `agents` block of the deployment configuration holds the model, the retention and the
tracing settings, and two required `AgentConfig` blocks, `metadata_extraction` and `analysis`. `cost_retention` sets the hot window of cost facts, and
`api.caller_proof_required` sets which services must prove their role. See
[deployment](deployment.md).

Tenant behaviour is configured at runtime in the agent policy (see [policy](policy.md)).

## Dependencies

| Calls | For |
|---|---|
| AgentCore Runtime, Gateway, Memory and Identity | Running agents, tool access, memory and OAuth tokens. |
| DynamoDB, S3, OpenSearch, Athena and S3 Tables | Records, run content, search and the cold tiers. |
| EventBridge, SQS, Lambda | Events, queues and workers. |
| Secrets Manager | Credential secrets of MCP servers. |
| Step Functions | Answering a pipeline's task token. |
| The models service | Rates for pricing, and the model catalogue. |
| The teams service | The tenant's teams and their members. |
| The prompts service | Prompt content, copied at publish. |
| The schema service | The routable types for chat mentions. |

| Called by | For |
|---|---|
| The web application | Chat, runs, approvals, the registry pages and the usage page. |
| The AgentCore runtimes | Context fetch and ingest. |
| The pipeline agent-task node | Starting a task run. |
| The gateway interceptor | Reading runs and tool state for each call. |
| The custom authorizer | Finding a run by its identifier. |
| External MCP clients | Tools and agent runs through the external gateway. |

## Security and tenancy

- Every key starts with the tenant, and every read and write is scoped to the caller's tenant.
  A record in another tenant answers `404`, like a record that does not exist.
- A chat belongs to its user. An action is decided only by a person who satisfies the approver
  rule. A request context from a gateway cannot decide an action.
- A run pins its tools, model and skills at start, and the interceptor authorizes every tool call
  against that pin and against the live state of the tool and its server.
- Service routes accept only the service named by `X-Source-Service`, and each service must prove
  its role with a caller proof (see [deployment](deployment.md)).
- An endpoint of an MCP server must be `https` with public addresses, checked again after name
  resolution. A secret value never reaches a log, a stored row or an answer.
- Records carry identifiers, codes and references, never content or credentials. The runtime
  redacts tokens and secrets before they reach a log or an ingest event.
- Another user's run content needs `agents:read_run_content` and writes an audit record.
- A run archiver drops the runs of an erased tenant.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Interrupt wait | 24 hours under a chat root, 72 hours under a task root | [Approvals](approvals.md) |
| Runtime start window | 120 seconds | [Runs](runs.md) |
| Delegation depth at the root | 3 | [Delegations](delegations.md) |
| Child deadline cap from the request | 840 seconds | [Delegations](delegations.md) |
| Effective tools pinned by one run | 128 | [Policy](policy.md) |
| Skills pinned by one run | 24 | [Runs](runs.md) |
| Open external runs per tenant | 20 | [Gateway](gateway.md) |
| Cost fact hot window | 7 days by default | [Cost](cost.md) |
| Unpriced fact retry window | 7 days | [Cost](cost.md) |
| Invocation page size | 50 by default, 200 at most | [Cost](cost.md) |
| High-cost run threshold | `5.00` by default | [Policy](policy.md) |

## Operations

- The service publishes metrics in the namespace `MediaLake/Agents`. The tenant dimension is
  confined to `RunCost`, `ToolCallsAllowed` and `ToolCallsDenied`. Examples are `UnhealthyDeployments`
  and `UnhealthyServers` from the health worker, and `RunContentWriteRefused` from the redactor.
- The stack builds alarms named `{prefix}-{env}-agents-<signal>` and a dashboard
  `{prefix}-{env}-agents-fabric`. Each queue has a dead-letter queue with a depth alarm.
- An alarm fires when the interface agent serves turns without its gateway tools, because the
  runtime stays healthy in that state.
- The health worker sets the health of deployments and servers every 5 minutes. A deployment that
  is `unhealthy` receives no new runs.
- The expiry job ends runs, actions and interrupts whose deadline passed.
- The run list, the events and the run documents are the first places to read when a run
  misbehaves. The run row keeps the terminal reason.
- `openwiki/runbooks/runbook-operations.md` describes the general operating procedures.

## Related

- [Architecture](architecture.md)
- [Events](events.md)
- [API](api.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Provenance](../../concepts/provenance.md)
