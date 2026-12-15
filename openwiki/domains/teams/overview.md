---
type: Domain Overview
id: domain-teams
title: Teams
description: The Teams service records a tenant's teams, their members and per-team administrators.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-teams
sources:
- id: backend-src-teams
  title: backend/src/teams
  resource: ../../../backend/src/teams
- id: teams-stack
  title: infra/stacks/teams_service_stack.py
  resource: ../../../infra/stacks/teams_service_stack.py
- id: teams-construct
  title: infra/constructs/domain/teams_service.py
  resource: ../../../infra/constructs/domain/teams_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: team-keys-contract
  title: contracts/teams/team-keys.schema.json
  resource: ../../../contracts/teams/team-keys.schema.json
---

# Teams

## Purpose

The Teams service is the system of record for the teams of a tenant. A team is a named group of
the tenant's members. The service creates, updates, soft-deletes and restores teams, manages
their members and per-team administrators, and keeps the per-member list of active team
identifiers that the token issuer reads. Other services use that data to share content with a
team, to expand a team to its members, and to decide who may administer a team.

## Responsibilities

The service owns:

- team records: name, description, department, visibility and assigned permission-set
  identifiers;
- team membership, including the member counter of each team;
- per-team administrator grants;
- the per-member projection of active team identifiers, written in the same transaction as every
  membership change;
- the team lifecycle: soft deletion, restoration and the erasure of a deleted tenant's teams;
- the read routes that the agents service calls instead of reading the teams table.

It does not own:

| Concern | Owner |
|---|---|
| Which permissions a team grants | [Permissions](../permissions/overview.md), which stores permission-set assignments and the resolved permissions of each team |
| Tenant membership, roles and user profiles | [Users](../users/overview.md) and [Tenants](../tenants/overview.md) |
| Building access tokens, including the `custom:teams` claim | [Auth](../auth/overview.md) |
| The decision that a tenant must keep an active administrator | The shared tenant-administrator directory in `layers/shared-utilities/python/shared_utilities/tenant_admins.py`, which Teams calls |
| Team quotas and invitations | No service. The authorizer maps `teams/*/quotas` and `teams/*/invitations`, but the Teams API serves no such routes. |

## Key concepts

| Term | Meaning |
|---|---|
| Team | A named group of tenant members, identified by `team_<hex>`. Teams exist only inside one tenant. |
| Visibility | `public` or `private`. The service stores the value and filters on it in list requests; it enforces no access rule from it. |
| Active team, deleted team | A team with `status` `active`, and a soft-deleted team with `status` `deleted`. See [lifecycle](lifecycle.md). |
| Member | A user listed under a team. Only members of the tenant can be added. |
| Per-team administrator | A user holding an administrator grant for one team. The grant is a record, not a role. |
| Tenant administrator | A caller who holds `teams:update`, normally through the tenant-wide `*:*` grant. |
| Member's-teams projection | One record per user that lists the identifiers of the user's active teams in the tenant. |
| Service caller | The agents service, calling the service-only read routes with an IAM-signed request. |

The terms tenant, request context and permission are defined in
[tenancy](../../concepts/tenancy.md) and
[authentication and authorization](../../concepts/authentication-authorization.md).

## Architecture

```mermaid
flowchart LR
    users[Users and the web application] --> gw[API Gateway]
    agents[Agents service] -- IAM-signed --> gw
    gw --> auth[Custom authorizer]
    gw --> api[Teams API function]
    api --> table[(teams table)]
    api --> bus{{Event bus}}
    api -- reads membership --> usersTable[(users table)]
    api -- last-admin reads --> permTable[(permissions table)]
    api -- lists users --> usersApi[Users API]
    bus -- TenantDeletionRequested --> worker[Deprovision worker]
    worker --> table
    worker --> bus
    pretoken[Token issuer] -- reads projection --> table
```

The diagram shows the single API function, the one table the service owns, the read-only
tables and API it consults, the worker that erases a deleted tenant's data, and the token issuer
that reads the member's-teams projection.

One Lambda function serves every route under `/teams`, and one worker reacts to tenant deletion.
See [architecture](architecture.md).

## Data model

The service stores everything in one DynamoDB table, `teams`, keyed by tenant. Every partition
key begins with `TENANT#{tenantId}`.

```mermaid
erDiagram
    TEAM ||--o{ MEMBER : has
    TEAM ||--o{ TEAM_ADMIN : "is administered by"
    USER_TEAMS }o--o{ TEAM : "lists the active"
    TEAM {
        string partition_key PK "TENANT#{tenantId}#TEAM#{teamId}"
        string sort_key "METADATA"
        string name
        string visibility
        string status
        int member_count
        int version
        number ttl
    }
    MEMBER {
        string partition_key PK "TENANT#{tenantId}#TEAM#{teamId}"
        string sort_key "MEMBER#{userId}"
        string email
        string added_by
    }
    TEAM_ADMIN {
        string partition_key PK "TENANT#{tenantId}#TEAM#{teamId}"
        string sort_key "ADMIN#{userId}"
        string granted_by
    }
    USER_TEAMS {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "TEAMS"
        set team_ids
    }
```

The diagram shows the four record types: a team row, its member rows and administrator rows in
the team's partition, and the per-user projection that lists the user's active teams.

| Record | Keys | Fields |
|---|---|---|
| Team | `PK=TENANT#{tenantId}#TEAM#{teamId}`, `SK=METADATA`; `GSI1PK=TENANT#{tenantId}#TEAMS`, `GSI1SK=TEAM#{teamId}` | `tenant_id`, `team_id`, `name`, `description`, `department`, `visibility`, `assigned_permission_sets`, `member_count`, `status`, `created_at`, `created_by`, `updated_at`, `updated_by`, `version`; once deleted, `deleted_at`, `deleted_by`, `scheduled_purge_at`, `ttl` |
| Member | `SK=MEMBER#{userId}` in the team's partition; `GSI1PK=TENANT#{tenantId}#USER#{userId}`, `GSI1SK=TEAM#{teamId}` | `tenant_id`, `team_id`, `user_id`, `email`, `given_name`, `family_name`, `added_at`, `added_by` |
| Team administrator | `SK=ADMIN#{userId}` in the team's partition | `entity_type` (`TEAM_ADMIN`), `tenant_id`, `team_id`, `user_id`, `granted_by`, `granted_at` |
| Member's-teams projection | `PK=TENANT#{tenantId}#USER#{userId}`, `SK=TEAMS`; `GSI1PK=TENANT#{tenantId}#USER_TEAMS`, `GSI1SK=USER#{userId}` | `team_ids` (string set), `tenant_id`, `user_id` |

Rules that govern the records:

- Creating a team writes the team row only if no row with that key exists. A key collision raises
  `CONFLICT`.
- Adding a member is one transaction that writes the member row only if it is absent, increments
  `member_count`, and adds the team identifier to the member's projection. A repeated add finds
  the row and returns the existing member without changing the counter.
- Removing a member is one transaction that deletes the member row only if it exists, decrements
  `member_count` only while it is above zero, and removes the team identifier from the projection.
  Removing someone who is not a member changes nothing. When the row exists but the counter is
  already zero, the service deletes the row and the projection entry in separate writes and leaves
  the counter unchanged.
- Updates to a team row increment `version` and set `updated_at` and `updated_by`. The update
  condition is that the row exists.
- Deleting a team sets `status` to `deleted`, records the deletion, schedules the purge 90 days
  later, sets the DynamoDB time-to-live attribute `ttl` to the same moment, and removes the team
  from the projection of every member. Member and administrator rows remain. Restoring clears the
  four deletion attributes, sets `status` to `active`, and adds the team back to every member's
  projection.
- When DynamoDB expires a deleted team's `ttl`, only the team row disappears. The member and
  administrator rows remain in the partition. Tenant erasure finds teams through their team
  rows, so it does not remove those orphaned rows.
- Teams does not copy the identifiers of assigned permission sets into any other service. The
  authoritative assignment of permission sets to a team is stored by the Permissions service; the
  `assigned_permission_sets` list on the team row is descriptive data that the Teams API stores
  and returns.

The service has these readers beside itself:

| Reader | What it reads |
|---|---|
| Token issuer (`backend/src/auth/pre_token_gen/handler.py`) | The projection row, to build the `custom:teams` claim of the access token. |
| Agents service | The team row (existence and name) and the administrator row, through the contract in `contracts/teams/team-keys.schema.json`. |
| Tenants and Permissions | The team rows, to count a tenant's active teams and to apply the last-administrator rule. |

Access to the table is read-write for the Teams functions, and read-only for the other services.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/teams` | [API](api.md) |
| Events | [Events](events.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |
| Error codes | The table below, and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |

### Routes

| Route group | Behaviour |
|---|---|
| Teams: `GET /teams`, `POST /teams`, `GET /teams/<team_id>`, `PATCH /teams/<team_id>`, `DELETE /teams/<team_id>`, `POST /teams/<team_id>/restore`, `PATCH /teams/<team_id>/permission-sets` | Create, read, list, update, soft-delete and restore teams, and replace a team's permission-set list. |
| Members: `GET /teams/<team_id>/members`, `POST /teams/<team_id>/members`, `DELETE /teams/<team_id>/members/<member_id>` | List, add and remove members. |
| Administrators: `GET /teams/<team_id>/admins`, `POST /teams/<team_id>/admins`, `DELETE /teams/<team_id>/admins/<user_id>` | List, grant and revoke per-team administrator grants. |
| User picker: `GET /teams/available-users` | List the tenant's users who can be added to a team. |
| Agents service reads: `GET /teams/<team_id>/member-ids`, `POST /teams/keep-existing`, `GET /teams/<team_id>/admin-check` | Service-only reads; see [agents service routes](agents-service-routes.md). |

The service also serves `GET` `/teams/health`, a dependency self-test that describes the teams
table. It needs `platform.observability:read`.

### Permissions

| Route | Permission |
|---|---|
| `GET /teams`, `POST /teams/keep-existing` | `teams:list` |
| `POST /teams` | `teams:create` |
| `GET /teams/<team_id>`, `GET /teams/<team_id>/admins`, `GET /teams/<team_id>/admin-check`, `GET /teams/available-users` | `teams:read` |
| `PATCH /teams/<team_id>`, `PATCH /teams/<team_id>/permission-sets`, `POST /teams/<team_id>/restore`, `POST /teams/<team_id>/admins`, `DELETE /teams/<team_id>/admins/<user_id>` | `teams:update` |
| `DELETE /teams/<team_id>` | `teams:delete` |
| `GET /teams/<team_id>/members`, `GET /teams/<team_id>/member-ids` | `teams.members:list` |
| `POST /teams/<team_id>/members` | `teams.members:add` |
| `DELETE /teams/<team_id>/members/<member_id>` | `teams.members:remove` |
| `GET` `/teams/health` | `platform.observability:read` |

`GET /teams/available-users` has no entry of its own in the route table and resolves through the
`teams/*` entry for `GET`.

Two checks run inside the handlers in addition to the permission at the edge:

- **Team update.** `PATCH /teams/<team_id>` proceeds when the caller holds `teams:update` or holds
  an administrator grant for that team. Otherwise it raises `FORBIDDEN`. The edge requires
  `teams:update` for this route before the handler runs.
- **Administrator grants.** Listing, granting and revoking administrator grants requires
  `teams:update`, checked again in the handler, so that a per-team administrator cannot create
  further administrators. Granting and revoking raise `NOT_FOUND` for an unknown team. Granting
  and revoking are idempotent.

### Request rules

| Route | Rules |
|---|---|
| `POST /teams` | `name` has 1 to 255 characters. `description` has at most 2000 and `department` at most 255. `visibility` is `public` (default) or `private`. `assignedPermissionSets` holds at most 25 identifiers. The service generates the team identifier. The caller becomes the first member. |
| `PATCH /teams/<team_id>` | Any of `name`, `description`, `department`, `visibility` and `assignedPermissionSets`, with the same limits. A request that changes nothing returns the team unchanged and publishes no event. |
| `PATCH /teams/<team_id>/permission-sets` | `permissionSetIds` replaces the list; at most 25 identifiers. |
| `GET /teams` | `pageSize` from 1 to 100 (default 50), `cursor`, `includeDeleted` (`true` to include deleted teams), `visibility`, and `memberId` (at most 128 characters). With `memberId`, the response lists that user's active teams in one page and ignores the other parameters. |
| `GET /teams/<team_id>/members` | `pageSize` from 1 to 100 (default 50) and `cursor`. A member whose email and names are all blank is completed from the Users API at read time. |
| `POST /teams/<team_id>/members` | `userId` is required. When `email` is absent, the route looks the user up in the Users API and fills email and names. The user must hold a membership of the tenant, in any status. The team must be active. |
| `DELETE /teams/<team_id>/members/<member_id>` | Refused with `CANNOT_REMOVE_LAST_ADMIN` when the removal would leave the tenant without an active administrator. |
| `DELETE /teams/<team_id>` | Deleting an already deleted team returns it unchanged. Refused with `CANNOT_REMOVE_LAST_ADMIN` when the deletion would leave the tenant without an active administrator. |
| `POST /teams/<team_id>/restore` | Refused with `VALIDATION_ERROR` when the team is not deleted. |

List and member responses use the standard paginated envelope with camelCase keys. The create
response carries `creatorMembershipFailed: true` when the team was created but adding the creator
as a member failed.

### Errors

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | A field violates a limit above; `userId` is not a member of the tenant; the team is not deleted on restore; `tenantId` is missing on an agents service route. |
| `FORBIDDEN` | 403 | A per-team update by a caller with neither `teams:update` nor an administrator grant for the team; an administrator-grant route without `teams:update`; an agents service route called by any other identity. |
| `NOT_FOUND` | 404 | The team does not exist in the tenant, the team is deleted and a member is added, or the team row disappears between the read and the write of an update. |
| `CONFLICT` | 409 | A team row with the generated identifier already exists. |
| `CANNOT_REMOVE_LAST_ADMIN` | 409 | A member removal or a team deletion would leave the tenant without an active administrator. |

The administrator lookup behind `CANNOT_REMOVE_LAST_ADMIN` counts administrators from roles, teams
and direct grants, and counts only active memberships and active teams.

## Configuration

| Setting | Where | Value |
|---|---|---|
| `TEAMS_TABLE_NAME` | API and worker environment | The `teams` table name. |
| `USERS_TABLE_NAME` | API environment | The users table, read for tenant membership and for the last-administrator rule. |
| `PERMISSIONS_TABLE_NAME` | API environment | The permissions table, read for the last-administrator rule. |
| `EVENT_BUS_NAME` | API and worker environment | The bus that receives team events and the erasure acknowledgement. The Lambda factory injects it. |
| `PLATFORM_API_BASE_URL` | API environment | The base URL of the platform API, from which the service calls the Users API. |
| `AGENTS_INTERCEPTOR_ROLE_NAME` | API environment | When non-empty, the `agents-interceptor` principal may call `POST /teams/keep-existing`. The stack sets it to `{prefix}-{environment}-agents-gateway-interceptor`. |

The service defines no block in the deployment configuration (`infra/config/models/yaml_models.py`).
The default tenant's `default_teams` setting belongs to the Auth service and is not read by Teams.

The soft-delete retention of 90 days is a constant in `backend/src/teams/infra/repositories.py`,
not a setting.

## Dependencies

| Calls | For |
|---|---|
| Users API (`GET /users`, IAM-signed with `X-Source-Service: TeamsService`) | The member picker and the profile fields of members. |
| Users table | Tenant membership (`GetItem`) and the list of the tenant's memberships for the last-administrator rule. |
| Permissions table | The permission sets and assignments that decide who holds `*:*`. |
| EventBridge | Publishing team events and the erasure acknowledgement. |

| Called by | For |
|---|---|
| The web application | Every user-facing team operation. |
| Users service | `GET /teams`, including the `memberId` filter, for the team names of a profile and the team picker. |
| Collections, Assets and Nodes services | `GET /teams` for pickers. Collections also calls `GET /teams/<team_id>/admin-check` to decide a user's role in each team of their token. |
| Notifications service | `GET /teams/<team_id>/members`, to expand a team mention. |
| Agents service | The service-only routes; it also reads the team and administrator rows directly. |
| Token issuer | The projection row of the user. |
| Tenants and Permissions services | Read-only table access for team counts and for the last-administrator rule. |

The Users API list reads at most ten pages of 100 users. A tenant with more users receives a
truncated list in the picker and in profile enrichment. When the Users API is unreachable, the
list is empty.

## Security and tenancy

- Every partition key starts with the tenant identifier, and every repository call is scoped to
  the tenant of the request context. A route never takes the tenant from a request body.
- A tenant's members, and only they, can be added to its teams. A suspended member keeps team
  rows, which grant nothing while the membership is not active, because the token issuer issues
  no tenant claims for it.
- The agents service routes accept only an IAM-signed service caller. See
  [agents service routes](agents-service-routes.md).
- The table uses DynamoDB's default encryption and on-demand billing. The service stores user
  identifiers, email addresses and names of members.
- The API function may read the users table and the permissions table's indexes, may read and
  write the teams table, may call `GET /users`, and may publish to the application event bus. The
  worker may read and write the teams table and publish to the bus.
- A tenant erased by the cascade loses the teams that still have a team row, their members and
  administrator grants, and the projections. Rows orphaned by an expired `ttl` are not reached.
- The Users API call carries the identity `teams-service`, whose capability ceiling holds
  `users:list` and `users:read`.
  The `default` tenant is never erased.

## Limits

| Limit | Value |
|---|---|
| Team name | 1 to 255 characters |
| Description | 2000 characters |
| Department | 255 characters |
| Permission sets per team | 25 |
| Page size, teams and members | 1 to 100, default 50 |
| Page size, member identifiers for the agents service | 50 |
| Team identifiers per `keep-existing` request | 200 |
| Soft-delete retention | 90 days |
| Users read per call to the Users API | 1,000 (ten pages of 100) |
| Timeout of one Users API request | 10 seconds |

List requests apply the visibility and status filters after DynamoDB reads a page of at most
`pageSize` items, so a page can hold fewer items than `pageSize` while `hasMore` is true.

## Operations

- The deprovision worker has a dead-letter queue, `teams-deprovision-tenant-worker`, with an alarm
  on the age of its oldest message, published to the platform alarm topic.
- The worker emits the metrics `TenantTeamsErased` (teams deleted), `TenantTeamErasureSkipped`
  (the event carried no tenant) and `TenantTeamErasureRefusedDefault` (the event named the
  `default` tenant).
- The `GET` `/teams/health` route reports whether the teams table is reachable.
- The Permissions service consumes `TeamMemberAdded`, `TeamMemberRemoved`,
  `TeamPermissionsUpdated` and `TeamDeleted` through a rule whose worker records an
  `UnhandledRoutedEvent` metric and takes no other action on them.

## Related

- [Lifecycle](lifecycle.md)
- [Agents service routes](agents-service-routes.md)
- [API](api.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Permissions](../permissions/overview.md)
- [Tenants](../tenants/overview.md)
- [Users](../users/overview.md)
- [Agents](../agents/overview.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Tenancy](../../concepts/tenancy.md)
