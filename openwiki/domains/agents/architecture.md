---
type: Domain Reference
title: Agents architecture
description: The components of the agents service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:AgentsServiceStack
- domain-layer:domain-agents
sources:
- id: agents-stack
  title: infra/stacks/agents_service_stack.py
  resource: ../../../infra/stacks/agents_service_stack.py
- id: agents-service-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
- id: agents-fabric-workers-construct
  title: infra/constructs/domain/agents_fabric_workers.py
  resource: ../../../infra/constructs/domain/agents_fabric_workers.py
- id: agents-langgraph-construct
  title: infra/constructs/domain/agents_langgraph_runtime.py
  resource: ../../../infra/constructs/domain/agents_langgraph_runtime.py
- id: agents-api-handler
  title: backend/src/agents/api/handler.py
  resource: ../../../backend/src/agents/api/handler.py
- id: agents-workers
  title: backend/src/agents/workers
  resource: ../../../backend/src/agents/workers
provenance:
  extracted:
  - '96 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '0 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: boto3_put_events.'
  - 'DynamoDB table_name values declared in the service stack: ColdTier.AGENT_INVOCATIONS_TABLE, ColdTier.COST_FACTS_TABLE, DynamoConst.AGENTS_TABLE, auth_table_name, self._agents_table.table_name.'
  - '19 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Agents service.
---

# Agents architecture

## Components

```mermaid
flowchart LR
    browser[Browser and chat] --> api[Agents API function]
    mcp[External MCP clients] --> xgw[External gateway]
    xgw --> intc[Gateway interceptor]
    rt[AgentCore runtimes] -->|context and ingest| api
    rt --> gw[Internal gateway]
    gw --> intc
    intc --> mlapi[Media Lake API]
    gw --> srv[MCP server targets]
    node[Pipeline agent-task node] --> api
    api --> table[(Agents table)]
    api --> runstore[(Run store)]
    table --> disp[Stream dispatcher]
    table --> idx[Index worker]
    disp --> relay[Outbox relay]
    disp --> arch[Archivers]
    relay --> bus{{Event bus}}
    bus --> cb[Task callback]
    cb --> sfn[Step Functions]
    sched[Schedules] --> expiry[Expiry, pricing, health workers]
    expiry --> table
```

The diagram shows the callers of the API, the single table that stores every record, the stream
dispatcher that fans table changes out to the queue consumers, and the event bus that returns a
task's answer to its pipeline.

## Runtimes

| Runtime | Inbound | Used for |
|---|---|---|
| Interface agent | `jwt` with `agui` | Chat runs. See [interface agent](interface-agent.md). |
| Workflow runtime | `iam` with `http` | Task, child and external runs. |
| LangGraph specialist | `iam` with `http` | Task, child and external runs, on a second framework. It holds no gateway and calls no tools. |

The runtimes are shared. A published agent version gets a deployment on a shared runtime
through a runtime profile (see [registry](registry.md)). The LangGraph runtime is a nested stack,
because the agents stack is close to CloudFormation's resource limit.

## Workers and triggers

| Worker | Trigger |
|---|---|
| `stream_dispatcher` | Agents table stream, with a filter for outbox inserts, time-to-live removals and run-row writes |
| `index_agents` | Agents table stream, second reader |
| `outbox_relay` | Outbox relay queue |
| `cost_fact_archiver` | Cost-fact queue |
| `run_archiver` | Run-archiver queue |
| `invocations_projector`, `invocations_indexer` | Their own queues |
| `invocations_archiver` | The projector's buffer queue |
| `resume_worker` | Resume queue |
| `delegation_worker` | Delegation queue |
| `expiry_job` | Schedule, every minute |
| `pricing_worker` | Schedule, every hour |
| `deployment_health` | Schedule, every 5 minutes, and a direct invoke from the MCP server routes |
| `task_callback` | Event rule on `AgentTaskCompleted` |
| `sync_to_agentcore` | Event rule on `AgentCreated`, `AgentUpdated` and `AgentDeleted` |
| `prompt_projection` | Buffered subscription to the prompts events |
| `tenant_deprovision` | Buffered subscription to `TenantDeletionRequested`, and the final-pass queue |
| `gateway_interceptor` | Both gateways |
| Platform seeder | A CloudFormation custom resource at deploy time |

See [workers](workers.md) for what each does.

## Stores

| Store | Holds |
|---|---|
| Agents table (`GSI1`, `GSI2`, sparse `GSI3`, time-to-live attribute `ttl`, stream with both images) | Agents, versions, deployments, skills, tools, servers, policy, runs, run events, sessions, messages, interrupts, actions, approvals, cost facts, delegations, outbox rows, idempotency records, due pointers and health observations |
| Run store bucket | Run content under `runs/{tenantId}/{runId}/` |
| Agents search index | Agent rows and the invocation facts of the recent tier |
| Invocations cold export, cost cold namespace | The durable record of invocations and of cost facts |
| AgentCore Memory | Short-term events and long-term records of chats |
| AgentCore Identity token vault, Secrets Manager | OAuth tokens, and credential secrets of MCP servers |

## Related

- [Overview](overview.md)
- [Deployment](deployment.md)
- [Events](events.md)

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (96 routes, verified from decorators)

- **GET** (47): `/agents`, `/agents/<agent_id>`, `/agents/<agent_id>/chat-capabilities`, `/agents/<agent_id>/cost`, `/agents/<agent_id>/deployments`, `/agents/<agent_id>/invocations`, `/agents/<agent_id>/versions`, `/agents/<agent_id>/versions/<version>`, `/agents/actions`, `/agents/actions/<action_id>`, `/agents/assignments`, `/agents/connections`, `/agents/connections/<connection_id>`, `/agents/cost`, `/agents/delegations/<delegation_id>`, `/agents/interface-agent/overlay`, `/agents/interrupts/<interrupt_id>`, `/agents/invocations/<invocation_id>`, `/agents/invocations/recent`, `/agents/mcp-servers`, `/agents/mcp-servers/<server_id>`, `/agents/mcp-servers/<server_id>/activity`, `/agents/model-defaults`, `/agents/models`, `/agents/models/<model_profile_id>`, `/agents/oauth/attempts/<attempt_id>`, `/agents/policy`, `/agents/policy/restrictions`, `/agents/runs`, `/agents/runs/<run_id>`, `/agents/runs/<run_id>/children`, `/agents/runs/<run_id>/events`, `/agents/runs/<run_id>/interrupts`, `/agents/runs/<run_id>/steps/<step_id>/documents`, `/agents/runtime-profiles`, `/agents/sessions`, `/agents/sessions/<session_id>`, `/agents/sessions/<session_id>/messages`, `/agents/sessions/<session_id>/options`, `/agents/sessions/<session_id>/tool-selection`, `/agents/skills`, `/agents/skills/<skill_id>`, `/agents/skills/<skill_id>/versions`, `/agents/skills/<skill_id>/versions/<version>/skill-md`, `/agents/tools`, `/agents/tools/<tool_id>`, `/agents/ui-actions`
- **POST** (29): `/agents`, `/agents/<agent_id>/deployments`, `/agents/<agent_id>/versions`, `/agents/actions/<action_id>/decision`, `/agents/assignments`, `/agents/connections`, `/agents/connections/<connection_id>/reconnect`, `/agents/delegations`, `/agents/interface-agent/overlay`, `/agents/mcp-servers`, `/agents/mcp-servers/<server_id>/approve`, `/agents/mcp-servers/<server_id>/authorize`, `/agents/mcp-servers/<server_id>/resume`, `/agents/mcp-servers/<server_id>/suspend`, `/agents/mcp-servers/<server_id>/sync`, `/agents/models`, `/agents/oauth/complete`, `/agents/runs`, `/agents/runs/<run_id>/cancel`, `/agents/runs/<run_id>/client-timings`, `/agents/runs/<run_id>/context`, `/agents/runs/<run_id>/events`, `/agents/runs/<run_id>/input`, `/agents/sessions`, `/agents/skills`, `/agents/skills/<skill_id>/versions`, `/agents/skills/update-availability`, `/agents/tasks`, `/agents/tools/<tool_id>/approve`
- **PUT** (5): `/agents/<agent_id>/default-version`, `/agents/policy`, `/agents/policy/restrictions`, `/agents/sessions/<session_id>/model`, `/agents/sessions/<session_id>/tool-selection`
- **PATCH** (7): `/agents/<agent_id>`, `/agents/<agent_id>/deployments/<deployment_id>`, `/agents/mcp-servers/<server_id>`, `/agents/models/<model_profile_id>`, `/agents/sessions/<session_id>`, `/agents/skills/<skill_id>`, `/agents/tools/<tool_id>`
- **DELETE** (8): `/agents/<agent_id>`, `/agents/assignments/<assignment_id>`, `/agents/connections/<connection_id>`, `/agents/mcp-servers/<server_id>`, `/agents/model-defaults/<agent_id>`, `/agents/models/<model_profile_id>`, `/agents/sessions/<session_id>`, `/agents/skills/<skill_id>`

## Events

No `domain/events.py` class definitions in this package.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (boto3_put_events), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `agent-task-completed`, `prompt-archived`, `prompt-restored`, `prompt-version-deprecated`, `prompt-version-published`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (19)

`cost_fact_archiver`, `delegation_worker`, `deployment_health`, `expiry_job`, `gateway_interceptor`, `index_agents`, `invocations_archiver`, `invocations_indexer`, `invocations_projector`, `live_check_mcp`, `outbox_relay`, `pricing_worker`, `prompt_projection`, `resume_worker`, `run_archiver`, `stream_dispatcher`, `sync_to_agentcore`, `task_callback`, `tenant_deprovision`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (36)

`actions`, `agents_registry`, `audit`, `audit_records`, `chat_capabilities`, `chat_capabilities_seed`, `cost`, `delegation`, `effective_tools`, `errors`, `external_runs`, `health`, `ingest_effects`, `interceptor`, `interrupts`, `metrics`, `models`, `models_registry`, `oauth`, `policy`, `prompt_projection`, `reconciliation`, `redactor`, `router`, `run_facts`, `runs`, `sessions`, `skill_md`, `skill_provisioning`, `skills_registry`, `state_machines`, `target_auth`, `tool_selection`, `tools_registry`, `update_availability`, `versioning`

## DynamoDB tables (declared in service stack)

`ColdTier.AGENT_INVOCATIONS_TABLE`, `ColdTier.COST_FACTS_TABLE`, `DynamoConst.AGENTS_TABLE`, `auth_table_name`, `self._agents_table.table_name`

## shared_utilities imports (AST)

`(root)`, `access`, `api_helpers`, `archival`, `caller_proof`, `cold_store`, `cost`, `dynamo_utils`, `events`, `exceptions`, `health_route`, `http_client`, `invocation`, `invocation_cold`, `invocation_index`, `models`, `pagination`, `permissions`, `rates`, `request_context`, `runtime_registry`, `service_signing`, `tenant_keys`, `time_utils`, `update_availability`
<!-- generated:facts:end -->
