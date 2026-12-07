---
type: Domain Overview
id: domain-users
title: Users
description: The Users service administers the people of a tenant over the identity provider and
  serves the signed-in person's profile, account, tenants and assistant context.
status: draft
owners:
- media-platform
resource_refs:
- stack:UsersServiceStack
- domain-layer:domain-users
sources:
- id: backend-src-users
  title: backend/src/users
  resource: ../../../backend/src/users
- id: users-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: users-seed
  title: infra/custom_resources/seed_initial_user_tenant/handler.py
  resource: ../../../infra/custom_resources/seed_initial_user_tenant/handler.py
- id: membership-store
  title: layers/shared-utilities/python/shared_utilities/membership.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership.py
- id: membership-projection
  title: layers/shared-utilities/python/shared_utilities/membership_projection.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership_projection.py
- id: deploy-config-models
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
---

# Users

## Purpose

The Users service manages the people who belong to a tenant. A tenant administrator creates,
lists, renames, enables, disables, resets and deletes users, and a platform operator lists users
across every tenant and creates users in any active tenant. The identity itself lives in the
Amazon Cognito user pool. The service also answers the identity half of the signed-in person's
own `/me` routes: profile, account security, tenant memberships, the active tenant, and the short
description of who an assistant acts as.

## Responsibilities

The service owns:

- creation, listing, reading, renaming, enabling, disabling, password reset and deletion of
  users, singly and in batches;
- the platform-wide user list and the tenant picker used when a platform operator creates a user;
- the membership row written when a user is created, and the user-list projection stored on every
  membership row;
- the profile row that holds a person's display name in a tenant;
- the signed-in person's profile, account overview, password change, tenant list and active tenant;
- erasure of the users data of a deleted tenant, including the identities of people who belong to
  no other tenant;
- the seeding of the initial administrator's membership at deployment.

It does not own:

| Concern | Owner |
|---|---|
| Settings, favorites, recent assets and saved searches of a person | [Me](../me/overview.md) |
| Teams and the membership of a person in a team | [Teams](../teams/overview.md) |
| Tenant records, tenant display names and branding, adding, suspending and removing members | [Tenants](../tenants/overview.md) |
| Resolving a person's permissions from roles, teams and grants | [Permissions](../permissions/overview.md) |
| Sign-in, token minting and request authorization | [Auth](../auth/overview.md) |
| The audit trail of the events the service publishes | [Audit](../audit/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Identity | A person's account in the Cognito user pool, keyed by its `sub`. One identity can belong to several tenants. |
| User id | The identity's `sub`. Every Users route addresses a user by it; an email address never identifies a user. |
| Membership | A person's place in one tenant, with a role of `none`, `viewer`, `editor` or `admin` and a status of `invited`, `active`, `suspended` or `removing`. See [tenancy](../../concepts/tenancy.md). |
| Active tenant | The tenant the next token of a person is minted for, recorded as a pointer on the person. |
| Lobby | The state of a person with no usable active tenant. The client shows the tenant picker. |
| Sole-tenant user | A user whose only membership is the administrator's tenant. An administrator may change the shared identity of such a user only. |
| Identity mirror | The copy of identity attributes (email, names, enabled flag, status) stored on a membership row so that the tenant user list can filter on them. See [list read model](list-read-model.md). |
| Pending user | A user whose status is `FORCE_CHANGE_PASSWORD` or `RESET_REQUIRED`. |
| Platform authority | A permission in the `platform.users` family, which a tenant administrator's `*:*` never satisfies. See [authentication and authorization](../../concepts/authentication-authorization.md). |
| Orphan | A member of a deleted tenant who has no membership in any other tenant. |

## Architecture

```mermaid
flowchart LR
    client[Web application and assistants] --> gw[API Gateway]
    gw --> api[Users API function]
    api --> table[(users table)]
    api --> cognito[Cognito user pool]
    api --> cfg[(tenant config table)]
    api --> tdisp[Tenants display API]
    api --> tms[Teams API]
    api --> bus{{Event bus}}
    tenants[Tenants service] -- TenantDeletionRequested --> bus
    bus --> dep[Deprovision worker]
    dep --> table
    dep --> cognito
    dep --> bus
    seed[Seed custom resource] --> table
    seed --> cognito
```

The diagram shows the single API function with the stores and services it calls, the worker that
reacts to a tenant deletion, and the custom resource that seeds the initial administrator.

One Lambda function serves `/users` and the identity routes under `/me`. The deprovision worker is
a separate function. See [architecture](architecture.md) and [self-service identity](self-service.md).

## Data model

The service stores records in one DynamoDB table, `users`, with the global secondary index `GSI1`.

```mermaid
erDiagram
    COGNITO_IDENTITY ||--o{ MEMBERSHIP : "belongs to tenants through"
    COGNITO_IDENTITY ||--o| ACTIVE_TENANT : "points at one tenant with"
    COGNITO_IDENTITY ||--o{ PROFILE : "has one per tenant"
    COGNITO_IDENTITY {
        string sub "stored in Cognito"
        string email
        string status
        boolean enabled
    }
    MEMBERSHIP {
        string partition_key PK "USER#{userId}"
        string sort_key "MEMBERSHIP#TENANT#{tenantId}"
        string index_partition_key "TENANT#{tenantId}"
        string index_sort_key "MEMBER#{userId}"
        string role
        string status
        string email
        string search_text
        int mirror_version
    }
    ACTIVE_TENANT {
        string partition_key PK "USER#{userId}"
        string sort_key "ACTIVE_TENANT"
        string tenant_id
    }
    PROFILE {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "PROFILE"
        string display_name
        string email
    }
```

The diagram shows that the Cognito identity is the root: it has a membership row for every tenant it
belongs to, one active-tenant pointer, and one profile row per tenant.

| Record | Key | Contents |
|---|---|---|
| Membership | `PK = USER#{userId}`, `SK = MEMBERSHIP#TENANT#{tenantId}`, `GSI1PK = TENANT#{tenantId}`, `GSI1SK = MEMBER#{userId}` | `entity_type`, `user_id`, `tenant_id`, `role`, `status`, `joined_at`, `invited_by`, `updated_at`, and the identity mirror: `email`, `given_name`, `family_name`, `enabled`, `user_status`, `created_at`, `search_text`, `mirror_version`, `identity_synced_at`. |
| Active tenant | `PK = USER#{userId}`, `SK = ACTIVE_TENANT` | `tenant_id`, `updated_at`. |
| Profile | `PK = TENANT#{tenantId}#USER#{userId}`, `SK = PROFILE` | `display_name`, `email`, `avatar_url`, `user_id`, `tenant_id`, `created_at`, `updated_at`, `entity_type = USER_PROFILE`. |

Membership and active-tenant rows are written only through the shared `MembershipStore` in
`shared_utilities.membership`. The Tenants service owns the membership lifecycle; the Users service
writes a membership when it creates a user and removes memberships when it deletes a user or a tenant.

The profile row is created when a user is created and its display name is changed by `PATCH /me`.
The table has a `ttl` attribute enabled, and no Users record sets it. The table has
point-in-time recovery and uses the default AWS-managed encryption key.

Other services read these records: the pre-token-generation trigger reads memberships and the
active-tenant pointer to mint tokens, and the Tenants service reads and writes memberships.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/users` and the identity routes under `/me` | [API](api.md) |
| Events | [Events](events.md) |
| Administration rules and errors | [Administration](administration.md) |
| Self-service rules and errors | [Self-service identity](self-service.md) |
| Shared error catalog | `layers/shared-utilities/python/shared_utilities/exceptions.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The permissions the routes require:

| Routes | Permission |
|---|---|
| `GET /users`, `GET /users/{userId}` | `users:list`, `users:read` |
| `POST /users` | `users:create` |
| `PATCH /users/{userId}`, enable, disable, reset password, batch enable, batch disable | `users:update` |
| `DELETE /users/{userId}`, batch delete | `users:delete` |
| `GET /users/global` | `platform.users:list` |
| `GET /users/available-tenants`, and creating a user in a tenant other than the caller's | `platform.users:create` |
| Every `/me` route the service serves | None. The routes are self-service and act on the caller. |

The handler repeats each check with the shared permission matcher, so a route is protected even if the edge mapping
changes. The health route `GET` `/users/health` requires `platform.observability:read`.

## Configuration

| Setting | Meaning | Default |
|---|---|---|
| `USERS_TABLE_NAME` | Name of the `users` table. Set on the API function and the deprovision worker. | Set by the stack. |
| `COGNITO_USER_POOL_ID` | The user pool the service administers. | Read from the platform's parameter store. |
| `TENANTS_TABLE_NAME` | Name of the tenant config table. The service reads it to check a tenant's existence and status and to list active tenants. | Derived from the resource prefix and environment. |
| `PLATFORM_API_BASE_URL` | Root of the shared API, used for signed calls to Teams and Tenants. | Read from the platform's parameter store. |
| `deploy_users_api`, `deploy_me_api` | Stack properties that omit the Users API function or the Me API function. | `true` for both. |
| `audit.cloudwatch_logs_retention_days` | Retention of the log groups of the service's functions. | Required, 0 to 2555 days. |

The stack also deploys the Me service. Its configuration is described in [Me](../me/overview.md).

## Dependencies

| Calls | For |
|---|---|
| Cognito user pool | Creating, reading, updating, enabling, disabling, resetting and deleting identities, and `ChangePassword` with the caller's token. |
| Tenant config table | Reading a tenant's status, and scanning for active tenants. Read only. |
| Tenants display API | Names, logos and availability of tenants for the tenant routes. |
| Teams API | Team names for `GET /me`. |
| EventBridge | Publishing the events listed in [events](events.md). |

| Called by | For |
|---|---|
| The web application | Every user-facing operation. |
| Assistants through the gateway | `GET /me/assistant-context`. |
| The pre-token-generation trigger and the Tenants service | Reading the membership and active-tenant rows the service writes. |

## Security and tenancy

- Every administration route scopes reads and writes to the caller's tenant. Tenant isolation rests
  on the membership row, not on the identity's `custom:tenant_id` attribute, because one identity
  can belong to many tenants and the attribute is a single value.
- A user that is not a member of the caller's tenant is indistinguishable from an unknown user:
  both answer `NOT_FOUND`. The service never reveals that an identity exists in another tenant.
- Changing the shared identity (rename, enable, disable, reset, delete) is allowed only for a
  sole-tenant user. Otherwise the route answers `MULTI_TENANT_IDENTITY`.
- An administrator cannot delete or disable their own account (`SELF_TARGET`).
- Cross-tenant operations need a `platform.users` permission, which a tenant `*:*` does not satisfy.
- The `/me` routes require a signed-in person. An API-key or service principal is refused, with one
  exception: `GET /me/assistant-context` accepts the gateway service principal acting for a user.
- Passwords are accepted as secret strings, so logging a request never writes them. The API function
  does not log the incoming event, because it carries bearer tokens and identity data. The API
  Gateway stage does not trace request and response bodies for `/me`.
- The API function can administer identities in the one user pool, read and write the `users`
  table, and read the tenant config table. It reaches Teams and Tenants only through the signed
  API, with the `users-service` identity.
- The deprovision worker holds `AdminDeleteUser` and `ListUsers` on the user pool.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Page size, tenant user list | Default 50, maximum 100 | [Administration](administration.md) |
| Page size, global user list | Default 50, maximum 60 | [Administration](administration.md) |
| Users per batch request | 1 to 100 | [Administration](administration.md) |
| Email address | 5 to 254 characters | [Administration](administration.md) |
| Given name, family name | 100 characters each | [Administration](administration.md) |
| Display name | 1 to 64 characters | [Self-service identity](self-service.md) |
| New password | At least 8 characters | [Self-service identity](self-service.md) |
| Rows repaired per list request | 100 | [List read model](list-read-model.md) |
| Pending row re-check interval | 300 seconds | [List read model](list-read-model.md) |
| API function | 512 MB, 35 seconds | |

## Operations

- The deprovision worker has a dead-letter queue with a depth alarm on the platform alarm topic.
  Both an undeliverable event and a function error after two asynchronous retries land in it.
- The deprovision worker records the metrics `TenantMembershipsErased`, `OrphanedPrincipalsErased`,
  `TenantErasureSkipped` and `TenantErasureRefusedDefault`.
- The API function records one count per self-service route: `GetProfile`, `UpdateProfile`,
  `GetAccount`, `ChangePassword`, `GetMyTenants`, `GetActiveTenant`, `SetActiveTenant` and
  `GetAssistantContext`.
- `GET` `/users/health` probes the `users` table and reports what it checked.
- Operating procedures are in `openwiki/runbooks/runbook-operations.md`.

## Related

- [Administration](administration.md)
- [List read model](list-read-model.md)
- [Self-service identity](self-service.md)
- [Tenant deprovisioning](deprovisioning.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Me](../me/overview.md)
- [Tenants](../tenants/overview.md)
- [Teams](../teams/overview.md)
- [Tenancy](../../concepts/tenancy.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
