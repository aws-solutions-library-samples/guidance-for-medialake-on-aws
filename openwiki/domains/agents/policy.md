---
type: Domain Topic
title: Agent policy, entitlements and effective tools
description: How the tenant agent policy, entitlement restrictions, assignments and a chat's tool selection decide which models and tools a run may use.
status: draft
owners:
- media-platform
sources:
- id: agents-policy-domain
  title: backend/src/agents/domain/policy.py
  resource: ../../../backend/src/agents/domain/policy.py
- id: agents-policy-routes
  title: backend/src/agents/api/routes/policy.py
  resource: ../../../backend/src/agents/api/routes/policy.py
- id: agents-effective-tools
  title: backend/src/agents/domain/effective_tools.py
  resource: ../../../backend/src/agents/domain/effective_tools.py
- id: agents-effective-tools-reader
  title: backend/src/agents/infra/effective_tools_reader.py
  resource: ../../../backend/src/agents/infra/effective_tools_reader.py
- id: agents-tool-selection
  title: backend/src/agents/domain/tool_selection.py
  resource: ../../../backend/src/agents/domain/tool_selection.py
- id: agents-models
  title: backend/src/agents/domain/models.py
  resource: ../../../backend/src/agents/domain/models.py
---

# Agent policy, entitlements and effective tools

## Overview

Each tenant has one agent policy. The policy sets which models agent chat may use, whether
users and teams may own servers and skills, which effect classes need approval, how the
interface asks before it acts, and the thresholds for unattended and high-cost runs. Beside the
policy, entitlement restrictions limit a server or skill to named teams, assignments attach
servers, tools and skills to an agent, and each chat holds its own switches. A run starts with
the tools that all of these rules leave, the effective tools.

## Rules and behaviour

### The tenant policy

A tenant with no saved policy uses the defaults. `GET /agents/policy` needs `agents:read`.
`PUT /agents/policy` needs `agents:manage`.

| Field | Default | Meaning |
|---|---|---|
| `userServersAllowed`, `teamServersAllowed` | `false` | Users or teams may own MCP servers. |
| `userSkillsAllowed`, `teamSkillsAllowed` | `false` | Users or teams may own skills. |
| `serverApprovalDefaults` | `user`: `tenant-admin`, `team`: `tenant-admin`, `tenant`: `none` | Who approves a newly registered server of each owner kind. |
| `approvalRequiredActions` | `destructive`, `external-publish`, `permission-change`, `protected-export`, `external-message`, `oauth-scope`, `high-cost-run` | Effect classes that pause for approval when a tool's approval need is `policy`. |
| `allowedModelProfileIds` | null | Null allows every active chat profile. A list allows exactly those profiles. |
| `catalogueEnablements` | empty | Platform servers that are not seeded and that this tenant enables. |
| `tenantDenies` | empty | Tool or server identifiers the tenant denies. |
| `uiActionModes` | empty | Per interface action, `auto`, `confirm` or `interrupt`. |
| `memoryEnabled` | `true` | Chat memory (see [sessions](sessions.md)). |
| `pauseOnUnattended` | `true` | See [approvals](approvals.md). |
| `unattendedApproverTeamIds` | empty | Teams that approve a task run's pauses. Each must exist in the tenant. |
| `highCostRunThreshold` | `5.00` | The worst-case cost above which a run start needs approval. Null disables the check. It must not be negative. |
| `externalClients` | disabled | The tenant's settings for external MCP clients: `enabled`, `allowedToolIds`, `allowedAgentIds` and `permissionCap`. |

A save is versioned. The request carries `If-Match` with the policy version it replaces, and a
version that is not current answers `409 POLICY_CONFLICT` with the current policy in
`details.current`. Each save increments `policyVersion`, records the editor and the time, and
writes `TenantAgentPolicyUpdated` with the names of the changed fields in the same transaction.
An unknown field answers `400`.

Validation, with a `422` and `details.field` on failure:

- `allowedModelProfileIds` names only active chat profiles.
- `approvalRequiredActions` holds only effect classes.
- `uiActionModes` names only known interface actions with a mode of `auto`, `confirm` or
  `interrupt`.
- `externalClients.allowedToolIds` names only `medialake-api` tools that are active.
- `externalClients.allowedAgentIds` names only agents of the tenant.
- `externalClients.permissionCap` names only registered permissions.
- `unattendedApproverTeamIds` names only existing teams. A failed team lookup answers `503`.

### Interface actions

`GET /agents/ui-actions` lists the interface actions that `uiActionModes` may set, each with its
default mode:

| Default mode | Actions |
|---|---|
| `auto` | `navigate`, `apply_search_filter`, `set_filter`, `update_selection`, `select_rows`, `open_drawer` |
| `confirm` | `save_media_result`, `apply_canvas_change_set`, `bulk_tag`, `create_workflow`, `trigger_pipeline`, `run_workflow` |

An action that is not in the list has the mode `confirm` when it is looked up.

### Entitlement restrictions

`GET /agents/policy/restrictions` needs `agents:read`. `PUT /agents/policy/restrictions` needs
`agents:manage` and replaces the restriction of one item. The body names `itemType` (`server`
or `skill`), `itemId` and `allowedTeamIds`. The list must hold at least one team, and every
team must exist in the tenant. A server restriction narrows the effective tools: the user
must belong to one of the listed teams.

### Assignments

An assignment attaches a server, a tool or a skill to an agent. `GET /agents/assignments` needs
`agents:read` and takes `agentId`, or `itemType` with `itemId`. `POST /agents/assignments` needs
`agents:create`, and `DELETE /agents/assignments/{assignmentId}` needs `agents:delete`.

- A platform assignment needs `platform.agents:manage`. A tenant assignment needs `agents:manage`.
- A skill assignment checks the skill: it must exist, be visible and not be retired, and a
  platform skill is assigned at platform scope and a tenant skill at tenant scope. Team and user
  skills need no assignment.
- An assignment is created once per agent, item and scope. A repeat answers the existing row.

### The effective tool set

A tool is effective for a run when every rule holds:

1. The tool is `active`, and its server is approved, `available` and not `unhealthy`.
2. The caller is entitled to the server:
   - a platform server is open to the tenant when it is seeded or listed in
     `catalogueEnablements`, and is then limited by any restriction;
   - a tenant server is open to the tenant, limited by any restriction;
   - a team server needs the team switch on and the user in the team;
   - a user server needs the user switch on and the user to be the owner.
3. The tool is assigned to the agent: a direct tool of the version, an assignment of the tool or
   its server, or a team or user server when the version accepts user-supplied tools.
4. No deny applies, checked in this order: the platform denies, the tenant's `tenantDenies`,
   and the version's denies.
5. For a chat run, the server or tool is switched on in the chat (see below).

A chat run pins at most 128 effective tools. A larger set is refused, with the servers to
deselect named in the answer. A task or child run applies its own grant to the result.

### A chat's tool selection

`GET` and `PUT /agents/sessions/{sessionId}/tool-selection` need `agents:invoke` and the
chat's owner. A selection holds `enabledServerIds`, `disabledServerIds`, `enabledToolIds`
and `disabledToolIds`, with at most 500 identifiers per list. `PUT` carries `If-Match` with the
`configurationVersion` it replaces, and a stale one answers `409 SELECTION_CONFLICT` with the
current selection. An identifier in both the enabled and disabled list answers `400`.

A tool choice wins over its server's choice. With no choice, a seeded server is on and any
other server is off. An identifier outside the user's effective set is kept and has no effect.
A run pins the selection it started with. A change applies to the next run of the chat only,
and another chat of the same user is untouched.

## Interfaces

| Route | Permission |
|---|---|
| `GET /agents/policy`, `GET /agents/policy/restrictions`, `GET /agents/ui-actions` | `agents:read` |
| `PUT /agents/policy`, `PUT /agents/policy/restrictions` | `agents:manage` |
| `GET /agents/assignments` | `agents:read` |
| `POST /agents/assignments` | `agents:create` |
| `DELETE /agents/assignments/{assignmentId}` | `agents:delete` |
| `GET` and `PUT /agents/sessions/{sessionId}/tool-selection` | `agents:invoke` |

## Errors

| Code | Status | Raised when |
|---|---|---|
| `POLICY_CONFLICT` | 409 | `If-Match` is not the current policy version. |
| `SELECTION_CONFLICT` | 409 | `If-Match` is not the current selection version. |
| `FORBIDDEN` | 403 | The caller lacks the owner permission for the scope. |
| `UNPROCESSABLE_ENTITY` | 422 | A policy or assignment value is invalid. |
| `VALIDATION_ERROR` | 400 | `If-Match` is missing or not a number, or a body field is unknown. |

## Limits

| Limit | Value |
|---|---|
| Effective tools pinned by one run | 128 |
| Identifiers per tool-selection list | 500 |
| Default high-cost threshold | `5.00` |

## Related

- [Approvals](approvals.md)
- [MCP servers](mcp-servers.md)
- [Skills](skills.md)
- [Runs](runs.md)
