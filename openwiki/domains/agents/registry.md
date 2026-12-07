---
type: Domain Topic
title: Agent registry, deployments and model profiles
description: How agents, immutable versions, deployments, runtime profiles and model profiles are stored and managed, and how the router picks a deployment.
status: draft
owners:
- media-platform
sources:
- id: agents-registry-domain
  title: backend/src/agents/domain/agents_registry.py
  resource: ../../../backend/src/agents/domain/agents_registry.py
- id: agents-registry-routes
  title: backend/src/agents/api/routes/registry.py
  resource: ../../../backend/src/agents/api/routes/registry.py
- id: agents-deployment-routes
  title: backend/src/agents/api/routes/deployments.py
  resource: ../../../backend/src/agents/api/routes/deployments.py
- id: agents-router
  title: backend/src/agents/domain/router.py
  resource: ../../../backend/src/agents/domain/router.py
- id: agents-health
  title: backend/src/agents/domain/health.py
  resource: ../../../backend/src/agents/domain/health.py
- id: agents-models-registry
  title: backend/src/agents/domain/models_registry.py
  resource: ../../../backend/src/agents/domain/models_registry.py
- id: agents-prompt-projection
  title: backend/src/agents/domain/prompt_projection.py
  resource: ../../../backend/src/agents/domain/prompt_projection.py
- id: agents-chat-capabilities
  title: backend/src/agents/domain/chat_capabilities.py
  resource: ../../../backend/src/agents/domain/chat_capabilities.py
- id: agents-deployment-health-worker
  title: backend/src/agents/workers/deployment_health/handler.py
  resource: ../../../backend/src/agents/workers/deployment_health/handler.py
---

# Agent registry, deployments and model profiles

## Overview

The registry holds the definitions that a run pins at start: agents, their immutable versions,
the deployments that serve each version, and the model profiles a version may use. Skills and
tools have their own pages: [skills](skills.md) and [MCP servers](mcp-servers.md).

| Record | Meaning |
|---|---|
| Agent | A logical agent with a display name, capabilities, an owner, a status and a default version. |
| Agent version | An immutable published definition: instructions, skill references, tool identifiers, supported models, limits and optional schemas. |
| Deployment | One place where a version runs: a runtime profile, a qualifier, a Region, a weight and a health. Callers never see it. |
| Runtime profile | A runtime kind and its invocation adapter. CDK owns the profiles; the API lists them for operators. |
| Model profile | An operator-curated model that a chat can choose, with a provider model identifier and optional fallbacks. |

## Rules and behaviour

### Agents

An agent is owned by the platform or by a tenant. An agent owned by a team or a user is
refused with `422`. Creating, changing and retiring an agent need an exact permission, and a
parent permission does not imply a dotted one:

| Owner scope | Permission |
|---|---|
| `platform` | `platform.agents:manage` |
| `tenant` | `agents:manage` |

The service refuses every API caller on a system-managed agent, operators included. Only the
platform seeder changes one.

| Route | Behaviour |
|---|---|
| `POST /agents` | Creates a `draft` agent and emits `AgentCreated`. Requires `ownerScope` and `displayName`, and an `Idempotency-Key` of 8 to 128 characters. |
| `GET /agents` | Lists the tenant's agents and the platform's, ordered by lower-cased display name. |
| `PATCH /agents/{agentId}` | Changes `displayName` (1 to 120 characters), `capabilities` and `status`. Status may be set to `active` or `disabled` only. An agent without a default version cannot be `active`. A retired agent cannot change. |
| `DELETE /agents/{agentId}` | Retires the agent and emits `AgentDeleted`. A repeat on a retired agent answers `204`. |
| `PUT /agents/{agentId}/default-version` | Makes a published version the default, sets the agent `active` and rewrites the read-only `modelSummary`. |

### Versions

`POST /agents/{agentId}/versions` publishes an immutable version. It needs `instructions` and
an `Idempotency-Key`. The service numbers a version by the count of existing versions plus 1,
computes a content digest, and emits `AgentVersionPublished`. The service checks, in order:

| Check | Rule |
|---|---|
| Limits | `limits.max_invocations`, `limits.max_duration_seconds` and `limits.max_delegation_depth` are all required. |
| Supported models | Either the rule `{rule: "all-active-chat-profiles"}`, or a non-empty list of model profile identifiers that exist and are not retired. |
| Default model | `defaultModelProfileId` is required and, when the list is explicit, is in it. |
| Skill references | Each `{skill_id, version}` names a published skill version that is entitled to the agent's owner. |
| Direct tools | Each identifier names a known tool. |
| Release notes | At most 2,000 characters. |
| Prompt references | Each referenced prompt version is selectable in the prompt projection, and its content carries the recorded digest. The service copies the content into the version. A copy in the request body is ignored. |

A publish creates two deployments on the shared runtimes: `jwt` with `agui` for chat runs, and
`iam` with `http` for task, child and external runs. Both use the qualifier `live`, weight
100, the deployment Region, health `unknown` and origin `published`. The agent's version list is
sorted newest first, with semantic-version labels ordered by their numeric parts.

### Capabilities

A capability is a string in an agent's `capabilities` list. An agent offers a capability while
it is `active` and has a default version. Resolution picks one agent: a tenant-owned agent
before a platform agent, then the agent whose default version was published first. A
capability matches exactly, so `tag` does not match `tag.faces`. A capability that no agent
offers answers `422`.

### Deployments

Only operators with `platform.agents:manage` list, add and change deployments, and list runtime
profiles. Everyone else answers `403`. The responses never carry a runtime reference or role.

| Route | Behaviour |
|---|---|
| `GET /agents/{agentId}/deployments` | Lists the deployments of the agent. |
| `POST /agents/{agentId}/deployments` | Adds a deployment with origin `operator` on a runtime profile that CDK owns. `version`, `runtimeProfileId`, an optional `qualifier` (one of the profile's qualifiers, never `DEFAULT`), `weight` (an integer from 0 to 100, default 100), `region` and `tenantRouting`. |
| `PATCH /agents/{agentId}/deployments/{deploymentId}` | Changes `weight`, `tenantRouting`, `region` or `status` (`active`, `draining` or `retired`). A retired deployment is final. |
| `GET /agents/runtime-profiles` | Lists the profiles with kind, framework, inbound, protocol, readiness and features. |

Each change emits one `AgentDeploymentChanged` event per kind of change: `weight-changed`,
`routing-changed`, `status-changed`, `retired` or `health-changed`, in the same transaction as
the deployment row. A change that alters nothing emits nothing.

The registry records the deployment Region on every deployment. The router serves only
deployments in its own Region.

### Router

The router picks a deployment for a pinned version and a run kind.

| Run kind | Inbound | Protocol |
|---|---|---|
| `chat` | `jwt` | `agui` |
| `task`, `child`, `external` | `iam` | `http` |

A candidate is an active deployment of the version with the right wire, with a weight above 0,
in a served Region, and either with no tenant routing or routing that includes the tenant. The
router takes the healthiest tier that has a candidate, in the order `healthy`, `degraded`,
`unknown`, and never uses an `unhealthy` deployment. Inside the tier it picks at random in
proportion to weight, so a deployment at weight 5 beside one at 95 gets about 5 percent of new
runs. The framework is never an input. With no candidate, the start answers
`503 NO_HEALTHY_DEPLOYMENT`.

### Deployment health

The deployment health worker runs every 5 minutes. It reads each runtime profile's readiness
from AgentCore (the runtime status `READY`), lists the deployments that are not retired, and
reads each one's recent run-start observations.

| Health | Condition |
|---|---|
| `unknown` | The runtime profile was never checked. |
| `unhealthy` | The runtime is not ready, or the last 5 run starts all failed. |
| `degraded` | More than 20 percent of the run starts in the last 15 minutes failed. |
| `healthy` | Otherwise. |

The worker writes only the deployments whose health changed, with an `AgentDeploymentChanged`
event `health-changed`. It publishes the `UnhealthyDeployments` metric each cycle, which feeds
the `unhealthy-deployments` alarm. The worker also drives the validation and probing of MCP
servers (see [MCP servers](mcp-servers.md)).

### Model profiles

Operators with `platform.agents:manage` create, change and retire model profiles. Everyone with
`agents:read` lists and reads them.

| Route | Behaviour |
|---|---|
| `GET /agents/models`, `GET /agents/models/{id}` | List and read. Operators also see `restrictedTenantCount`, the number of tenants that leave the profile out of their allowed list, never which ones. |
| `POST /agents/models` | Needs `displayName` and `providerModelId`. The provider model identifier is not checked against any catalogue. |
| `PATCH /agents/models/{id}` | Changes a profile. `providerModelId` is fixed. |
| `DELETE /agents/models/{id}` | Retires a profile. A retired profile is never offered or accepted again. |

Every change emits `ModelProfileChanged` with the tenant `SYSTEM`. A profile carries a
display name of at most 120 characters, the provider model identifier, fallback provider model
identifiers, modalities, a `chat` flag and a status.

### Prompt projection

The agents service keeps a projection of the prompts domain, so a publish never reads the
prompts domain on the request path. The prompt projection worker consumes the events
`PromptVersionPublished`, `PromptVersionDeprecated`, `PromptArchived` and `PromptRestored` from
the source `media-lake.prompts`. A published version becomes selectable, a deprecated version is
not selectable, an archived prompt hides every version, and a restore shows them again.
Each event applies once per event identifier.

### Chat capabilities

`GET /agents/{agentId}/chat-capabilities` returns the resolved chat actions and mentions for an
agent. The platform default is merged with the agent's overlay, with the overlay winning per
entry type. An action whose required scopes exceed the prohibited-scope ceiling can never be
enabled. A mention is enabled only when the schema service lists its type as routable. A
mutation-plane action never applies automatically. The overlay is read from the agent record's `chat_capabilities` block, and a malformed block falls back to the platform default. No agents route writes the block.

## Interfaces

| Route | Permission |
|---|---|
| `GET /agents`, `GET /agents/{agentId}`, versions and `chat-capabilities` reads | `agents:read` |
| `POST /agents` | `agents:create` |
| `PATCH /agents/{agentId}`, `POST /agents/{agentId}/versions`, `PUT /agents/{agentId}/default-version` | `agents:edit` |
| `DELETE /agents/{agentId}` | `agents:delete` |
| Deployment writes | `platform.agents:manage` |
| Model profile writes | `platform.agents:manage` |

The handler then applies the owner check described above.

## Errors

| Code | Status | Raised when |
|---|---|---|
| `UNPROCESSABLE_ENTITY` | 422 | A body fails validation. The `details.field` names the field. |
| `FORBIDDEN` | 403 | The caller fails the owner check, or the agent is system managed. |
| `NOT_FOUND` | 404 | The agent, version or deployment does not exist. |
| `VALIDATION_ERROR` | 400 | The `Idempotency-Key` is missing or has a length outside 8 to 128. |
| `IDEMPOTENCY_MISMATCH` | 409 | The same key arrives with a different body. |
| `SERVICE_UNAVAILABLE` | 503 | The first request with the same key is still running. |

## Limits

| Limit | Value |
|---|---|
| Display name | 120 characters |
| Release notes | 2,000 characters |
| Deployment weight | 0 to 100 |
| Idempotency key | 8 to 128 characters |

## Related

- [Runs](runs.md)
- [Skills](skills.md)
- [Policy](policy.md)
- [Workers](workers.md)
- [Prompts](../prompts/overview.md)
