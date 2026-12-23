---
type: Domain Topic
title: Agent gateway and MCP clients
description: How the AgentCore Gateway interceptor authorizes every tool call, shapes tool results, serves the inline player, and how external MCP clients and the Claude plugin use the same tools.
status: draft
owners:
- media-platform
sources:
- id: agents-interceptor-domain
  title: backend/src/agents/domain/interceptor.py
  resource: ../../../backend/src/agents/domain/interceptor.py
- id: agents-interceptor-handler
  title: backend/src/agents/workers/gateway_interceptor/handler.py
  resource: ../../../backend/src/agents/workers/gateway_interceptor/handler.py
- id: agents-mcp-apps
  title: backend/src/agents/workers/gateway_interceptor/mcp_apps.py
  resource: ../../../backend/src/agents/workers/gateway_interceptor/mcp_apps.py
- id: agents-external-runs
  title: backend/src/agents/domain/external_runs.py
  resource: ../../../backend/src/agents/domain/external_runs.py
- id: agents-effective-tools
  title: backend/src/agents/domain/effective_tools.py
  resource: ../../../backend/src/agents/domain/effective_tools.py
- id: agents-service-construct
  title: infra/constructs/domain/agents_service.py
  resource: ../../../infra/constructs/domain/agents_service.py
- id: agents-gateway-spec
  title: extensions/agents/interface-agent/gateway/medialake-openapi.json
  resource: ../../../extensions/agents/interface-agent/gateway/medialake-openapi.json
- id: claude-plugin
  title: extensions/claude-plugin
  resource: ../../../extensions/claude-plugin
---

# Agent gateway and MCP clients

## Overview

Every tool call of an agent passes through an AgentCore Gateway. The Media Lake REST API is one
gateway target, built from an OpenAPI specification. Registered MCP servers are the other
targets (see [MCP servers](mcp-servers.md)). A Lambda function, the interceptor, runs on every
request and response. It binds the call to a run, decides whether the call may go ahead, and
rewrites the answer. The same tools also serve external MCP clients, such as Claude Desktop,
Claude Code and Amazon Quick, through a second gateway.

## Rules and behaviour

### Gateways

| Gateway | Callers | Tokens it accepts | Targets |
|---|---|---|---|
| Internal | The agents' runtimes and the browser | Cognito tokens of the web client and the agents runtime client | The Media Lake API, and registered MCP servers |
| External | MCP clients on users' devices and at claude.ai | Tokens of the external public client and of the MCP client families only. A browser token is refused. | The Media Lake API only, authenticated with the external gateway's machine client |

External clients reach `https://<ui host>/mcp`. The interceptor runs in an external profile
there. The gateway validates the token (`CUSTOM_JWT`), the interceptor derives the tenant, the
user, the groups and the calling service from it, and the API's custom authorizer gives the call
exactly the user's permissions. See the
[authentication concept](../../concepts/authentication-authorization.md).

### Interceptor decisions

| Method class | Methods | Behaviour |
|---|---|---|
| Open | `initialize`, `ping`, `notifications/initialized`, `notifications/cancelled`, `server/discover`, `subscriptions/listen` | Pass without policy. |
| Filtered | `tools/list`, `prompts/list`, `resources/list`, `resources/templates/list` | The result is reduced to the run's pinned tools. |
| Authorized | `tools/call`, `prompts/get`, `resources/read` | Authorized per call. |
| Other | `tasks/*` and anything else | Refused with `METHOD_NOT_ALLOWED`. |

The protocol versions accepted are `2025-03-26`, `2025-06-18`, `2025-11-25` and `2026-07-28`. A
request with no version header is read as `2025-03-26`.

- **Run binding.** A chat run's actor and tenant come from the token. A task or child run is
  called by the machine client. Only a run in `starting` or `running` is open.
- **Reference headers.** The interceptor reads `X-ML-Run-Id`, `X-ML-Action-Id` and
  `Idempotency-Key` under any spelling. Two spellings of one name are refused. It drops every
  inbound copy, including the retired `X-ML-Idempotency-Key`, and sends its own values under
  the canonical names. Only references reach a target.
- **Keys.** Every `tools/call` carries `{runId}:{toolCallId}`. Other methods may carry one for
  the bound run, or get `{runId}:{uuid}`. The Media Lake target receives the key as it is. An MCP
  server target receives only its SHA-256 hexadecimal digest.
- **Authorization.** The tool must be in the run's pinned tools and, read live, be active on an
  available and healthy server. A quarantined tool answers `TOOL_QUARANTINED`. A task or child
  run's grant narrows the set further.
- **Approval.** A tool whose approval need is `always`, or `policy` with an effect class on the
  pinned list, answers `APPROVAL_REQUIRED` unless the call carries the action that the retry rule
  accepted. The deployment sets `INTERCEPTOR_ENFORCE_APPROVALS` to `false`, so the interceptor
  does not enforce approval, and the runtime asks for approval before a call (see
  [approvals](approvals.md)).
- **Fail closed.** Reads of DynamoDB time out after 2 seconds. An unreadable dependency refuses
  every method that is not open.

The Media Lake target calls the REST API with the gateway's role. The custom authorizer takes
the tenant, the actor and the permissions from the run that `X-ML-Run-Id` names.

### Tool errors

The gateway runs with `exceptionLevel: DEBUG`, which puts the target's status and body into the
error text. The interceptor rewrites the text into a message that a model can act on.

| Upstream status | Message |
|---|---|
| 400 and 422 | The API's own message, up to 300 characters. |
| 401 | `AUTHENTICATION_REQUIRED` |
| 403 | `FORBIDDEN`, with the note that the item may not exist, because the API fails closed on an unresolved identifier. |
| 404 | `NOT_FOUND` |
| 409 | `CONFLICT`, with the API's reason up to 300 characters. |
| 429 | `RATE_LIMITED` |
| 5xx | `UPSTREAM_UNAVAILABLE`, with no body. |
| Other | `REQUEST_FAILED` with the status. |

The debug metadata is dropped. Gateway argument-validation text, which names the field, is kept
up to 400 characters. A delegation refusal, which the API answers with status 200 and a
`refused` body, is lifted into an MCP error result.

### Tool annotations

Every operation in the specification carries `x-medialake-tool` with `readOnly`, `destructive`
and `idempotent`, and optionally `profile`. The script `scripts/gen-tool-annotations.py` writes
`tool_annotations.json` beside the interceptor from the specification, as
`{operationId: "<flags>|<title>"}`. The environment variable `TOOL_ANNOTATIONS_JSON`, when set,
takes precedence. The file replaces an environment value, because Lambda caps all environment
variables of a function at 4 KB together. The response path stamps MCP `annotations` onto
`tools/list`: `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint: false`,
because the gateway emits none for OpenAPI targets. Each tool also gets its summary as the MCP
`title`.

### Lean results for MCP clients

For a token of an MCP client family, the interceptor drops these fields from successful results:
`representations`, `components`, `locations`, `sourceUri`, `docId`, `thumbnailPath` and
`proxyPath`. It keeps the counts and purposes of the representations. It replaces `s3://`
addresses and signed URLs with `[removed]`. The interface agent's own runtime keeps the full
result.

### Inline player

For MCP clients the interceptor binds `get_playback` and `show_assets` to
`ui://media-lake/player.html` in `tools/list`, lists the resource in `resources/list` and
serves it on `resources/read`. The page's content security policy admits images and video from
the media domain only, read from a parameter. The interceptor moves the API's `data.embed` out of
the model-visible text into `result._meta["media-lake/embed"]`.

The policy also admits requests to the hosts of source stores' segments. The default is
`https://*.amazonaws.com`, the hosts the platform's own UI admits for the same segments. The
environment variable `MCP_PLAYER_SEGMENT_ORIGINS` narrows it to a list of `https` origins. The
resource address carries a hash of the page and of these hosts, so a host that caches the
resource reads a changed policy as a new resource.

The player is `backend/src/agents/workers/gateway_interceptor/player.html`. It plays the
result, renders `show_assets` as a poster grid and refreshes expired signed links by calling
the same tool again. A card shows the Media Lake mark until its poster has loaded, so an asset
with no poster, or one whose poster is refused, is never a black box; a card whose item says
`live` carries a LIVE badge.

A live-source asset has no proxy file, so `get_playback` hands the player a window of the source
store's MPEG-TS segments in `embed.tams`. The player writes an HLS playlist from the window in
memory and plays it with hls.js over Media Source Extensions, fetching each segment from the
store's presigned URL. hls.js (`hls.min.js` beside the page) is its own UI resource,
`ui://media-lake/hls.min.js?v=<digest>`, listed and read like the page, and served only when the
file matches its pinned SHA-256. The library's few non-ASCII characters are served as escapes, so
it stays ASCII. The page names the library's address and the SHA-256 of its text; the player reads
it through the host (`resources/read`) only for a live window, checks the digest, and runs it.
The page is about 57 KB: with the library inside it, it is 596 KB, and Claude's first fetch of
that ran past what Claude waits for ("There was a problem displaying content" until Retry).
Both gateways invoke the interceptor's `live` alias, which holds one warm environment
(`infrastructure.lambda.provisioned_concurrency.functions["agents-gateway-interceptor"]`), since a
cold start took about 3 s of that first fetch. The player maps playback
time to the asset's own time, so the transcript, marks, comments and clips name the same moments
as in a file. **Earlier**, **Later** and reaching the end of a window call `get_playback` for the
neighbouring window. When the host's policy blocks the playback, or the window has no MPEG-TS
media, the player names the cause and shows the link.

A source whose video and audio are separate flows gives the player two lists: `embed.tams.segments`
is the video flow's and `embed.tams.audio.segments` the audio flow's. The player plays them as an
HLS master playlist with the audio as an alternate rendition, each from its own in-memory playlist.
The audio playlist is written on the video's clock, and the asset's time is read from the video
list.

When the window carries `wallOriginMs`, the player shows every time (the window's range, marks,
transcript lines and comments) as local wall-clock time in the viewer's own time zone, and a
"Recorded" line under the video with the instant on screen in ISO 8601 with the local offset, such
as `2026-12-14T15:56:48-05:00`. Without it the player shows the asset's own time.

When the host proxies tool calls, the player offers review actions: mark in, mark
out, comment, show comments, and add to a collection. Each action is a `tools/call` through the
host, so the host's tool permissions and the server's checks apply as if the model had called
the tool.

### External runs

An external client works inside one external run per tenant, user and client, taken from the
verified token and never from an MCP session identifier. The interceptor binds every call to it.

- An open external run for the key is reused. Otherwise one opens in `running`, with the signed-in
  user as actor, the tenant's external permission cap and the token's teams kept to the tenant's.
- It ends after 8 idle hours, with the idle clock stopped while a child run is open, or 7 days
  after it opened, whichever comes first. An idle end completes with `idle-timeout`. The lifetime
  end completes with `lifetime-cap` and cancels every open child.
- A tenant has at most 20 open external runs. The 21st key is refused.
- Teams follow the token and refresh only when the `custom:teams` claim changes. A failed refresh
  refuses the call.
- An external run never pauses. A gated direct call opens its interrupt on the run without
  changing the run's status.
- An external client sees the Media Lake tools in the tenant's `externalClients.allowedToolIds`
  and three agent-run tools: `start_agent_run`, `get_agent_run` and `respond_to_agent_run`. A
  delegation from an external run reaches only agents in `externalClients.allowedAgentIds`.

### Writes through the gateway

The tools that write are marked in the specification, for example `update_asset`,
`run_workflow_on_asset`, the generation tools, `save_generated_media`, `create_collection`,
`add_to_collection`, `remove_from_collection` and `add_comment`. The interceptor drops every `update_asset` argument except `asset_id`, `title`
and `description`, because the route also sets status and legal hold. It adds an explicit
whole-asset `subject` to `add_comment` when none is given. A test pins that every tool is
classified, no read is marked as a write, the specification uses OpenAPI 3.0 `type` strings, a
tool description stays within 4,096 characters, and the full tool name stays within 128.

### Collection tools

Seven operations cover collections. Each calls one route of the Collections API, with the caller's
identity, so the caller's own permission on the collection decides the result.

| Tool | Route | Notes |
|---|---|---|
| `list_collections` | `GET /collections` | Filters `search`, `parentId`, `rootOnly`; `limit` 1 to 100; `cursor`. Items carry `myPermission.level` and `counts`. |
| `get_collection` | `GET /collections/<id>` | One collection with its path, owner, permission and counts. |
| `list_collection_items` | `GET /collections/<id>/items` | Cursor-paged by order key. Each item has `refKey`, `kind`, `refId` and `orderKey`. |
| `create_collection` | `POST /collections` | `name`, optional `description` and `parentId`. The type is always the default. |
| `add_to_collection` | `POST /collections/<id>/items` | Up to 250 references. The answer has one entry per item in `results` and a `summary`. |
| `remove_from_collection` | `POST /collections/<id>/items/remove` | Up to 250 `refKeys`. Destructive, so it is approval-gated. |
| `search_collection` | `POST /search/collections/<id>` | The content search limited to one collection (`filters.collectionId` from the path), same body as `search_assets`. Read-only. |

Grants, inheritance, ownership, rules, types, covers and actions have no tool. The gateway ceiling
holds `collections:list|read|create` and `collections.items:list|add|remove` only, intersected with
the caller's own permissions. A test pins the tools to these routes and that no spec path reaches
sharing, rules or types.

### Claude plugin

`extensions/claude-plugin` holds a marketplace and the plugin `media-lake` with skills for
search, metadata, play, collections, review, agents and troubleshooting. The skills name tools
as `mcp__plugin_media-lake_media-lake__medialake-api___<operationId>`. The UI build renders
`.mcp.json` with the deployment's MCP URL and publishes the archive at
`media-lake-claude-plugin.zip` under the `downloads` path of the UI distribution. The settings page for AI
assistants links to it.

## Interfaces

| Interface | Reference |
|---|---|
| Delegation routes | [Delegations](delegations.md) |
| Tool classification and approval | [MCP servers](mcp-servers.md) and [approvals](approvals.md) |
| Effective tools | [Policy](policy.md) |

## Errors

| Code | Raised when |
|---|---|
| `METHOD_NOT_ALLOWED` | The method is not open, filtered or authorized. |
| `TOOL_QUARANTINED` | The tool's digest changed and a person has not released it. |
| `APPROVAL_REQUIRED` | The call needs an approved action that it does not carry. |
| `POLICY_DENIED` | The tool is not pinned for the run, a grant excludes it, its server is unavailable, a reference header is sent twice, the call carries no usable `Idempotency-Key` or approved action, or the tenant has not enabled external MCP clients. |
| `RUN_NOT_OPEN` | The call names no open run. |
| `ACTOR_MISMATCH` | The token is not the run's actor, or a client other than the machine client calls a task or child run. |
| `LIMIT_EXCEEDED` | A tenant already has 20 open external runs. |

## Limits

| Limit | Value |
|---|---|
| External run idle time | 8 hours |
| External run lifetime | 7 days |
| Open external runs per tenant | 20 |
| Gateway argument-validation text | 400 characters |
| Tool description | 4,096 characters |
| Full tool name | 128 characters |

## Related

- [Runs](runs.md)
- [Delegations](delegations.md)
- [Interface agent](interface-agent.md)
- [Deployment](deployment.md)
