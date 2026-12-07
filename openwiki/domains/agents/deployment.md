---
type: Domain Topic
title: Agents deployment
description: How the agents service is deployed, with its configuration, the API Gateway resources and service routes, caller proof, Region handling, AgentCore permissions and Transaction Search.
status: draft
owners:
- media-platform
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
- id: agents-transaction-search-construct
  title: infra/constructs/domain/agents_transaction_search.py
  resource: ../../../infra/constructs/domain/agents_transaction_search.py
- id: agents-transaction-search-handler
  title: infra/custom_resources/transaction_search/handler.py
  resource: ../../../infra/custom_resources/transaction_search/handler.py
- id: agents-service-routes-guard
  title: backend/src/agents/api/service_routes_guard.py
  resource: ../../../backend/src/agents/api/service_routes_guard.py
- id: platform-seeder-manifest
  title: infra/custom_resources/platform_seeder/bundle/manifest.yaml
  resource: ../../../infra/custom_resources/platform_seeder/bundle/manifest.yaml
- id: deploy-config-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
---

# Agents deployment

## Overview

The agents stack deploys the API function, the agents table, the workers, three AgentCore
runtimes with their endpoints, the AgentCore memory, two gateways, an image build for the agent
container, and a platform seeder that writes the first records. This page describes the
settings that shape the deployment and the controls that the stack builds around them.

## Configuration

The `agents` block of the deployment configuration:

| Key | Default | Meaning |
|---|---|---|
| `metadata_extraction`, `analysis` | required | Two required `AgentConfig` blocks, each with a required `model_version`, an optional `confidence_threshold` (0 to 1) and an optional `timeout_seconds` (at least 1). The agents service does not read them. |
| `default_claude_model` | `sonnet-5.5` | The default Claude model by name. Other names are `sonnet-5`, `opus-5.5` and `haiku`. |
| `interface_agent_model_id` | unset | A Bedrock model identifier or inference profile for the interface agent. Unset means the bare identifier of `default_claude_model`. |
| `bedrock_geography` | unset | The inference-profile geography. Unset means it follows the deployment Region. `global` is a valid value. |
| `run_retention_days` | 90 | Days a run's content and records stay hot before the run archiver moves them. At most `session_retention_days`. |
| `session_retention_days` | 90 | Validated to 7 to 365 and to be at least `run_retention_days`. The only reader is the `SESSION_RETENTION_DAYS` environment variable, which no stack sets, so the value changes no deployed retention. |
| `record_run_content` | `true` | Whether prompts, tool arguments and results are recorded in the run store. Read at call time. |
| `runtime_tracing_enabled` | `true` | Whether the runtimes trace. When on, the deployment makes sure CloudWatch Transaction Search is enabled. |
| `live_check_fixtures_enabled` | `false` | Builds the development live-check fixtures. Only the local deployment file sets it. |
| `entity_view_model_alias` | empty | The models-service alias that the entity view wizard's AI generation uses. Empty means the wizard does not offer the AI path. |

`cost_retention.hot_days` sets the time to live of cost facts, 7 days by default (see
[cost](cost.md)). `api.caller_proof_required` is described below.

## Rules and behaviour

### The interface agent's model follows the Region

The stack passes `agents.interface_agent_model_id` when it is set, and otherwise the bare
identifier of `agents.default_claude_model`. It resolves the identifier for the stack Region
with the geography of `bedrock_geography`, and sets the result as `BEDROCK_MODEL_ID`. The same
bare model becomes `us.anthropic.claude-sonnet-5-5` in `us-west-2` and
`eu.anthropic.claude-sonnet-5-5` in `eu-west-1`. A prefixed identifier such as `eu.…` or
`global.…`, or an ARN, is a pin and is not changed. A model with no profile in the Region's
geography fails synthesis with a message that names `bedrock_geography: global` and
`default_claude_model` as the ways out.

### Seeded model profiles

The platform seeder manifest stores bare identifiers for the profiles `sonnet-5-5` (with
`sonnet-5` as its fallback), `sonnet-5`, `haiku-5-5` and `opus-5-5`. The bundle build resolves
each identifier for the stack Region. A profile or fallback with no profile in the Region is
left out, and the stack adds a `medialake:seed-model-dropped` warning for it. The default
profile of the interface agent and of the specialist runtime is the manifest profile of
`default_claude_model`'s model, `sonnet-5-5` by default. A choice other than `sonnet-5-5` seeds
the agent versions as `<version>+<profile id>`, because a version's content is digest-locked.
Losing the default profile fails synthesis. The seeder inserts only absent profiles.

The seeder also writes the tool catalogue, the platform skills and the published interface
agent, at the version in the manifest.

### Deployments follow the Region

The agent registry records the deployment Region on every deployment it writes, and the router
serves only deployments in its own Region (see [registry](registry.md)). The Bedrock grants of the
interface and specialist runtimes use the stack partition and keep the Region `*`, because a
published agent may name any profile.

### The API resources

The agents API is the resource `/agents` plus `/agents/{proxy+}`, built by the API function
construct. An explicit resource tree under `/agents` would take the variable-child slot and
break the upgrade of an environment that already has the proxy. Browser routes use the JWT
strategy and the rows of `route_permissions.py`. The test
`infra/tests/stacks/test_teams_agents_upgrade_logical_ids.py` fails when `/agents` gains another
child or the logical identifiers move. Body tracing is on for every agents route.

### Service routes

Three routes are served by the proxy and authorized by the custom authorizer's IAM strategy.

| Route | Caller (`X-Source-Service`) | Capability | Tenant | Lambda check |
|---|---|---|---|---|
| `POST /agents/runs/{runId}/context` and `POST /agents/runs/{runId}/events` | The two AgentCore runtimes, as `agents-run-contract` | `agents.runs:write` | The run's. The strategy finds the run through the sparse index `GSI3` and refuses a different `X-Tenant-ID`. It refuses this identity on any other route. A lookup miss answers `503`. | The run's tenant equals the authorizer's. The guard installs the `agents-runtime` context. |
| `POST /agents/tasks` | The agent-task node, as `pipeline-node` | `agents.tasks:create` | `X-Tenant-ID` | The body's `tenantId` equals the authorizer's tenant. The guard installs the `agent-task-node` context. |

No role needs `execute-api:Invoke` on a custom-authorized method, and the node's tenant does not
come from its role tag. The delegation routes use the gateway client strategy and `agents:invoke`.

### Caller proof

A service call is identified by its signed identity proof, and `X-Source-Service` only selects among
the ids the proven role is bound to. The run-contract transport of both runtimes and the agents API's teams client also
send `X-ML-Caller-Proof`, a presigned `sts:GetCallerIdentity` bound to this API by a signed
`x-ml-audience` header. The authorizer's IAM strategy runs the proof against STS. For
`agents-run-contract` the proven role must be the run's pinned runtime role. For `agents-api`
it must be the role in its parameter. Every other service must prove a role tagged
`MediaLakeServiceCaller`. A call with no valid proof is refused. The setting
`api.caller_proof_required` defaults to `["*"]`, and the authorizer reads the list as
`CALLER_PROOF_REQUIRED`.

### AgentCore permissions

The API function and the sync worker hold two AgentCore statements.

| Statement | Allows | On |
|---|---|---|
| `AgentCoreInstallReadInvoke` | `bedrock-agentcore:Get*`, `List*`, `Invoke*`, `Retrieve*` | This installation's `runtime/{prefix}_{env}_*`, `memory/{prefix}_{env}_*` and `gateway/{prefix}-{env}-*` |
| `AgentCoreListsWithoutResourceLevel` | `ListAgentRuntimes`, `ListAgentRuntimeEndpoints`, `ListAgentRuntimeVersions`, `ListGateways`, `ListMemories` | `*`, the only resource IAM accepts for them |

Writes have their own statements: the tool registry and OAuth grants, and the memory grants.
Nothing in the agents API may create, update or delete a runtime, a memory or a gateway.
Token-vault and workload-identity ARNs stay out of `Get*`, so the function never reads a stored
credential. The test `infra/tests/stacks/test_agents_agentcore_scope.py` holds this shape.

A third statement, `ToolRegistryTargetCredentialFetch`, allows `GetWorkloadAccessToken`,
`GetResourceApiKey` and `GetResourceOauth2Token` on the token vault, the installation's
credential providers and the interface gateway's workload identity, only with
`aws:ViaAWSService`. Creating or synchronizing a gateway target that uses a credential provider
makes AgentCore fetch that credential with the caller's identity.

### Transaction Search

Each traced AgentCore runtime gets an `AWS::Logs::Delivery` to an X-Ray delivery destination.
That delivery fails unless the account's X-Ray trace segment destination is `CloudWatchLogs`.
When `agents.runtime_tracing_enabled` is on, the stack builds a nested stack named
`TransactionSearch` that holds the custom resource `Custom::AgentsTransactionSearch` and its
handler. With tracing off, none of it is built.

| Aspect | Behaviour |
|---|---|
| Ordering | Each runtime's trace delivery and delivery destination depend on the custom resource, and synthesis fails if either child is missing. |
| Policy | The handler reads every account-level CloudWatch Logs resource policy. It adopts any policy whose Allow statement lets `xray.amazonaws.com` put log events to both `aws/spans` and `/aws/application-signals/data`. If `TransactionSearchXRayAccess` exists without that grant, it appends the statement and keeps the others. Otherwise it creates `TransactionSearchXRayAccess`, unless the account already has 10 account-level policies, the per-Region limit, in which case it fails and names the existing policies. |
| Destination | It adopts `CloudWatchLogs` (`ACTIVE` or `PENDING`) and otherwise calls `UpdateTraceSegmentDestination`. It never calls the indexing API, so an existing indexing percentage is kept. |
| Waiting | The framework polls a separate completion function every 30 seconds. It completes when the destination is `CloudWatchLogs` and `ACTIVE`. A destination that is still `PENDING` 25 minutes after the first call fails the resource, inside the framework's 30-minute limit. A destination switched away from `CloudWatchLogs`, or any other status, fails at once. |
| Races | A concurrent policy update re-reads and decides again, up to 3 attempts. A lost policy slot re-reads and adopts any policy that grants the write, or fails with the limit message. An invalid request or a throttle on the update re-reads the destination and adopts it, or retries. |
| Retention | The resource is `RETAIN`, and its delete makes no call. Destroying an environment leaves Transaction Search on for the rest of the account. |

The handler role holds `xray:Get/UpdateTraceSegmentDestination` and
`logs:DescribeResourcePolicies` and `logs:PutResourcePolicy` on `*`, because none of them takes a
resource ARN. It holds `logs:CreateLogGroup`, `CreateLogStream` and `PutRetentionPolicy` on the
two log groups in this account and Region only. Switching the destination also calls
`application-signals:StartDiscovery` as the caller, which creates a service-linked role and a
CloudTrail service-linked channel when the account has neither, so the role also holds
`application-signals:StartDiscovery`, `iam:CreateServiceLinkedRole` conditioned on the
`application-signals.cloudwatch.amazonaws.com` service, `iam:GetRole` on that role, and
`cloudtrail:CreateServiceLinkedChannel` on the Application Signals channel path.

## Interfaces

| Interface | Reference |
|---|---|
| Routes and permissions | [API](api.md) |
| Worker wiring | [Workers](workers.md) and [architecture](architecture.md) |

## Limits

| Limit | Value |
|---|---|
| Account-level CloudWatch Logs resource policies per Region | 10 |
| Transaction Search wait for `ACTIVE` | 25 minutes |
| Interface agent short-term memory retention | 90 days, the construct default; no configuration key feeds it |

## Related

- [Registry](registry.md)
- [Gateway](gateway.md)
- [Workers](workers.md)
