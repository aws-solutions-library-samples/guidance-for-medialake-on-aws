---
type: Domain Topic
title: MCP servers and tools
description: How MCP servers are registered, validated, approved, probed and retired, how their tools are scanned and classified, and how credentials are held.
status: draft
owners:
- media-platform
sources:
- id: agents-tools-registry
  title: backend/src/agents/domain/tools_registry.py
  resource: ../../../backend/src/agents/domain/tools_registry.py
- id: agents-mcp-routes
  title: backend/src/agents/api/routes/mcp_servers.py
  resource: ../../../backend/src/agents/api/routes/mcp_servers.py
- id: agents-server-health
  title: backend/src/agents/workers/deployment_health/servers.py
  resource: ../../../backend/src/agents/workers/deployment_health/servers.py
- id: agents-target-auth
  title: backend/src/agents/domain/target_auth.py
  resource: ../../../backend/src/agents/domain/target_auth.py
- id: agents-toolregistry-agentcore
  title: backend/src/agents/infra/toolregistry_agentcore.py
  resource: ../../../backend/src/agents/infra/toolregistry_agentcore.py
- id: agents-health
  title: backend/src/agents/domain/health.py
  resource: ../../../backend/src/agents/domain/health.py
- id: agents-live-check
  title: backend/src/agents/workers/live_check_mcp/handler.py
  resource: ../../../backend/src/agents/workers/live_check_mcp/handler.py
---

# MCP servers and tools

## Overview

An MCP server is an external tool server that agents may call. The service registers each
server as a target of the AgentCore Gateway, scans its tools, classifies each tool by its effect
and approval need, and lets the tenant approve the server before any run uses it. The server
types and credentials are managed here. Calls to the tools go through the gateway (see
[gateway](gateway.md)).

## Rules and behaviour

### Registration

`POST /agents/mcp-servers` registers a server and answers `202` with the server in `validating`.
It needs `agents.servers:create`, an `Idempotency-Key`, and these fields:

| Field | Rule |
|---|---|
| `ownerScope` | `platform`, `tenant`, `team` or `user`. A team server needs `teamId`, and any other scope forbids it. |
| `displayName` | 1 to 120 characters. |
| `endpoint` | An `https` URL whose resolved addresses are all public. A private or metadata address is refused. |
| `transport` | `streamable-http` only. A `command`, which would start a local process, is refused. |
| `credentialProfile` | `kind`: `none` (default), `api-key`, `m2m` or `user-delegated`. |

The owner check depends on the scope.

| Owner scope | Permission |
|---|---|
| `platform` | `platform.agents:manage` |
| `tenant` | `agents:manage` |
| `team` | The tenant allows team servers, and the caller has `agents:manage` or administers the team. |
| `user` | The tenant allows user servers. |

Storing an API key, an OAuth client secret or a machine credential needs `agents:manage` or
`platform.agents:manage`. A user may store only an API key on a personal server. A
`user-delegated` credential, where each user signs in, needs no extra permission. An API key
header cannot be one of `x-ml-run-id`, `x-ml-action-id`, `idempotency-key` and
`x-ml-idempotency-key`. The OAuth client fields apply only to `m2m` and `user-delegated`.

The server gets a fresh eight-character `serverKey`, claimed for the whole deployment, and the
gateway target name `s-{serverKey}`. The route writes the API key or client secret into a
Secrets Manager secret named for the credential profile, creates the credential provider that
reads it, discards the value and creates the gateway target. The value never reaches the
idempotency hash, a log, a stored row or an answer.

### Validation

The deployment health worker finishes validation (see [registry](registry.md)). The route also
starts a check at once with an asynchronous invoke. A `validating` server whose gateway target
is `READY` is scanned through the gateway. A target that failed fails the validation, and one
still being created waits. After 10 minutes in `validating`, the server ends `failed-validation`
with the reason `timeout`.

The scan checks the endpoint's addresses again after name resolution, the MCP protocol version
and, for a user-delegated server, the stored callback URL.

| Reason | Meaning |
|---|---|
| `authorization-pending` | A user-delegated target waits for its first sign-in. |
| `unreachable` | The scan failed. |
| `unsafe-address` | A resolved address is not public. |
| `invalid-endpoint` | The endpoint is not a valid `https` URL. |
| `unsupported-mcp-version` | The server's protocol version is not `2025-03-26`, `2025-06-18`, `2025-11-25` or `2026-07-28`. |
| `callback-url-missing` | A user-delegated profile has no callback URL. |

A scan that passes ends `available`, records the tool count and the risk tier, and applies the
approval default for the owner kind.

### Tool scan and classification

Each discovered tool becomes a tool row.

- The effect class comes from the MCP annotations. `readOnlyHint: true` is `read`. Otherwise a
  tool that does not say `destructiveHint: false` is `destructive`, the strictest reading, and
  one that does is `write`.
- The approval need is `policy`.
- A gateway name over 64 characters, or with characters outside letters, digits, `_` and `-`,
  gets an alias made of the target name, the cleaned source name and an eight-character digest.
  Two tools that map to the same model-facing name are reported as clashes, and the second is
  dropped.
- A digest of the name, description and schemas detects changes.
- The server's risk tier is `high` when any tool has an effect class stricter than `write`,
  such as `destructive`, `medium` when any tool is `write`, and `low` otherwise.

A re-sync keeps the stricter of the new and the existing classification. A tool whose digest
changed goes to `quarantined` with a new version, and the service emits `ToolQuarantined`. A
tool that is gone is `retired`. A quarantined tool is excluded from the effective set until a
person releases it.

`PATCH /agents/tools/{toolId}` makes a tool stricter, never looser: a looser effect class or
approval need answers `422`. `POST /agents/tools/{toolId}/approve` releases a quarantined tool,
and a tool that is not quarantined answers `409`. Both need `agents:manage`, or
`platform.agents:manage` for a platform server.

`GET /agents/tools` lists the tenant's and the platform's tools. The `status` filter defaults to
`active`, and `all` lists every row. `serverId` filters by server.

### Approval, suspension and retirement

The approval default of the owner kind decides the first approval state: `tenant-admin` leaves
a server `pending`, `none` approves it. A platform server stays `pending`. A tenant server is
approved at once unless the tenant's default for tenants is `tenant-admin`.

| Route | Needs | Behaviour |
|---|---|---|
| `POST /agents/mcp-servers/{serverId}/approve` | `agents:manage` | Takes `decision` of `approve` or `reject` for a pending server. A server that is not pending answers `409`. Emits `McpServerApproved`. |
| `POST /agents/mcp-servers/{serverId}/suspend` | `agents:manage` | Suspends an `available` server, with an optional reason of at most 500 characters. Emits `McpServerSuspended`. |
| `POST /agents/mcp-servers/{serverId}/resume` | `agents:manage` | Resumes a suspended server. A server whose re-sync failed while suspended resumes to `failed-validation`. |
| `POST /agents/mcp-servers/{serverId}/sync` | `agents:manage` | Re-scans through the target and answers `202`. |
| `PATCH /agents/mcp-servers/{serverId}` | `agents.servers:edit` | Renames a server, or rotates a secret. |
| `DELETE /agents/mcp-servers/{serverId}` | `agents.servers:delete` | Retires the server and its tools, removes its assignments, emits `McpServerRetired` and tears down the target, the credential provider and the secret, in that order. |

The approve, suspend, resume and sync routes need `platform.agents:manage` for a platform
server. A server that is still `validating` cannot be retired. A teardown that did not finish
is marked pending and retried by the health cycle.

### Health

The worker probes every `available` server with `tools/list`. One failed probe makes it
`degraded`, three failed probes in a row make it `unhealthy`, and a success makes it `healthy`
and resets the count. Only a change is written. The worker publishes the `UnhealthyServers`
metric. An `unhealthy` server is not part of any effective tool set.

### Activity

`GET /agents/mcp-servers/{serverId}/activity` lists a server's registry changes and recent tool
calls, newest first. Only whoever may manage the server reads it, and anyone else answers
`404`. A tool-call entry names the tool, the outcome and the time, never the caller. Entries are
kept for 30 days.

### User-delegated servers and the first sign-in

A user-delegated target starts in `CREATE_PENDING_AUTH` and lists no tools until someone signs
in. `POST /agents/mcp-servers/{serverId}/authorize` returns the sign-in link to whoever may edit
the server. The link is returned only to that caller and is never logged. The sign-in page
returns to the UI's `/oauth/callback`, and the landing route completes the sign-in. Only the
user who asked for the link may complete it, within 10 minutes. After a first sign-in the
validation waits up to 600 seconds for the target to leave the pending state.

### User connections

A user's own connection to a user-delegated server is a separate record.

| Route | Behaviour |
|---|---|
| `GET /agents/connections`, `GET /agents/connections/{connectionId}` | The caller's own connections. |
| `POST /agents/connections` | Starts a consent for `serverId` and answers `201` with the attempt. An AgentCore Identity outage answers `503` with `Retry-After` and leaves no attempt half-made. |
| `POST /agents/connections/{connectionId}/reconnect` | Opens a new attempt, forced. |
| `DELETE /agents/connections/{connectionId}` | Marks the connection revoked and forces a new sign-in next time. |
| `GET /agents/oauth/attempts/{attemptId}` | Only the user who started the attempt reads it. The authorization URL appears once the attempt is ready. |
| `POST /agents/oauth/complete` | Takes `state` and `sessionReference` from the landing route. |

Tokens live only in the AgentCore Identity token vault. The service never sees the provider's
code or a token. The `state` value is `{attemptId}.{nonce}`. The nonce is single-use and stored
only as a SHA-256 hash. Completion needs the nonce to match and the signed-in user to be the one
who started the attempt, otherwise `403 ACTOR_MISMATCH`. When `oauth-scope` is on the approval
list, an attempt waits for the starter's approval and has no sign-in link yet. Otherwise it is
ready at once. An attempt lives 10 minutes, or 24 hours while it waits for an approval opened
from the account page.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> validating
    validating --> available: scan passes
    validating --> failed_validation: scan fails or 10 minutes pass
    available --> suspended
    suspended --> available: resume
    suspended --> failed_validation: resume after a failed re-sync
    failed_validation --> available: re-sync passes
    available --> retired
    suspended --> retired
    failed_validation --> retired
    retired --> [*]
```

The diagram shows the status of a server. Approval is a separate field: `pending`, `approved`
or `rejected`. A tool is `active`, `quarantined` or `retired`. A connection is `authorized`,
`needs-authorization` or `revoked`. An attempt is `awaiting-approval`, `ready`, `completed`,
`expired` or `rejected`.

## Interfaces

| Route | Permission |
|---|---|
| `GET /agents/mcp-servers`, `GET /agents/mcp-servers/{serverId}`, activity, `GET /agents/tools/{toolId}` | `agents:read` |
| `POST /agents/mcp-servers` | `agents.servers:create` |
| Approve, suspend, resume, sync, tool changes | `agents:manage` |
| Connections and attempts | `agents:invoke` |

## Errors

| Code | Status | Raised when |
|---|---|---|
| `UNPROCESSABLE_ENTITY` | 422 | A field fails validation, or a tool change loosens a classification. |
| `FORBIDDEN` | 403 | The caller fails the owner check. |
| `CONFLICT` | 409 | The server is not in the state the action needs. |
| `ACTOR_MISMATCH` | 403 | Another user completes a sign-in. |
| `SERVICE_UNAVAILABLE` | 503 | No free server key, or AgentCore Identity is unavailable. |

## Limits

| Limit | Value |
|---|---|
| Display name | 120 characters |
| Gateway tool name | 64 characters |
| Validation window | 10 minutes |
| Failed probes before `unhealthy` | 3 |
| Server activity retention | 30 days |
| OAuth attempt lifetime | 10 minutes |

## Related

- [Policy](policy.md)
- [Gateway](gateway.md)
- [Workers](workers.md)
- [Registry](registry.md)
