---
type: Domain Overview
id: domain-tenants
title: Tenants
description: The Tenants service owns the tenant record, its lifecycle, its members and invitations, and the platform's delegation of tenant settings.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-tenants
sources:
- id: backend-src-tenants
  title: backend/src/tenants
  resource: ../../../backend/src/tenants
- id: tenants-stack
  title: infra/stacks/tenants_service_stack.py
  resource: ../../../infra/stacks/tenants_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: tenants-constants
  title: infra/constants/_services/tenants.py
  resource: ../../../infra/constants/_services/tenants.py
- id: shared-membership
  title: layers/shared-utilities/python/shared_utilities/membership.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership.py
- id: shared-tenant-admins
  title: layers/shared-utilities/python/shared_utilities/tenant_admins.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/tenant_admins.py
---

# Tenants

## Purpose

The Tenants service is the system of record for tenants in Media Lake. A tenant is the unit of
isolation: every asset, team, permission set and other record belongs to one. The service stores
each tenant's name, status, limits, settings and branding, moves a tenant through its
lifecycle, manages who belongs to it, and records which tenant settings a tenant administrator
may change.

## Responsibilities

The service owns:

- the tenant record and its lifecycle: create, rename, deactivate, suspend, reactivate and delete;
- tenant limits, settings and branding;
- tenant memberships: adding, listing, suspending, reactivating, changing the role of and
  removing a member, and the rule that a tenant keeps an active administrator;
- email invitations and their acceptance;
- the delegation posture of each tenant-configurable capability;
- the presentational identity of a tenant (name, default flag, branding, availability) for
  surfaces that must not read the whole record;
- the tenant summary shown on the platform administration dashboard;
- the events that announce tenant and membership changes, including the deletion request that
  starts the cross-domain erasure.

It does not own:

| Concern | Owner |
|---|---|
| Creating the first administrator, seeding permission sets and the tenant's seeded resources after `TenantCreated` | [Permissions](../permissions/overview.md) |
| Permission sets, assignments and the tokens that carry them | [Permissions](../permissions/overview.md) and [Auth](../auth/overview.md) |
| Users, their identity records and the users list | [Users](../users/overview.md) |
| Teams and team membership | [Teams](../teams/overview.md) |
| Erasing each domain's tenant data on deletion | Every domain that stores tenant-scoped data, each reacting to `TenantDeletionRequested` |
| Enforcing tenant limits and settings | The services that read them; this service only stores the values |

## Key concepts

| Term | Meaning |
|---|---|
| Tenant | An isolated customer space with an identifier of the form `tnt_` followed by 16 hexadecimal characters. |
| Default tenant | The tenant with `is_default` set. It can be neither deactivated, suspended nor deleted. |
| Tenant status | `provisioning`, `active`, `inactive`, `suspended` or `deleted`. A new tenant is `provisioning` until its content indexes exist. See [lifecycle](lifecycle.md). |
| Platform actor | A caller who holds an explicit `platform.*` scope. A tenant administrator's `*:*` never satisfies a `platform.*` scope. |
| Tenant administrator | A member who holds `*:*` in the tenant through a role, a team or a direct grant. |
| Membership | One user's relationship to one tenant, with a role and a status. See [membership](membership.md). |
| Member role | `none`, `viewer`, `editor` or `admin`. The role `none` gives access only through teams and direct grants. |
| Membership status | `invited`, `active`, `suspended` or `removing`. Only an `active` membership receives tenant claims in a token. |
| Invitation | A pending offer, addressed to an email, to join a tenant with a role. |
| Active tenant | The tenant a user's next token is minted for, stored as a pointer on the user. |
| Delegation posture | `delegated`, `reserved` or `forced`: whether a tenant administrator may change a capability. See [delegation](delegation.md). |
| Capability | A named tenant-configurable area, such as `branding` or `limits`, that carries a delegation posture. |

Tenant isolation as a whole is described in [Tenant scoping](../../concepts/tenancy.md).

## Architecture

```mermaid
flowchart LR
    admin[Platform and tenant administrators] --> gw[API Gateway]
    invitee[Invited person] --> gw
    me[Tenant switcher routes] -- display reads --> gw
    gw --> api[Tenants API function]
    api --> config[(Config table)]
    api --> usersTable[(Users table)]
    api -. reads .-> teams[(Teams table)]
    api -. reads .-> perms[(Permissions table)]
    api -. reads .-> cognito[Cognito user pool]
    api --> bus{{Event bus}}
    bus --> perm[Permissions provisioning]
    bus --> erase[Erasure workers in other domains]
```

The diagram shows the callers of the single Tenants API function, the tables it writes and reads,
and the event bus through which other domains provision and erase tenant data.

One Lambda function serves every route. A second function, the activation worker, reads `ContentIndexReconciled` from a queue and moves a `provisioning` tenant to `active`. See
[architecture](architecture.md).

## Data model

```mermaid
erDiagram
    TENANT ||--o{ DELEGATION_CONTROL : has
    TENANT ||--o{ INVITATION : issues
    INVITATION ||--|| INVITATION_TOKEN : "found by"
    TENANT ||--o{ MEMBERSHIP : has
    USER ||--o{ MEMBERSHIP : holds
    USER ||--o| ACTIVE_TENANT : points
    TENANT {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "CONFIG"
        string name
        string status
        boolean is_default
        stringset provisioning_done
        map limits
        map settings
        map branding
    }
    DELEGATION_CONTROL {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "DELEGATION#{capability}"
        string posture
        boolean forced_value
    }
    INVITATION {
        string partition_key PK "TENANT#{tenantId}"
        string sort_key "INVITE#{email}"
        string role
        string status
        string expires_at
    }
    INVITATION_TOKEN {
        string partition_key PK "INVITE_TOKEN#{token}"
        string sort_key "INVITE"
        string tenant_id
        string email
    }
    MEMBERSHIP {
        string partition_key PK "USER#{userId}"
        string sort_key "MEMBERSHIP#TENANT#{tenantId}"
        string index_key "GSI1 TENANT#{tenantId} / MEMBER#{userId}"
        string role
        string status
    }
    ACTIVE_TENANT {
        string partition_key PK "USER#{userId}"
        string sort_key "ACTIVE_TENANT"
        string tenant_id
    }
```

The diagram shows the records the service writes: the tenant, its delegation postures and its
invitations in the Config table, and the memberships and active-tenant pointers in the Users
table.

| Record | Table | Written by |
|---|---|---|
| Tenant, `SK` `CONFIG` | Config | This service for every create, update and status change. The permissions provisioning worker backfills missing default settings and limits on the same row, and a deployment seed writes the default tenant. |
| Delegation posture, `SK` `DELEGATION#{capability}` | Config | This service; the provisioning worker writes the defaults for a new tenant. |
| Invitation, `SK` `INVITE#{email}` and its token pointer | Config | This service only. |
| Membership and active-tenant pointer | Users | The shared membership store, called by this service and by other domains. |

Memberships and the active-tenant pointer are written only through
`shared_utilities.membership`, whose ownership belongs to this domain; a guardrail test rejects
other writers. The Teams table and the Permissions table are read, never written. Other services
read the tenant record: the token pre-generation Lambda reads its `status`, and the `/me` tenant
routes read display data through the display routes.

Retention: a tenant record is deleted by `DELETE /tenants/{tenantId}` together with its
delegation postures. Invitation rows are never deleted by this service; see
[membership](membership.md). Details of the keys, attributes and deletion are in
[architecture](architecture.md#stores).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/tenants` and `/invitations/accept` | [API](api.md) |
| Events | [Events](events.md) |
| Tenant lifecycle | [Lifecycle](lifecycle.md) |
| Members and invitations | [Membership](membership.md) |
| Capability delegation | [Delegation](delegation.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The edge maps each route to one permission:

| Routes | Permission at the edge | In-handler check |
|---|---|---|
| `GET /tenants`, `GET /tenants/{tenantId}`, `GET /tenants/{tenantId}/summary`, `GET /tenants/{tenantId}/delegation` | `platform.tenants:read` | `summary` also checks `platform.tenants:read`. |
| `POST /tenants` | `platform.tenants:create` | None. |
| `PATCH /tenants/{tenantId}`, `PATCH /tenants/{tenantId}/limits`, `PATCH /tenants/{tenantId}/settings`, `PATCH /tenants/{tenantId}/branding`, the deactivate, suspend and reactivate routes, `PUT /tenants/{tenantId}/delegation/{capability}` | `platform.tenants:update` | The `limits`, `settings` and `branding` routes also pass the delegation gate; the settings route checks the delegation capability that keeps its stored name `features`. |
| `DELETE /tenants/{tenantId}` | `platform.tenants:delete` | Default-tenant, status and confirmation checks. |
| `GET /tenants/displays`, `GET /tenants/{tenantId}/display` | `tenants.display:read` | None. |
| `GET /tenants/{tenantId}/settings` | `tenants.settings:read` | None. |
| `GET /tenants/member-settings` | None (any signed-in member) | The tenant is the caller's active tenant from the request context; the route takes no tenant id and ignores any tenant value in the path, query or headers. It answers `404` when the context has no tenant or the tenant row is missing. The body holds `tenantId` and `apiKeysEnabled` only, so a screen can hide the API keys entry points. |
| Member routes | `members:read` or `members:write` | `platform.members:read` or `platform.members:write`, or the tenant scope in the caller's own tenant. |
| Invitation routes | `members:read` or `members:write` | `platform.members:write`, or `members:invite` in the caller's own tenant. |
| `POST /invitations/accept` | None | The invitation token and the caller's email. |
| `GET` `/tenants/health` | `platform.observability:read` | None. |

The `/tenants/health` route is the deep dependency probe shared by the domains. It checks that
the Config table is reachable through `TENANTS_TABLE_NAME` and is not part of the API reference.

Error codes that the service returns:

| Code | Status | Condition |
|---|---|---|
| `CANNOT_DELETE_DEFAULT_TENANT` | 409 | Delete, deactivate, suspend or reactivate of the default tenant. |
| `TENANT_NOT_INACTIVE` | 409 | Delete of a tenant whose status is not `inactive`. |
| `INVALID_TENANT_STATE_TRANSITION` | 409 | A deactivate, suspend or reactivate the status does not allow. |
| `DELETE_CONFIRMATION_REQUIRED` | 400 | `confirm` or `confirmErasure` is not `true`. |
| `DELETE_CONFIRMATION_MISMATCH` | 400 | `confirmTenantId` differs from the tenant in the path. |
| `DELEGATION_DENIED` | 403 | A caller who is not a platform actor changes a reserved or forced capability. Not reachable through the current edge mapping. |
| `VALIDATION_ERROR` | 400 | A delegation posture the capability does not allow. |
| `ALREADY_A_MEMBER` | 409 | The user already has a membership in the tenant. |
| `NOT_A_MEMBER` | 404 | Reactivating a user with no membership. Role change, suspend and remove answer 404 `NOT_FOUND`. |
| `MEMBERSHIP_NOT_ACTIVE` | 409 | A member suspend needs an `active` membership; a member reactivate needs a `suspended` one. |
| `SELF_TARGET` | 409 | A member suspends their own membership. |
| `CANNOT_REMOVE_LAST_ADMIN` | 409 | A change would leave the tenant without an active administrator. |
| `TENANT_NOT_FOUND` | 404 | Invitation creation names an unknown tenant. |
| `INVITATION_NOT_FOUND` | 404 | No invitation exists for the email or token. |
| `ALREADY_ACCEPTED` | 409 | The invitation was accepted already. |
| `INVITATION_EXPIRED` | 410 | The invitation is past `expires_at`. |
| `INVITATION_REVOKED` | 410 | The invitation was revoked. |
| `INVITATION_WRONG_ACCOUNT` | 403 | The caller's email differs from the invited email. |
| `INTERNAL_ERROR` | 500 | A member or invitation-accept route runs without `USERS_TABLE_NAME`. |
| `NOT_FOUND` | 404 | The tenant does not exist, or a member route targets a user with no membership. |
| `FORBIDDEN` | 403 | The caller holds neither the platform scope nor the tenant scope for the tenant in the path. |
| `BAD_REQUEST` | 400 | A body that fails validation, an update with no field, or an invalid cursor. |
| `INVALID_JSON` | 400 | A request body that is not valid JSON. |
| Framework validation | 422 | A query parameter outside its range, such as `pageSize`. |

The shared error catalog is described in [Error classes](../../concepts/error-classes.md).

## Configuration

The Tenants service has no block in the deployment configuration. The stack sets these
environment variables on the API function:

| Variable | Value |
|---|---|
| `TENANTS_TABLE_NAME` | The Config table. |
| `USERS_TABLE_NAME` | The Users table. |
| `TEAMS_TABLE_NAME` | The Teams table, read for the team count and the last-administrator rule. |
| `PERMISSIONS_TABLE_NAME` | The Permissions table, read for the last-administrator rule. |
| `COGNITO_USER_POOL_ID` | The user pool, read from SSM, for looking up a new member's identity. |

The activation worker has one variable, `TENANTS_TABLE_NAME`.

Per-tenant settings are data, not deployment configuration:

| Setting | Default | Range |
|---|---|---|
| `limits.maxUsers` | 100 | 1 to 10,000 |
| `limits.maxStorageGb` | 100 | 1 to 100,000 |
| `limits.maxAssets` | 10,000 | 1 to 10,000,000 |
| `limits.maxCollections` | 1,000 | 1 to 100,000 |
| `settings.apiKeysEnabled` | `true` | Boolean. Off, API keys of the tenant stop working and no key can be created or rotated; the authorizer enforces it and sees a change within about a minute (see [Auth authorizer](../auth/authorizer.md#api-keys-off)). |
| `settings.collectionsTenantWideGrantsEnabled` | `true` | Boolean. The tenant setting `collections.tenant_wide_grants_enabled`: whether a collection may be shared with the whole tenant. Off, a tenant-wide grant gives no access and no new one can be made. |
| `settings.collectionsMaxPerTenant` | `100000` | Integer, 1 to 10,000,000. The tenant setting `collections.max_per_tenant`: the soft quota on collections. A create past it fails with `QUOTA_EXCEEDED`. Separate from `limits.maxCollections`, which nothing enforces. |
| `branding.logoUrl`, `branding.primaryColor`, `branding.appName` | Unset | `primaryColor` is `#RRGGBB`; `appName` is 1 to 100 characters. |

## Dependencies

| Calls | For |
|---|---|
| Config table | Tenant records, delegation postures and invitations. |
| Users table | Memberships and active-tenant pointers. |
| Teams table (read) | The team count in the summary, and team membership in the last-administrator rule. |
| Permissions table (read) | Which permission sets carry `*:*` and who holds them. |
| Cognito (read) | `AdminGetUser` and `ListUsers` for a new member's identity. |
| EventBridge | Publishing the events in [Events](events.md). |

| Called by | For |
|---|---|
| The web application | Tenant administration and the platform dashboard. |
| The service that serves the `/me` tenant routes | Display data for the tenant switcher, through the display routes. |
| The Collections service | The tenant settings `collections.tenant_wide_grants_enabled` and `collections.max_per_tenant`, through `GET /tenants/{tenantId}/settings` (capability `tenants.settings:read`, held by `collections-service` only). |
| The Indexes service | Announces `ContentIndexReconciled`, which the activation worker uses to activate a tenant. |
| The permissions provisioning worker | Reacts to `TenantCreated` and writes the first administrator and seeded resources. |
| The token pre-generation Lambda | Reads the tenant `status` and the membership `status`. |
| Every domain that stores tenant data | Reacts to `TenantDeletionRequested`. |

## Security and tenancy

- Every tenant-management route outside membership requires a `platform.*` scope, so a tenant
  administrator cannot read, list, modify or delete tenants. Platform scopes are never satisfied
  by a tenant `*:*`.
- Member and invitation routes accept a platform actor for any tenant. A tenant administrator
  passes only when the path tenant equals the tenant in the caller's token.
- The delegation control and the tenant lifecycle are never delegatable. See
  [delegation](delegation.md).
- The settings route returns the tenant's id and the two collection settings and nothing else
  (not the status, the limits or the delegation posture), so its own capability can be granted
  without the platform tenant plane.
- The display routes return only the name, the default flag, the branding and whether the tenant
  is `active`. They answer for any tenant identifier, because the caller's membership is checked
  by the service that asks.
- The service generates every tenant identifier, so a caller cannot choose one, and a generated
  identifier cannot collide with the shared partitions `SYSTEM` and `PLATFORM`.
- Accepting an invitation requires the caller's verified email to equal the invited email.
- The function role writes to the Config table and the Users table, reads the Teams and
  Permissions tables, reads Cognito with `AdminGetUser` and `ListUsers` on one pool, and puts
  events on the application bus.

## Limits

| Limit | Value |
|---|---|
| Tenant name length | 2 to 100 characters. |
| Tenant identifier | Generated by the service as `tnt_` and 16 hexadecimal characters. |
| Members per page | 1 to 100, default 50. |
| Tenant identifiers per `GET /tenants/displays` request | 50. |
| Invitation lifetime | 7 days. |
| First administrator email | 3 to 254 characters; given and family names up to 100. |
| Invitation token | 8 to 128 characters. |
| `pipelineMaxItemsPerStateChange` (`PATCH /tenants/{tenantId}/settings`) | 1 to 500, default 100. The most assets one pipeline step may change. The pipeline nodes read it with `GET /tenants/{tenantId}/settings`. A node-level limit: a direct call to the asset routes does not read it. |
| `pipelineMaxNotificationRecipients` (`PATCH /tenants/{tenantId}/settings`) | 1 to 200, default 50. The most people one pipeline step may notify. A node-level limit: a direct call to `POST /notifications/send` does not read it (that route caps at 200). |

## Operations

- `GET` `/tenants/health` reports whether the Config table is reachable.
- Each route handler in this service adds a count metric through Powertools, for example `CreateTenant`,
  `DeleteTenant` and `AddTenantMember`.
- A publish that the event bus rejects is logged and counted on the `MediaLake/Events`
  `PublishFailed` metric, and the request still succeeds. A failed `TenantCreated` publish leaves
  a tenant without its first administrator, and a failed `TenantDeletionRequested` publish leaves
  other domains' data in place.
- Platform runbooks are in `openwiki/runbooks/runbook-operations.md`.

## Related

- [Lifecycle](lifecycle.md)
- [Membership](membership.md)
- [Delegation](delegation.md)
- [API](api.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Tenant scoping](../../concepts/tenancy.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
