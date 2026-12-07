---
type: Domain Topic
title: Interface agent runtime
description: How the deployable interface agent runs one Fabric run, streams it to the chat, loads skills and tools on demand, and keeps secrets out of its records.
status: draft
owners:
- media-platform
sources:
- id: interface-agent-server
  title: extensions/agents/interface-agent/1.0.0/src/server.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/server.py
- id: interface-agent-agui-runtime
  title: extensions/agents/interface-agent/1.0.0/src/agui_runtime.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/agui_runtime.py
- id: interface-agent-fabric-run
  title: extensions/agents/interface-agent/1.0.0/src/fabric_run.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/fabric_run.py
- id: interface-agent-skills
  title: extensions/agents/interface-agent/1.0.0/src/skills_runtime.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/skills_runtime.py
- id: interface-agent-deferred-tools
  title: extensions/agents/interface-agent/1.0.0/src/deferred_tools.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/deferred_tools.py
- id: interface-agent-model-pin
  title: extensions/agents/interface-agent/1.0.0/src/model_pin.py
  resource: ../../../extensions/agents/interface-agent/1.0.0/src/model_pin.py
- id: interface-agent-manifest
  title: extensions/agents/interface-agent/1.0.0/agent-manifest.json
  resource: ../../../extensions/agents/interface-agent/1.0.0/agent-manifest.json
- id: agents-memory-gateway
  title: backend/src/agents/infra/memory_gateway.py
  resource: ../../../backend/src/agents/infra/memory_gateway.py
- id: agents-service-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
---

# Interface agent runtime

## Overview

The interface agent is the conversational agent of the chat page. It is a container that runs
on an AgentCore Runtime, at `extensions/agents/interface-agent/1.0.0`. It listens on port 8080
with `GET` `/ping` for health and `POST` `/invocations` to run. The platform seeder registers it
with the agent registry (see [deployment](deployment.md)), and `contracts/consumers.json` lists
it as the consumer `interface-agent-runtime` of the run-context payload.

## Rules and behaviour

### One invocation is one run

Each invocation names a Fabric run by its identifier.

1. A chat run's input carries the run identifier and, in its forwarded properties, the user's
   token. A task, child or external run's payload is `{ runId }`, and its token comes from the
   agents runtime machine client. The runtime keeps the secret in memory only, never logs it,
   and reuses a token until 300 seconds before it expires.
2. The runtime fetches the run's context from the service: the instructions, the pinned skills,
   the pinned model and its fallbacks, the tool ceiling, the history and the ingest cursors.
   It signs the call with the container role and names itself `agents-run-contract` (see
   [runs](runs.md)).
3. A fresh agent runs the turn. The chat receives the stream through the AG-UI protocol.
4. The runtime posts ordered batches of events, messages and usage to the ingest route.

### Chat protocol

The runtime streams only the events that the Media Lake profile of AG-UI allows. Rich content
travels as `CUSTOM` events named `ml.part`, whose value is a part envelope with `id`, `type`,
`version` and `payload`. A part that the browser cannot show, because its type is unknown, its
major version is unsupported or it is a reserved surface type, becomes the unsupported-content
fallback. Proposed interface actions, such as navigation and filters, travel as `media.action` parts
inside `ml.part` events. The runtime sets the part's `mode` to `auto` for `navigate` and
`open_drawer`, and the browser applies every other action after the user confirms. This
mode is the runtime's own list. The tenant policy `uiActionModes` (see [policy](policy.md)) is
stored and served by the service, and no runtime or chat code in the repository reads it. When a stream
is silent for an interval, the runtime sends a `medialake.heartbeat` custom event, which the
browser drops and the run does not record.

Generated media travels as typed `media.generated` parts that name the job and one stored
output. A part carries no URL, because a signed URL expires. The browser reads a fresh one from
the models service.

### Skills on demand

Each pinned skill becomes a skill object. The system prompt holds only each skill's name and
description. The instructions load when the model calls the `skills` tool, and the reference
files load from the context on request. A skill's requested tools are a request and never a
grant.

### Tools on demand

The model sees the core tools on every call. A skill's specialised tools load when the skill is
opened. Offering every gateway tool on every call would multiply the input tokens of each turn,
because every tool definition is sent with every model call.

### Approval gate

The tools that write need a person's approval before they run. The runtime holds the list
`HITL_TOOL_SUFFIXES`. The environment variable `INTERFACE_AGENT_HITL_TOOLS` overrides it for one
deployment: a comma-separated list gates exactly those tools, and an empty string gates nothing.
The runtime logs a warning whenever the override is in force.

### Model pin

The runtime refuses any model outside the run's pinned profile: the provider model and, in
order, its fallbacks. Nothing else is invoked.

### Memory and history

Short-term memory belongs to an AgentCore memory resource with a default retention of 90 days.
The service builds that memory with four strategies: semantic, user preference, summarization and episodic. The
chat history that the chat page reloads restores tool-call and media frames as well as text. The
runtime keeps replayed reasoning blocks valid from one turn to the next, so a later request
does not carry a block whose signature belongs to a different conversation.

### Redaction

The runtime registers every token, secret and credential that the run handles. It scrubs them
from log lines, error text and ingest events, strips signatures from presigned URLs, and refuses
a run store body that still carries a registered value. A refused body is counted in the
metric `RunContentWriteRefused`, never scrubbed and written. The service has a matching
redactor in `backend/src/agents/domain/redactor.py`.

### Usage

The runtime collects the token usage of each turn from the agent that ran, and sends it as
`usage` entries in the ingest, which the service turns into cost facts (see [cost](cost.md)).

## Interfaces

| Interface | Detail |
|---|---|
| Health | `GET` `/ping` |
| Invoke | `POST` `/invocations` |
| Environment | `API_ENDPOINT`, `GATEWAY_MCP_URL`, `RUN_STORE_BUCKET`, `RECORD_RUN_CONTENT`, `BEDROCK_MODEL_ID`, `ENVIRONMENT`, `INTERFACE_AGENT_MEMORY_ID`, `AGENT_RESULTS_BUCKET`, `RUNTIME_CLASS`, `AGENTS_RUNTIME_CLIENT_ID`, `AGENTS_RUNTIME_CLIENT_SECRET_ARN`, `AGENTS_TOKEN_URL`, `AGENTS_RUNTIME_TOKEN_SCOPE`, `POWERTOOLS_METRICS_NAMESPACE` |

## Limits

| Limit | Value |
|---|---|
| Machine token reuse | Until 300 seconds before expiry |
| Short-term memory retention | 90 days by default |

## Related

- [Runs](runs.md)
- [Gateway](gateway.md)
- [Deployment](deployment.md)
