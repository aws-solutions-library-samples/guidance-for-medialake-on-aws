---
type: Domain Topic
title: Agent chat sessions
description: How a chat session, its canonical message history, its model choice and its memory are stored and read.
status: draft
owners:
- media-platform
sources:
- id: agents-sessions-domain
  title: backend/src/agents/domain/sessions.py
  resource: ../../../backend/src/agents/domain/sessions.py
- id: agents-session-routes
  title: backend/src/agents/api/routes/sessions.py
  resource: ../../../backend/src/agents/api/routes/sessions.py
- id: agents-memory-gateway
  title: backend/src/agents/infra/memory_gateway.py
  resource: ../../../backend/src/agents/infra/memory_gateway.py
- id: agents-models
  title: backend/src/agents/domain/models.py
  resource: ../../../backend/src/agents/domain/models.py
- id: agents-run-catalog
  title: backend/src/agents/infra/run_catalog.py
  resource: ../../../backend/src/agents/infra/run_catalog.py
---

# Agent chat sessions

## Overview

A session is one chat between one user and one logical agent. The session record, not
AgentCore, holds the canonical history. Messages are append-only. The runtime rebuilds its
framework context from this history on every run, and the chat page reads it back.

## Rules and behaviour

### Ownership

A session belongs to the user who created it. Any other caller, in the same tenant or another,
receives `404`, as if the session did not exist. All session routes need `agents:invoke`.

### Create, rename, archive, delete

| Route | Behaviour |
|---|---|
| `POST /agents/sessions` | Creates a chat for an `agentId`, with an optional `title` and an optional `sessionId`. The identifier doubles as the AgentCore runtime session identifier, so a caller-chosen value needs at least 33 characters. Without one, the service generates `sess_` plus 32 hexadecimal characters. A retried create with the same identifier, user and agent answers the same chat. An identifier in use by another chat answers `404`. A title is cut to 200 characters. |
| `GET /agents/sessions` | Lists the caller's own chats, newest activity first. The `agentId` query parameter filters. |
| `GET /agents/sessions/{sessionId}` | Reads one chat. |
| `PATCH /agents/sessions/{sessionId}` | Renames a chat, or sets its status to `active` or `archived`. |
| `DELETE /agents/sessions/{sessionId}` | Deletes the chat, its messages and its projected memory events. Long-term memory records that were already extracted are not purged and expire with the memory's retention. |

A session response carries `id`, `sessionId` (the same value), `agentId`, `title`, `status`,
`messageCount`, `selectedModelProfileId`, `createdAt` and `updatedAt`.

### Messages

`GET /agents/sessions/{sessionId}/messages` returns the history ordered by `sequence`. A
message has a `role` (`user`, `assistant` or `tool`), at least one part, the `runId` that
produced it and, on an assistant message, the `modelProfileId` that answered. The route returns
all messages in one page.

| Writer | Messages it appends |
|---|---|
| `POST /agents/runs` and the `message` input of `POST /agents/runs/{runId}/input` | The user's message, before the runtime reads the context. A continuation that carries a frontend tool's answer appends no message. |
| The ingest of a run | The assistant and tool messages of each accepted batch. |

A part body up to 64 KiB stays in the record. A larger body is stored in the run store and the
part keeps a reference.

The Agents Space reads each chat's status from `GET /agents/runs?pageSize=100&kind=chat` and takes the newest run per chat (`extensions/spaces/agents/1.0.0/src/sessionStatus.ts`), because that route has no session filter. When a user deletes a chat in the Agents Space, the Space also deletes that chat's preference item `tabs:<sessionId>`; see [me](../me/overview.md). With no chat chosen the Agents Space shows a start box; its first message starts a conversation through `startConversation` (`extensions/spaces/agents/1.0.0/src/index.tsx`). A first message that was not sent stays in that box, marked as not sent, for the same user and tenant only; signing out or another user signing in drops it.

### Model choice

`GET /agents/sessions/{sessionId}/options` returns the model options and the server options:

- `models`: the profiles that are active, allowed by the tenant and supported by the agent's
  default version, each with `modelProfileId`, `displayName` and `modalities`.
- `defaultModelProfileId`: the agent's default.
- `userDefaultModelProfileId`: the caller's saved default for this agent, or null.
- `servers`: the servers and tools the chat may switch on or off (see [policy](policy.md)).

`PUT /agents/sessions/{sessionId}/model` sets the chat's model from the next turn, and with
`saveAsDefault` also saves it as the caller's default for the agent. A model that the tenant
does not allow or that the agent does not support answers `422 MODEL_NOT_ALLOWED` and saves
nothing. A run that has started keeps its model.

`GET /agents/model-defaults` lists the caller's saved defaults, newest first.
`DELETE /agents/model-defaults/{agentId}` clears one and answers `204` whether or not one
existed.

### Memory

Memory is scoped to one user and one agent. The memory actor identifier is built from the
verified tenant, the user and the agent: `TENANT#{tenantId}#USER#{userId}#AGENT#{agentId}`.
Projection into AgentCore Memory and retrieval from it run only when the run pinned the memory
switch on. The switch comes from the tenant policy field `memoryEnabled`, which defaults to
on. A child run never has memory.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> archived: archive
    archived --> active: restore
    active --> [*]: delete
    archived --> [*]: delete
```

The diagram shows the two statuses of a session. `PATCH /agents/sessions/{sessionId}` sets the
status, and a delete removes the session with its messages.

## Interfaces

| Route | Reference |
|---|---|
| Session and message routes | [API](api.md) |
| `GET /agents/sessions/{sessionId}/tool-selection`, `PUT` | [Policy](policy.md) |

## Limits

| Limit | Value |
|---|---|
| Session title | 200 characters |
| Runtime session identifier | At least 33 characters |
| Part body kept in the record | 64 KiB |
| Retention of a chat's memory events | 90 days, the default of the memory resource. `agents.session_retention_days` is validated but no stack passes it to the service or the memory resource, and chat rows carry no expiry (see [deployment](deployment.md)) |

## Related

- [Runs](runs.md)
- [Policy](policy.md)
- [Registry](registry.md)
