---
type: Domain Topic
title: Teams agents service routes
description: The service-only read routes that the agents service calls instead of reading the teams table, and how they are authorized.
status: draft
owners:
- media-platform
sources:
- id: teams-guard
  title: backend/src/teams/api/agents_service_guard.py
  resource: ../../../backend/src/teams/api/agents_service_guard.py
- id: teams-agents-routes
  title: backend/src/teams/api/routes/agents_team_keys.py
  resource: ../../../backend/src/teams/api/routes/agents_team_keys.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
- id: team-keys-contract
  title: contracts/teams/team-keys.schema.json
  resource: ../../../contracts/teams/team-keys.schema.json
---

# Teams agents service routes

## Overview

`GET /teams/<team_id>/member-ids`, `POST /teams/keep-existing` and
`GET /teams/<team_id>/admin-check` serve the [agents service](../agents/overview.md). The agents
service calls them instead of reading the teams table. The routes run in the Teams API function
and are reached through the same `/teams/{proxy+}` resource as every other route.

## Rules and behaviour

1. The agents API signs the request with SigV4 and sends `X-Source-Service: agents-api` and
   `X-Tenant-ID`.
2. The custom authorizer's IAM strategy takes the service and tenant from those headers and
   accepts the route when the service's capability ceiling holds the route's permission. The
   `agents-api` ceiling holds `teams:list`, `teams:read` and `teams.members:list`, which covers
   `POST /teams/keep-existing`, `GET /teams/<team_id>/admin-check` and
   `GET /teams/<team_id>/member-ids`. The `collections-service` and `pipelines-api` ceilings hold
   `teams:read`, so those services reach `admin-check`.
   The authorizer also maps `teams:read` to `GET /teams/<team_id>` and
   `GET /teams/<team_id>/admins`. Those two routes refuse `agents-api`, `collections-service`
   and `pipelines-api` with a 403 (`refuse_scoped_service_callers`), so for these callers
   `teams:read` opens `admin-check` alone.
3. The handler then requires an IAM-authenticated service context. The principal must be
   `agents-api`, or `collections-service` or `pipelines-api` for
   `GET /teams/<team_id>/admin-check` only. Any other service route from `collections-service`
   or `pipelines-api` is a 403. The authorizer's tenant must be non-empty and
   equal the declared `tenantId`. The route then reads the tenant from the installed service
   context, never from the request.
4. The `agents-interceptor` principal was removed. It had no seeded ceiling and no
   caller, and the handler now refuses it on every route.

The declared `tenantId` is a query parameter, or a field of the JSON body on
`POST /teams/keep-existing`. The service identity is the one the caller's verified proof is bound to, selected with
`X-Source-Service`. The authorizer also verifies a caller proof that binds `agents-api` to its role,
and it refuses a service call that carries no proof (`CALLER_PROOF_REQUIRED`) (see
[authentication and authorization](../../concepts/authentication-authorization.md)).

## Interfaces

| Route | Behaviour |
|---|---|
| `POST /teams/keep-existing` | Body `tenantId` and `teamIds` (at most 200). Returns `{teams: [{teamId, teamName}]}` for the identifiers that have a team row in the tenant. A deleted team keeps its row and is kept. |
| `GET /teams/<team_id>/member-ids` | Returns member user identifiers, paged by `cursor`. `pageSize` defaults to 50 and is capped at 50. The identifiers are returned without case conversion. |
| `GET /teams/<team_id>/admin-check` | Query `userId`. Returns `{teamId, userId, isAdmin}`, where `isAdmin` is true when the administrator row exists. The agents service calls it for team-admin authority over team skills and team MCP servers, and fails closed with a 503 when it cannot get an answer. Collections calls it to decide whether a user is `admin` or `member` of each team in their token. Pipelines calls it to decide who may run a pipeline as a team. |

The request and response shapes are in [API](api.md). The table keys the answers are derived
from are defined in `contracts/teams/team-keys.schema.json`. The agents service reads no Teams
table row.

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | The caller is not an IAM-authenticated `agents-api` principal (or `collections-service` or `pipelines-api` on `admin-check`), the Collections or Pipelines service calls another route, `agents-api`, `collections-service` or `pipelines-api` calls `GET /teams/<team_id>` or `GET /teams/<team_id>/admins`, or the authorizer's tenant differs from the declared `tenantId`. |
| `VALIDATION_ERROR` | 400 | The `tenantId` parameter is missing. |

## Related

- [Overview](overview.md)
- [API](api.md)
